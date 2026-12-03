# Holy Arm Language Specification (v0.3 "Solo")

This document pins the language exactly as implemented in this repository.
Anything not listed here is roadmap, not behavior.

## 1. Program structure

```
program   := [width] [raw] (const | use | relic | rite)*
width     := ".32" | ".64"          ; machine width, must be first if present
raw       := ".raw"                 ; switch the guard OFF for this file
const     := ".const" IDENT "," IMM ; named constant, usable as #NAME
use       := ".use" IDENT           ; splice a stdlib module (idempotent)
relic     := "relic" IDENT ":" ("word"|"byte") IMM
rite      := "rite" IDENT ":" stmt*
stmt      := label | instruction
label     := IDENT ":"              ; rite-local, points at the next op
comment   := ";" rest-of-line | "//" rest-of-line
```

* Execution starts at `rite main`.
* One rite = one callable = one transaction (section 6).
* `.use` lines may carry a trailing comment. Modules are spliced at most
  once; a module may `.use` other modules.
* `relic` lines are declarations: they are legal before, between and
  after rites (stdlib modules append theirs late).
* Registers: `x0..x12`. Reserved: `x13` (sp), `x14` (lr), `x15`
  (emitter scratch). Width-polymorphic.

## 2. Calling convention

| group        | registers | rule                                            |
|--------------|-----------|-------------------------------------------------|
| arguments    | x0-x3     | caller-saved; keys return in their slot          |
| callee-saved | x4-x11    | preserved across `bl` (emitter saves what a rite writes); the idiom for parking keys |
| caller-saved | x12       | clobbered by `bl`/`tail`; keys here are refused  |
| reserved     | x13-x15   | sp / lr / emitter scratch                        |

Return value: `x0`. `bl` clobbers x0-x3 and x12.
Convention for key-taking rites: keys stay in their argument slots;
integer results land in the first argument slot that is not a key.

## 3. Values

* Machine integers, little-endian in memory, two's complement,
  wrapping modulo the machine width.
* Immediates: `#42`, `#-7`, `#0xFF`, `#'A'`.
* **Keys**: capabilities granting bounds + permissions over a memory
  region. Linear: never copied, never stored, never arithmeticked.
  `mov` of a key is a move; the source dies.
* **Borrows** (from `lend`): non-owning views of a live key. Moveable,
  usable for loads/stores, never freeable, never re-lendable.
* **Relics**: named global words/bytes declared with `relic`; accessed
  only through `get`/`set`. Part of the machine state: rolled back like
  everything else.

## 4. Instruction set (v0.2)

