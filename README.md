# The Cold Vault - a hand-written machine code text adventure

A tiny interactive terminal text adventure where **no compiler, no assembler,
and no libc were used**. Every byte of the ELF headers AND every AArch64
instruction was authored by hand (by an LLM) from the architecture manual, then
written straight to a runnable binary.

## Build & run

```bash
python3 build_adventure.py   # emits the 2.2 KB executable `adventure`
./adventure                  # play it
```

It's **statically linked, has a single RWE `PT_LOAD` segment, no section
headers, and no dynamic linker** - it talks to Linux via raw `syscall`
instructions only (`sys_write`, `sys_read`, `sys_exit`).

## What's inside

| Piece | How it was produced |
|-------|--------------------|
| ELF64 header + program header | Hand-assembled 64 + 56 byte structs |
| `MOVZ`, `ADR`, `SUB`, `LDRB`, `CBZ`, `B`, `SVC`, `RET` | Hand-coded AArch64 opcodes |
| Story text | Raw bytes appended in the loadable segment |
| Branching logic | Raw branch instructions to hand-computed labels |

`build_adventure.py` is the build tool. The *opcodes* are all hand-written
functions (e.g. `0xD4000001` for `svc #0`). The only automation is
**label-to-address bookkeeping** - computing branch/PC-relative offsets, which
is pure arithmetic that would be silly to compute by hand and is not a
compiler or assembler.

## The story

You wake in a sealed vault with three doors. Each door leads to a choice and
one of six endings:

- Left door: cross the bridge (1) or turn back (2) -> **FREEDOM** / **SWALLOWED
  BY THE DARK**
- Center door: take the gold (1) or leave it (2) -> **GILDED EXIT** / **STILLNESS**
- Right door: pull the lever (1) or walk away (2) -> **THE MACHINE OPENS** / **STILLNESS**

## What this experiment teaches (the debugging journey)

Writing raw machine code by hand is *unforgiving*, and the interesting bugs are
rarely about the algorithm - they're about **exact byte-level specification**. Five
real bugs surfaced, each a genuine trap:

1. **Entry point into the ELF header.** Code started near the entry address but
   not exactly on it, so the CPU began executing header bytes until it stumbled
   into the real code. Fix: pad the file so code sits exactly at `e_entry`.
2. **`p_filesz` too small.** The loaded segment didn't extend far enough to
   cover the data at the end, so trailing strings printed as zeros and reading
   input segfaulted. Fix: count the header padding in `p_filesz`.
3. **Center door unreachable.** Dispatch subtracted the character `'1'` (49)
   twice instead of `'1'` then `1`, routing keys 2 and 3 to the same door.
4. **ADR immediate is WORD-scaled, not byte-scaled.** Unlike `B`/`CBZ`, the
   `ADR` immediate is effectively offset/4. Mis-memorizing this silently shifted
   every string by several bytes.
5. **String alignment.** Because `ADR`'s immediate is a multiple of 4, every
   string address must be 4-byte aligned or the `>>2` truncates the remainder
   and you miss the string start. Fix: 4-align the rodata.

The most instructive moment was bugs #4/#5: the **CPU is authoritative, not my
memory of the spec**. Reading register values in GDB after single-stepping the
`ADR`, and assembling a one-line reference with a real assembler, settled the
debate instantly. When hand-writing machine code, trust the hardware, not the
assumption.

## Verifying it's really hand-crafted

```bash
readelf -h adventure                          # no sections, one PT_LOAD
objdump -d adventure                          # needs sections; use GDB instead
strings -a adventure                          # the story text, plain as day
gdb -q ./adventure -ex 'b *0x400100' -ex run  # watch it run
```

There is no `.o`, no `as`, no `gcc`, and no linker in this repo - just a Python
script that emits bytes and a binary that runs.
