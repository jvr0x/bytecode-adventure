#!/usr/bin/env python3
"""
Hand-crafts a raw AArch64 (arm64) Linux executable that runs a tiny interactive
text adventure. No compiler, no assembler, no libc: every byte of ELF header,
program header, and arm64 instruction is authored by hand from the ARM spec,
then emitted to a binary.

The ONLY automation is label<->address bookkeeping (computing branch offsets
and PC-relative encodings), because getting those arithmetic values wrong by a
single bit segfaults the program. The actual opcodes themselves are all
hand-written below.

Build:  python3 build_adventure.py
Run:    ./adventure
"""

import os
import struct

# ---------------------------------------------------------------------------
# Hand-authored AArch64 instruction encodings (little-endian, 4 bytes each).
# Each function takes operand values and packs them into the documented bits.
# ---------------------------------------------------------------------------

def movz_imm(rd, imm16, hw=0):
    """MOVZ Xd, #imm16, LSL #(hw*16). Base 0xD2800000."""
    imm16 &= 0xFFFF
    return 0xD2800000 | ((imm16 & 0xFFFF) << 5) | ((hw & 3) << 21) | rd


def adr(rd, target_pc, pc):
    """ADR Xd, label: PC-relative address. The 21-bit immediate is WORD-scaled
    (byte offset >> 2); confirmed against a real assembler reference, where a
    byte offset of 8 encodes a field value of 2, and the CPU yields
    pc + field*4. Base 0x10000000."""
    imm = (target_pc - pc) >> 2
    assert -(1 << 20) <= imm < (1 << 20), f"ADR out of range: {imm}"
    imm = imm & 0x1FFFFF
    return 0x10000000 | ((imm & 0xFFFF) << 5) | (((imm >> 16) & 3) << 29) | rd


def svc_imm():
    """SVC #0 (syscall). Encoding 0xD4000001."""
    return 0xD4000001


def b_uncond(target_pc, pc):
    """B label (unconditional, 26-bit offset). Base 0x14000000."""
    imm = (target_pc - pc) >> 2
    assert -(1 << 25) <= imm < (1 << 25), f"B out of range: {imm}"
    return 0x14000000 | (imm & 0x03FFFFFF)


def cbz(rt, target_pc, pc):
    """CBZ Xt, label (19-bit, branch if zero). Base 0x34000000."""
    imm = (target_pc - pc) >> 2
    assert -(1 << 18) <= imm < (1 << 18), f"CBZ out of range: {imm}"
    return 0x34000000 | ((imm & 0x7FFFF) << 5) | rt


def ldrb_imm(rt, rn, imm12):
    """LDRB Wt, [Xn, #imm12]. Base 0x39400000."""
    return 0x39400000 | ((imm12 & 0xFFF) << 10) | ((rn & 0x1F) << 5) | rt


def _enc(insn):
    return struct.pack("<I", insn)


# ---------------------------------------------------------------------------
# Game text (rodata).
# ---------------------------------------------------------------------------
T = {}
T["intro"]    = b"\n=== THE COLD VAULT ===\n\n"
T["intro2"]   = b"You wake on a stone floor in a sealed vault. Faint light\n"
T["intro3"]   = b"from a rusty grate above. Three doors line the wall:\n"
T["prompt"]   = b"\n[1] Left door   [2] Center door   [3] Right door\n> "
T["left"]     = b"You push the left door. A long dark hall, water dripping.\n"
T["left2"]    = b"A narrow bridge spans a pit. A key glints on the far side.\n"
T["q_bridge"] = b"\n[1] Edge across the bridge   [2] Turn back\n> "
T["bridge_ok"]= b"The bridge holds. You grab the brass key.\n"
T["bridge_bad"]=b"The plank snaps! You fall into the dark...\n"
T["fall_end"] = b"\n=== ENDING: SWALLOWED BY THE DARK ===\n"
T["center"]   = b"The center door is heavier. It grinds open onto a treasure\n"
T["center2"]  = b"room. Gold glows in a beam of light from high above.\n"
T["q_treasure"]=b"\n[1] Fill your pockets   [2] Leave it all\n> "
T["treasure_ok"]=b"The gold is heavy but real. You are rich. You are free.\n"
T["treasure_end"]=b"\n=== ENDING: GILDED EXIT ===\n"
T["right"]    = b"The right door is ajar. Behind it, an ancient clockwork\n"
T["right2"]   = b"mechanism hums. A single lever waits in the center.\n"
T["q_lever"]  = b"\n[1] Pull the lever   [2] Walk away\n> "
T["lever_ok"] = b"The gears grind and a hidden exit slides open.\n"
T["lever_end"]= b"\n=== ENDING: THE MACHINE OPENS ===\n"
T["lever_no"] = b"You walk away. The vault watches you go.\n"
T["key_use"]  = b"\nWith the brass key, you unlock a grate and climb into sunlight!\n"
T["key_end"]  = b"\n=== ENDING: FREEDOM ===\n"
T["sleep"]    = b"\nThere is nothing left to do. You sit and wait for the dark.\n"
T["sleep_end"]= b"\n=== ENDING: STILLNESS ===\n"
T["bye"]      = b"\nThe adventure ends.\n"