| mnemonic | operands | effect |
|---|---|---|
| `mov`    | xd, #imm/xs | move; keys and borrows move (source dies) |
| `add sub mul div mod` | xd, xa, #i/xs | arithmetic; `div`/`mod` are unsigned, a #0 divisor is a rollback fault |
| `and orr eor not neg` | xd, xa, #i/xs | bitwise and arithmetic complement |
| `lsl lsr asr` | xd, xa, #i/xs | shifts |
| `cmp`    | xa, #i/xs | set flags Z / N / C (C = unsigned no-borrow) |
| `b b.eq b.ne b.lt b.le b.gt b.ge` | label | signed branches |
| `b.hs b.lo b.hi b.ls` | label | unsigned branches (on C and Z) |
| `cbz cbnz` | xr, label | branch on zero / non-zero |
| `bl`     | rite-name | call (transactional) |
| `tail`   | rite-name | tail-call: dissolve this frame; the callee inherits its effects; a chain is ONE transaction |
| `ret`    | | return |
| `push pop` | xr | machine stack (x13), 16-byte slots; keys refused |
| `alloc`  | xk, #size[, rw/ro] | create a NEW key (linear, zeroed) |
| `carve`  | xk, xlo, xhi | split a key into two live keys (low/high halves); the source dies; simulator-only |
| `seal`   | xk, rw/ro | permanently downgrade permissions |
| `lend`   | xk, xb | freeze xk; a live borrow appears in xb |
| `take`   | xb, xk | the borrow dies; the frozen owner revives |
| `free`   | xk | consume a key exactly once |
| `ldr ldrb str strb` | xd/xs, [xk, #off/xr] | memory THROUGH a key or borrow |
| `get`    | xd, relic | read a relic (bytes are zero-extended) |
| `set`    | xs, relic | write a relic (bytes are masked) |
| `sdiv` `smod` | xd, xa, #i/xs | signed divide/remainder (truncate toward zero; #0 divisor is a rollback fault) |
| `mulh` | xd, xa, #i/xs | high half of the unsigned product (`mul` gives the low half) |
| `br` | xr | computed jump: branch to the op index held in a register |
| `blr` | xr | computed call: call the rite whose TABLE INDEX is in the register |
| `mrs` | xd, sp/lr/pc/flags | read a special register |
| `msr` | sp/flags, #i/xs | write sp or the flags (z|n<<1|c<<2) |
| `ioin` | xd, [xk, #off/xr] | read a device word (address must be in the MMIO window) |
| `ioout` | [xk, #off/xr], xs | write a device word |
| `embed` | xk, "file" | embed a file as a read-only key (resolved at compile time) |
| `emit`   | xr, dec/hex/char | console output |
| `emit.s` | "text" | console output |
| `hear`   | xr | read one byte from stdin (all-ones at end of input) |
| `revert` | | roll back the current transaction, atomically |
| `panic`  | "msg" | clean crash: roll back the WHOLE call chain and report |
| `halt`   | | stop the machine (exit code = x0) |
| `nop`    | | nothing |

## 4b. The MMIO device window

Devices live at `0x20000000 .. 0x20000FFF`, word-aligned, reached only
through `ioin`/`ioout`:

| address | device | read | write |
|---|---|---|---|
| 0x20000000 | console | next stdin byte (all-ones at EOF) | byte to stdout |
| 0x20000004 | timer | executed steps so far | ignored |
| 0x20000008 | rng | next deterministic value | reseed |
| 0x2000000C | halt | reads 0 | stop the machine, exit code = value |
| 0x20000010 | memsize | RAM size | ignored |

## 4c. Raw mode -- the guard is optional

`.raw` (file-level) or `ha run --no-guard` switches the guard off and
selects the raw engine: registers hold plain machine words, `alloc`
returns plain bump addresses, `ldr`/`str` touch physical RAM directly,
`free`/`seal`/`lend`/`take` become no-ops or copies, `revert` stops the
machine with exit code 1 (nothing was snapshotted), `carve` is refused
(no object sizes exist), and the Witness is not consulted at all.
The calling convention is still honoured so the stdlib works unmodified.
`ha run` prints `mode=raw` in the footer; crash reports keep the black
box.  `ha prove` on a `.raw` file reports "nothing to prove".

## 5. Memory layout (simulator)

```
0x00000 .. 0x0FFFF   low memory (reserved)
0x10000 .. heap      allocations grow up from 0x10000, 16-byte aligned
heap    .. 0xF0000   free arena
0xF0000 .. 0x100000  64 KiB machine stack (grows down from 0x100000)
```

4 KiB copy-on-write pages back every transaction.

## 6. Rites are transactions

* On entry a rite snapshots registers, flags (Z/N/C), sp, the key
  table, relics and the heap (CoW pages).
* Normal `ret` **commits**.
* `revert` **aborts the current transaction**: it unwinds every
  dissolved (tail) frame plus the frame that owns the snapshot,
  restores the snapshot and returns to that frame's caller -- or halts
  the machine with exit code 1 when the owner is `main`.
* A fault cascades to the program's initial state. The machine never
  rests half-written. The **black box** (flight recorder) keeps the
  last executed instructions and is printed on a crash.
* `panic` is a fault with a user message: same rollback, nothing
  needs cleaning first -- rollback IS the cleanup.
* Console output is immediate and not rolled back.

## 7. The Witness contract

A program runs only if the Witness proves, for every rite:

* **L1 key discipline** -- no copy, no alias, no use-after-move,
  no use-after-free, no double free, no leak on any path;
* **L2 bounded memory** -- static accesses proven inside their key's
  size (carve halves included); dynamic offsets re-checked at run-time;
* **L3 total init** -- no register read before written on any path;
* **L4 key purity** -- keys never enter arithmetic, comparisons,
  `emit` or the stack;
* **L5 lend discipline** -- while a key is lent: the owner is frozen
  (no access, no move, no free, no seal), borrows are never freed,
  never re-lent, never sealed, and no lend crosses a call or a tail;
* **L6 clean exits** -- `ret`/`halt` leak nothing; `revert`/`panic`
  need no proof at all (rollback is the cleanup).

Arguments are typed `top` (int-or-key): the Witness proves a rite's
internal discipline; the VM re-checks the dynamic cases (defense in
depth). `ha prove --cert out.txt` writes a human-readable certificate.

## 8. Hardware lowering

`ha build --emit arm64|arm32` lowers the *proven* IR to GNU-as source
for AArch64 (ARMv8-A) and ARMv7-A. Keys become plain addresses; the
runtime `runtime/ha_rt.c` provides `alloc/free/emit/hear/panic/halt`.
`seal`, `lend`, `take` are proof-time concepts (no code). Relics
become `.data` labels (`ha_relic_<name>`). `div`/`mod` use `udiv` on
A64 and `__aeabi_uidivmod` on A32. `tail` emits a frame-discard and a
branch. `revert`, `panic`-rollback and `carve` are simulator-only.

## 9. Standard library

`stdlib/` ships six width-polymorphic modules -- `math`, `mem`, `str`,
`io`, `random`, `assert` -- spliced by `.use`. See docs/STDLIB.md.

## 10. Deliberately missing (roadmap)

floats/SIMD, atomics, interrupts, a linker, macros, multiple files,
interprocedural key proof (argument slots stay `top`), a JIT,
self-hosting, hardware lowering for transactional rollback.
