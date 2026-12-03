# Holy Arm Language Specification (v0.1 "First Light")

This document pins the language exactly as implemented in this repository.
Anything not listed here is roadmap, not behavior.

## 1. Program structure

```
program   := [width] rite+
width     := ".32" | ".64"          ; machine width, must precede all rites
rite      := "rite" IDENT ":" stmt*
stmt      := label | instruction
label     := IDENT ":"              ; rite-local, points at the next op
comment   := ";" rest-of-line | "//" rest-of-line
```

* The file is a list of **rites**. Execution starts at `rite main`.
* One rite = one callable = one transaction (see section 5).
* Registers: `x0..x15`. Reserved: `x13` (sp), `x14` (lr), `x15` (emitter scratch).
* Register names are width-polymorphic: they hold 32-bit values in `.32`
  and 64-bit values in `.64`.

## 2. Calling convention

| group       | registers | rule                                        |
|-------------|-----------|---------------------------------------------|
| arguments   | x0-x3     | caller-saved; **keys must be returned in their slot** |
| callee-saved| x4-x11    | preserved across `bl` (emitter saves what a rite writes) |
| caller-saved| x12       | clobbered by `bl`; keys here are dropped (refused)     |
| reserved    | x13, x14, x15 | sp / lr / emitter scratch               |

Return value: `x0`. `bl` clobbers x0-x3 and x12.

## 3. Values

* Machine integers, little-endian in memory, two's complement semantics.
* `.32`: wrap modulo 2^32. `.64`: wrap modulo 2^64.
* Immediates: `#42`, `#-7`, `#0xFF`, `#'A'`.
* **Keys**: a second class of value. A key is a capability granting
  bounds + permissions to a memory region. Keys are linear: they
  cannot be copied, cannot be cast to integers, and cannot be stored
  into memory. `mov` of a key is a *move*; the source register dies.

## 4. Instruction set (v0.1)

| mnemonic | operands | effect |
|---|---|---|
| `mov`    | xd, #imm/xs | move; keys move (source dies) |
| `add sub mul and orr eor lsl lsr asr` | xd, xa, #i/xs | arithmetic (cmp-like width wrap) |
| `cmp`    | xa, #i/xs | set flags Z/N (no overflow flag in v0.1) |
| `b b.eq b.ne b.lt b.le b.gt b.ge` | label | branch on flags |
| `cbz cbnz` | xr, label | branch on zero / non-zero |
| `bl`     | rite-name | call (transactional, see section 5) |
| `ret`    | | return; argument keys return in their slots |
| `alloc`  | xk, #size[, rw/ro] | create a NEW key (linear, zeroed memory) |
| `seal`   | xk, rw/ro | permanently downgrade permissions |
| `free`   | xk | consume a key exactly once |
| `ldr ldrb` | xd, [xk, #off/xr] | load word/byte THROUGH a key |
| `str strb` | xs, [xk, #off/xr] | store word/byte THROUGH a key |
| `emit`   | xr, dec/hex/char | console output |
| `emit.s` | "text" | console output (string constant) |
| `revert` | | atomically undo the current rite |
| `halt`   | | stop the machine (exit code = x0) |
| `nop`    | | nothing |

## 5. Rites are transactions

* On entry to a rite the VM snapshots registers, flags, the key table,
  the heap and copies any page before first write (4 KiB CoW).
* Normal `ret` **commits** the snapshot: effects become permanent.
* `revert` **rolls back** everything the rite did and returns to the
  caller as if the call had not happened (caller state is restored
  from the call frame).
* A run-time fault (out-of-bounds, permission denied, leaked key, ...)
  rolls back the *entire call chain* up to program start: the machine
  never rests in a half-written state.
* Console output (`emit`) is immediate and not rolled back.

## 6. The Witness contract

A program runs only if the Witness proves, for every rite:

* **L1 key discipline** -- no copy, no alias, no use-after-move,
  no use-after-free, no double free, no leak on any path;
* **L2 bounded memory** -- every statically constant access lies
  inside its key's size; dynamic offsets are re-checked at run-time;
* **L3 total init** -- no register is read before being written on
  any path;
* **L4 key purity** -- keys never enter arithmetic, comparisons,
  `emit`, or memory.

Arguments from callers are typed `top` (int-or-key): the Witness
proves the rite's internal discipline and the VM re-checks the
dynamic cases.

## 7. Hardware lowering

`ha build --emit arm64|arm32` lowers the *proven* IR to GNU-as source
for AArch64 (ARMv8-A) and ARMv7-A. Keys become plain addresses; the
runtime `runtime/ha_rt.c` provides `alloc/free/emit/halt`. `seal`
emits no code (the permission was proven statically). `revert` has no
hardware lowering in v0.1.

## 8. Deliberately missing (roadmap, see README)

floats/SIMD, atomics, interrupts, a linker, macros, `.include`,
constants, unions/structs, borrow-scoped lending, interprocedural
key proof, a JIT, self-hosting.