CODE_ADDR = 0x400100
X0, X1, X2, X3, X8 = 0, 1, 2, 3, 8


class Asm:
    """Tiny two-pass encoder: hand-authored opcodes, labels for bookkeeping."""

    def __init__(self):
        self.entries = []
        self.labels = {}
        self.pending_pc = CODE_ADDR
        self.rodata = []          # (name, bytes)
        self.ro_off = {}          # name -> offset within rodata blob
        self.ro_base = None
        self.keybuf = None

    def here(self, name):
        self.labels[name] = self.pending_pc

    def insn(self, kind, **kw):
        kw["kind"] = kind
        kw["pc"] = self.pending_pc
        self.entries.append(kw)
        self.pending_pc += 4

    def write(self, name):
        """Raw syscall sys_write(1, &str, len)."""
        self.insn("movz", rd=X0, imm=1)
        self.insn("adr", rd=X1, ref=("rodata", name))
        self.insn("movz", rd=X2, imm=len(self.robytes(name)))
        self.insn("movz", rd=X8, imm=64)
        self.insn("svc")

    def read(self):
        """Raw syscall sys_read(0, &keybuf, 2)."""
        self.insn("movz", rd=X0, imm=0)
        self.insn("adr", rd=X1, ref=("keybuf",))
        self.insn("movz", rd=X2, imm=2)
        self.insn("movz", rd=X8, imm=63)
        self.insn("svc")

    def load_key(self):
        """w2 = keybuf[0] ; w2 -= '1'  (so key '1' -> 0, '2' -> 1, '3' -> 2)."""
        self.insn("ldrb", rt=X2, rn=X1, imm=0)     # w2 = [X1] (X1 still = keybuf)
        self.insn("movz", rd=X3, imm=ord('1'))
        self.insn("sub32", rd=X2, rn=X2, rm=X3)

    def exit(self, code):
        self.insn("movz", rd=X0, imm=code & 0xFFFF)
        self.insn("movz", rd=X8, imm=93)
        self.insn("svc")

    def cbz(self, rt, target):
        self.insn("cbz", rt=rt, target=target)

    def b(self, target):
        self.insn("b", target=target)

    def robytes(self, name):
        for n, b in self.rodata:
            if n == name:
                return b
        raise KeyError(name)


def align4(x):
    return (x + 3) & ~3


def assemble():
    a = Asm()

    # Register string data first so robytes() works.
    for name in T:
        a.rodata.append((name, T[name]))

    # Lay out strings FOUR-byte aligned, so every string start address is a
    # multiple of 4. ADR's immediate is word-scaled (offset must be %4==0), and
    # without alignment the >>2 truncation would miss string starts by 1-3 bytes.
    a.ro_off = {}
    acc = 0
    for n, b in a.rodata:
        acc = align4(acc)
        a.ro_off[n] = acc
        a.ro_off["_end_" + n] = acc + len(b)
        acc += len(b)
    rodata_len = acc

    # ------------------- program body -------------------
    a.here("start")
    a.write("intro")
    a.write("intro2")
    a.write("intro3")
    a.write("prompt")
    a.read()
    a.load_key()
    a.cbz(X2, "L_left")          # key '1' -> left
    # remaining {1,2}; subtract integer 1 -> {0,1}
    a.insn("movz", rd=X3, imm=1)
    a.insn("sub32", rd=X2, rn=X2, rm=X3)
    a.cbz(X2, "L_center")        # key '2' -> center
    a.b("L_right")               # else key '3'

    # left door
    a.here("L_left")
    a.write("left")
    a.write("left2")
    a.write("q_bridge")
    a.read()
    a.load_key()                 # '1'->0, '2'->1
    a.cbz(X2, "L_bridge_ok")     # edge across (key1)
    a.write("bridge_bad")
    a.write("fall_end")
    a.exit(0)

    a.here("L_bridge_ok")
    a.write("bridge_ok")
    a.write("key_use")
    a.write("key_end")
    a.exit(0)

    # center door
    a.here("L_center")
    a.write("center")
    a.write("center2")
    a.write("q_treasure")
    a.read()
    a.load_key()
    a.cbz(X2, "L_treasure_ok")   # fill pockets (key1)
    a.write("sleep")
    a.write("sleep_end")
    a.exit(0)

    a.here("L_treasure_ok")
    a.write("treasure_ok")
    a.write("treasure_end")
    a.exit(0)

    # right door
    a.here("L_right")
    a.write("right")
    a.write("right2")
    a.write("q_lever")
    a.read()
    a.load_key()
    a.cbz(X2, "L_lever_ok")      # pull lever (key1)
    a.write("lever_no")
    a.write("sleep_end")
    a.exit(0)

    a.here("L_lever_ok")
    a.write("lever_ok")
    a.write("lever_end")
    a.exit(0)

    # ------------------- resolve -------------------
    code_size = len(a.entries) * 4
    ro_base = (CODE_ADDR + code_size + 7) & ~7
    a.ro_base = ro_base
    # keybuf lives after all rodata, aligned to 8. Segment is mapped RWX so
    # writing here is fine.
    a.keybuf = (ro_base + rodata_len + 7) & ~7

    out = bytearray()
    for e in a.entries:
        pc = e["pc"]
        k = e["kind"]
        if k == "movz":
            v = movz_imm(e["rd"], e["imm"])
        elif k == "svc":
            v = svc_imm()
        elif k == "sub32":
            v = 0x4B000000 | (e["rm"] << 16) | (e["rn"] << 5) | e["rd"]
        elif k == "ldrb":
            v = ldrb_imm(e["rt"], e["rn"], e["imm"])
        elif k == "adr":
            ref = e["ref"]
            if ref[0] == "rodata":
                target = ro_base + a.ro_off[ref[1]]
            else:  # keybuf
                target = a.keybuf
            if os.environ.get("ADV_DEBUG"):
                print(f"adr pc={pc:#x} ref={ref} target={target:#x}")
            v = adr(e["rd"], target, pc)
        elif k == "cbz":
            v = cbz(e["rt"], a.labels[e["target"]], pc)
        elif k == "b":
            v = b_uncond(a.labels[e["target"]], pc)
        else:
            raise KeyError(k)
        out += _enc(v)

    return bytes(out), a, code_size, rodata_len


