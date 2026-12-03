<div align="center">

```
                          .  *  .
                       *  _______  *
                        /  _____  \
                       |  | halo |  |
                        \  \_____/  /
                          \_______/
```

# H O L Y   A R M

**The blessed assembly language for ARM 32/64**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org)
[![Version](https://img.shields.io/badge/version-0.2.0%20%22Vesper%22-8A2BE2.svg)](#changelog)
[![Tests](https://img.shields.io/badge/tests-144%20passing-brightgreen.svg)](#run-the-test-suite)
[![Platform](https://img.shields.io/badge/platform-ARM32%20%7C%20ARM64%20%7C%20simulator-orange.svg)](#the-simulator)

*linear keys . atomic rites . a built-in Witness . lend/take . relics . tail calls . a stdlib*

**assembly, but blessed**

[Quick Start](#quick-start) • [Why](#why-holy-arm) • [The Ideas](#the-ideas--what-is-actually-new) • [ISA](#instruction-set) • [Stdlib](#standard-library) • [Termux](#install-on-termux-android) • [Docs](#documentation)

</div>

---

## What is Holy Arm?

Holy Arm is a **low-level scripting language at assembly grade** that
targets **ARM 32-bit and 64-bit** and ships with a **deterministic
simulator**. You write registers, labels and branches -- and get four
things raw assembly never had:

| Pillar | One line | Where to look |
|---|---|---|
| **Linear Keys** | memory is reachable only through move-only capability registers | `examples/keys_buffer.ha` |
| **Atomic Rites** | every routine commits all-or-nothing; faults roll back the whole chain | `examples/atomic_rites.ha` |
| **The Witness** | a built-in static prover refuses unsafe programs *before* they run, with precise diagnostics | `ha prove` |
| **The Stdlib** | `math / mem / str / io / random / assert`, one `.use` away | `examples/stdlib_demo.ha` |

v0.2 "Vesper" adds **`lend`/`take` (borrow-checked assembly)**,
**`carve` (ownership-conserving key splitting)**, **`tail` (proper tail
calls with transactional frames)**, **`panic` (the crash that cannot
leak)**, **`relics` (named globals that respect rollback)**, **unsigned
branches**, **a machine stack**, **`hear`**, and a **black-box flight
recorder** on every crash. See [The Ideas](#the-ideas--what-is-actually-new).

```console
$ ha run examples/keys_buffer.ha
285
halted: exit=0 steps=74 rites committed=1 reverted=0
```

---

## Quick Start

### Linux / macOS / Windows (WSL)

```bash
git clone https://github.com/Genom-C/Holy-Arm.git
cd Holy-Arm
pip install .          # or: python3 ha ... without installing
```

### Install on Termux (Android)

```bash
pkg update -y && pkg install python git clang
curl -sSL https://raw.githubusercontent.com/Genom-C/Holy-Arm/main/install.sh | bash
```

or by hand:

```bash
pkg update -y && pkg install python git clang
git clone https://github.com/Genom-C/Holy-Arm.git
cd Holy-Arm
pip install .
ha run examples/hello.ha
```

> The phone you are holding is an ARM machine. Holy Arm's `ha build`
> emits **native A64/A32 assembly** -- your phone can run your programs
> on real silicon, with the Witness' static guarantees carried over.

### First steps

```console
$ ha run examples/hello.ha          # simulate on the HA-VM
Holy Arm, armored in safety.
A
halted: exit=0 steps=5 rites committed=1 reverted=0

$ ha prove examples/keys_buffer.ha  # ask the Witness for a proof
key lifecycle
  key#0      alloc 64B rw@15 -> write@19 -> read@26 -> sealed read-only@32 -> freed@33

RESULT: PROVEN SAFE -- 18 ops in 1 rite(s), 1 load(s) and 1 store(s) proven, 1 key(s) tracked, 0 lend(s) checked

$ ha isa                            # the full instruction set
$ ha stdlib                         # the shipped modules
$ ha build examples/fib.ha --emit arm64 -o fib.s     # real ARM assembly
$ cc runtime/ha_rt.c fib.s -o fib && ./fib           # native run (Termux: pkg install clang)
```

### Your first rite

```armasm
.64
rite main:
    alloc x0, #32, rw         ; a key: bounds + permission, one owner
    mov   x1, #'H'
    strb  x1, [x0]            ; memory is ONLY reachable through keys
    ldrb  x2, [x0]
    emit  x2, char
    emit.s "\n"
    free  x0                  ; exactly once -- proven, not hoped
    halt
```

Save as `hello.ha`, run `ha run hello.ha`.

---

## Why Holy Arm?

Assembly gives you everything and protects nothing. Managed languages
protect you and give you nothing. Holy Arm refuses the trade:

| | C / asm | Rust | Holy Arm |
|---|---|---|---|
| register/label programming | yes | no | **yes** |
| memory safety | no | **yes** | **yes (proven)** |
| aliasing impossible by construction | no | borrows | **yes (linear keys)** |
| every call atomic (all-or-nothing) | no | no | **yes** |
| crash that cannot corrupt state | no | panic (best effort) | **yes (rollback)** |
| borrow checking | no | **yes** | **yes (`lend`/`take`)** |
| proper tail calls | no | no | **yes (transactional)** |
| runs on bare-metal ARM | **yes** | **yes** | **yes** |
| deterministic simulator + proof certificate | no | no | **yes** |

The pitch in one line: **Rust's discipline, expressed with assembly
vocabulary, executed transactionally, on real ARM silicon.**

---

## The Ideas -- what is actually new

Honest engineering: each idea below states its ancestry and what we
believe is genuinely new. Full discussion in [`docs/DESIGN.md`](docs/DESIGN.md).

### 1. Linear Keys -- ownership inside an assembly language

`alloc` mints a **key**: a first-class capability (bounds + permissions)
living in a register. Keys are *linear* -- `mov` moves them (the source
dies), they cannot be copied, cast, stored or arithmeticked, and a
second reference to a region **cannot be minted**. Rust-grade aliasing
safety, at the register level.

### 2. Atomic Rites -- every routine is a database transaction

On entry, a rite snapshots the machine (registers, flags, keys, relics,
stack pointer, heap via 4 KiB copy-on-write pages). `ret` commits;
`revert`, `panic` or any fault rolls back. A fault mid-program cannot
leave a half-written heap -- the machine never rests in a corrupted
state, and it tells you exactly which rites were undone.

### 3. The Witness -- prove before it runs

Before a program runs, a flow-sensitive abstract interpreter (loop
fixpoints, path joins) proves six laws -- or refuses with a caret-pointed
diagnostic and a concrete hint:

```
L1  key discipline     no copy, no alias, no use-after-move, no leak
L2  bounded memory     static accesses proven inside their key
L3  total init         no register read before written
L4  key purity         keys never become numbers
L5  lend discipline    borrows taken back; frozen owners untouchable
L6  clean exits        ret/halt leak nothing; revert/panic need no proof
```

`ha prove --cert proof.txt` writes a human-readable certificate of what
was proven.

### 4. Lend / Take -- borrow-checked assembly (new in v0.2)

```armasm
alloc x0, #16, rw
lend  x0, x1            ; x1 holds a live BORROW; x0 is frozen
str   x5, [x1]          ; write through the borrow
; str x5, [x0]          <-- REFUSED by the Witness: owner is frozen
take  x1, x0            ; hand it back; the owner wakes
free  x0
```

A frozen owner cannot be accessed, moved, sealed or freed. A borrow
cannot be freed, re-lent or sealed, and cannot cross a call or a
tail-call. The Witness enforces all of it statically; the VM re-checks
dynamically. Borrow checking has never reached assembly before.

### 5. Carve -- split one owner into exactly two (new in v0.2)

```armasm
alloc x0, #64
carve x0, x4, x5        ; one key dies; two live keys are born
                        ; x4 = bytes 0..31, x5 = bytes 32..63
```

Ownership is conserved: nothing aliased, nothing shared, and each
half's bounds are statically proven (an access outside a half is a
compile-time refusal).

### 6. Tail calls with transactional frames (new in v0.2)

`tail f` dissolves the current frame *without* committing or rolling
back: the callee **inherits** the frame's effects, page backups merge
downwards, and an entire tail-chain is ONE transaction. Constant-stack
loops that still undo atomically -- and `revert` inside any link of the
chain undoes every write the chain ever made.

### 7. Panic -- the crash that cannot leak (new in v0.2)

```armasm
panic "the ritual failed -- nothing survives"
```

No cleanup code, no cleanup proof: rollback IS the cleanup. The whole
call chain unwinds atomically and the **black box** prints the tape of
the last executed instructions with source lines:

```
HA-F3015 [runtime fault]: panic
the ritual failed -- nothing survives
rollback: rites [main, doomed] were atomically undone -- no partial state survived
black box (last instructions before the crash)
  step        6  doomed:1    (line 26)  str x4 [x0]
  step        7  doomed:2    (line 27)  panic "the ritual failed -- nothing survives"
```

### 8. The Reliquary -- globals that respect rollback (new in v0.2)

```armasm
relic counter: word #0       ; a named global, guarded by get/set

rite tick:
    get x1, counter
    add x1, x1, #1
    set x1, counter
    ret
```

Relics never alias anything (only `get`/`set` reach them), and they are
**part of the transactional state**: revert, panic or a fault rolls the
relics back too. Even the stdlib's dice un-roll.

---

## Instruction Set (v0.2)

```console
$ ha isa
```

| group | mnemonics |
|---|---|
| data | `mov` |
| arithmetic | `add sub mul div mod and orr eor not neg lsl lsr asr cmp` |
| branches (signed) | `b b.eq b.ne b.lt b.le b.gt b.ge` |
| branches (unsigned) | `b.hs b.lo b.hi b.ls` |
| compare-and-branch | `cbz cbnz` |
| calls | `bl tail ret halt` |
| machine stack | `push pop` (x13, 64 KiB, 16-byte slots) |
| keys | `alloc carve seal lend take free` |
| memory (through keys) | `ldr ldrb str strb` |
| relics | `get set` + the `relic name: word\|byte #init` declaration |
| console / input | `emit emit.s hear` |
| transactional | `revert panic` |
| misc | `nop` |

Machine widths: `.32` and `.64` -- the same source file, two machines.
Every arithmetic op wraps modulo the machine width, exactly like silicon.

---

## The Simulator

The HA-VM is a deterministic 32/64-bit ARM-flavoured machine:
16 registers, Z/N/C flags, a 64 KiB machine stack, a 4 KiB-page
copy-on-write heap, relic storage, a step budget against infinite
loops, and the black-box flight recorder.

```console
$ ha run examples/fib.ha --trace    # watch every step
[     1 main:0] mov x0, #10         | x0=0x000000000000000a ...
```

Deterministic by design: the same program always produces the same
run -- including the random module's dice (see below).

---

## Standard Library

Six modules, written **in Holy Arm itself**, proven by the same Witness,
width-polymorphic, one `.use` away:

| module | rites |
|---|---|
| `.use math` | `math_abs math_min math_max math_pow math_gcd math_sqrt` |
| `.use mem` | `mem_set mem_zero mem_copy mem_eq` |
| `.use str` | `str_len str_eq emit_str str_chr itoa atoi` |
| `.use io` | `io_print_i64 io_eol io_print_ln` |
| `.use random` | `random_seed random_next random_below` (deterministic, rollback-aware) |
| `.use assert` | `assert_eq assert_ne assert_zero assert_true` (panic on violation) |

```console
$ ha run examples/stdlib_demo.ha
6
45
404
halted: exit=0 steps=291 rites committed=16 reverted=0
```

Full API: [`docs/STDLIB.md`](docs/STDLIB.md).

---

## Hardware: real ARM silicon

The Witness must prove a program before it may target hardware. Then:

```console
$ ha build examples/fib.ha --emit arm64 -o fib.s      # AArch64
$ cc runtime/ha_rt.c fib.s -o fib && ./fib

$ ha build examples/fib.ha --emit arm32 -o fib32.s    # ARMv7-A
$ cc runtime/ha_rt.c fib32.s -o fib32 && ./fib32
```

On silicon, keys become plain addresses -- but the *static proof*
(permission discipline, no leaks, bounded accesses) is inherited from
the Witness, which refused to emit anything unsafe in the first place.

---

## Run the test suite

144 tests cover the lexer, parser, Witness, VM, both emitters, the
loader, every stdlib module, every shipped example and the CLI:

```console
$ ha test
Ran 144 tests in 0.17s
OK
```

---

## Examples

| file | what it shows |
|---|---|
| `hello.ha` | first words |
| `sum100.ha` | the classic loop |
| `fib.ha` | recursion across rites |
| `keys_buffer.ha` | linear keys in earnest |
| `atomic_rites.ha` | `revert` as an instruction |
| `refused_copy.ha` | the Witness refusing a copy |
| `safe_crash.ha` | a fault caught, rolled back, explained |
| `borrowed_pen.ha` | `lend`/`take` -- borrow-checked assembly |
| `tail_spin.ha` | tail calls: constant-stack loops |
| `carve_me.ha` | `carve` -- one owner becomes two |
| `panic_button.ha` | `panic` -- the crash that cannot leak |
| `holy_dice.ha` | deterministic, rollback-aware randomness |
| `stdlib_demo.ha` | the stdlib at work |

---

## Documentation

* [`docs/SPEC.md`](docs/SPEC.md) -- the complete language specification (v0.2)
* [`docs/DESIGN.md`](docs/DESIGN.md) -- the ideas, their ancestry, what is genuinely new
* [`docs/STDLIB.md`](docs/STDLIB.md) -- the standard library API

## Project layout

```
Holy-Arm/
  ha                  # run the toolchain from a checkout (no install)
  holyarm/            # lexer . parser . witness . vm . emitters . cli
    stdlib/           # math . mem . str . io . random . assert  (.ha)
  runtime/ha_rt.c     # 60-line C runtime for hardware builds
  examples/           # 13 annotated programs
  tests/              # 144 tests
  docs/               # SPEC . DESIGN . STDLIB
  install.sh          # Termux one-shot installer
```

## Roadmap

floats/SIMD . atomics . macros . multiple files & a linker .
interprocedural key proof . hardware lowering for transactional
rollback . a JIT . self-hosting

## License

[GPL-3.0-or-later](LICENSE) -- (c) Genom-C

---

<div align="center">
<sub>Holy Arm v0.2 "Vesper" -- assembly, but blessed.</sub>
</div>