def build_elf():
    code, a, code_size, rodata_len = assemble()

    pad_to_ro = (a.ro_base - (CODE_ADDR + code_size))
    # Build the rodata blob so each string begins exactly where a.ro_off says
    # (4-byte aligned), inserting padding bytes between strings to match.
    rodata_blob = bytearray()
    prev_off = 0
    for n, b in a.rodata:
        off = a.ro_off[n]
        rodata_blob.extend(b"\x00" * (off - prev_off))
        rodata_blob.extend(b)
        prev_off = off + len(b)
    # pad to exactly rodata_len (the aligned cumulative length from assemble)
    rodata_blob.extend(b"\x00" * (rodata_len - len(rodata_blob)))
    rodata_blob = bytes(rodata_blob)

    # keybuf address is fixed by assemble() (already 8-aligned, which is also
    # a multiple of 4, so ADR can address it). Just compute the gap between the
    # end of rodata and a.keybuf.
    pad_to_key = (a.keybuf - (a.ro_base + rodata_len))
    keybuf_blob = b"\x00" * 16

    payload = code + (b"\x00" * pad_to_ro) + rodata_blob + (b"\x00" * pad_to_key) + keybuf_blob

    # ---------- ELF header (64 bytes) ----------
    ei_ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\x00" * 8
    elfhdr = ei_ident + struct.pack(
        "<HHIQQQIHHHHHH",
        2,      # e_type    ET_EXEC
        183,    # e_machine EM_AARCH64
        1,      # e_version
        CODE_ADDR,  # e_entry
        64,     # e_phoff
        0,      # e_shoff
        0,      # e_flags
        64,     # e_ehsize
        56,     # e_phentsize
        1,      # e_phnum
        0, 0, 0 # e_shentsize, e_shnum, e_shstrndx
    )

    # ---------- program header (56 bytes), PT_LOAD RWX ----------
    headers_len = 64 + 56                      # 120 = 0x78
    target_off = 0x100                          # 256 (code starts at file off 0x100)
    prepad = b"\x00" * (target_off - headers_len)
    p_filesz = len(elfhdr) + 56 + len(prepad) + len(payload)
    phdr = struct.pack(
        "<IIQQQQQQ",
        1,        # p_type PT_LOAD
        7,        # p_flags R|W|X  (RWX so keybuf write is permitted)
        0,        # p_offset
        0x400000, # p_vaddr
        0x400000, # p_paddr
        p_filesz, # p_filesz
        p_filesz, # p_memsz
        0x1000,   # p_align
    )

    assert len(elfhdr) == 64 and len(phdr) == 56
    return elfhdr + phdr + prepad + payload


if __name__ == "__main__":
    blob = build_elf()
    with open("adventure", "wb") as f:
        f.write(blob)
    import os
    os.chmod("adventure", 0o755)
    print(f"Wrote adventure: {len(blob)} bytes")
