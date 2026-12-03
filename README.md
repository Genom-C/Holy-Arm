<div align="center">

```
                        _   _
       *  .  .        | | | |   ___  _   _ ___ ____ _        _  _
    ______/_\_        | |_| |  / _ \| | | / __|__ /| |__  __| || |
   /  _______\ \      |  _  | | (_) | |_| \__ \ |_ \ '__ \/ _` |__ <  v0.1.0
  |  |  ___  |  |     |_| |_|  \___/ \__,_|___/___/|_/_/\__,_|___/ "First Light"
   \  \_____/ _ /
    \________/ \ \      H O L Y   A R M
      '----'    \_'     the blessed assembly language for ARM 32 / 64
         ~ halo ~
```

**Assembly kept its power. Lost its knives.**

*Linear keys* &nbsp;·&nbsp; *Atomic rites* &nbsp;·&nbsp; *A built-in proof Witness*

[![License: GPLv3](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.8%2B-informational)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/target-ARMv7%20%7C%20AArch64-critical)](#building-for-real-hardware)
[![Tests](https://img.shields.io/badge/tests-55%20passing-brightgreen)](#testing)
[![Status](https://img.shields.io/badge/status-v0.1%20First%20Light-orange)](#roadmap)

</div>

---

## Why Holy Arm exists

Raw assembly gives you the whole machine -- including the ability to
shoot your own memory. Holy Arm keeps the machine **bare metal** but
removes the ways you can hurt yourself, using three ideas that (to the
best of our knowledge) no shipped language has ever combined at the
assembly level:

| | Idea | In one line |
|---|---|---|
| **1** | **Linear Keys** | memory is reachable *only* through move-only capability registers -- Rust's ownership discipline, written in assembly vocabulary |
| **2** | **Atomic Rites** | every routine is a database transaction: `ret` commits, `revert`/fault rolls back -- all-or-nothing assembly |
| **3** | **The Witness** | a built-in static prover refuses unsafe programs *before* instruction one, and shows you the proof |

A fault in Holy Arm cannot leave a half-written heap. A use-after-free
is refused *by the toolchain*, not discovered in production. And the
same file can still be lowered to real A64/A32 code, because on real
silicon the proof -- not the hardware -- is your guardian.

> Full design rationale and honest novelty analysis:
> [docs/DESIGN.md](docs/DESIGN.md) · Formal behavior: [docs/SPEC.md](docs/SPEC.md)

---

## Table of contents

1. [Install (Termux first)](#install)
2. [60-second tour](#60-second-tour)
3. [The Witness in action](#the-witness-in-action)
4. [The transactional machine](#the-transactional-machine)
5. [Language](#language)
6. [Instruction set](#instruction-set)
7. [Calling convention](#calling-convention)
8. [Building for real hardware](#building-for-real-hardware)
9. [Architecture](#architecture)
10. [Project layout](#project-layout)
11. [Testing](#testing)
12. [Roadmap](#roadmap)
13. [License](#license)

---

<a name="install"></a>
## Install

### Termux (Android -- ARM in your pocket)

```bash
# one-shot installer
curl -sSL https://raw.githubusercontent.com/Genom-C/Holy-Arm/main/install.sh | bash
```

or by hand:

```bash
pkg update && pkg install python git clang
git clone https://github.com/Genom-C/Holy-Arm.git
cd Holy-Arm
pip install .            # provides the `ha` command
ha run examples/fib.ha   # -> 55
```

### Linux / macOS / Windows (WSL)

```bash
git clone https://github.com/Genom-C/Holy-Arm.git
cd Holy-Arm
pip install .
ha --help
```

### Zero-install (any OS with Python)

```bash
git clone https://github.com/Genom-C/Holy-Arm.git && cd Holy-Arm
python3 ha run examples/hello.ha
```

---

<a name="60-second-tour"></a>
## 60-second tour

```armasm
.64
rite main:
    alloc x0, #64, rw      ; a KEY: 64 bytes, read+write -- a value, not a pointer
    mov   x1, #0
fill:
    mul   x2, x1, x1       ; x2 = i*i
    strb  x2, [x0, x1]     ; store THROUGH the key -- bounds-checked, proof-checked
    add   x1, x1, #1
    cmp   x1, #10
    b.lt fill
    seal  x0, ro           ; forever read-only, one way
    free  x0               ; the key is consumed -- exactly once, ever
    halt
```

Five things to notice:

* **No pointers.** `[x0]` is legal *only* when `x0` holds a key. An
  integer in `x0` is refused by the Witness and faults in the VM.
* **`mov` of a key is a move.** The source register dies. Two live
  references to one buffer cannot exist. Aliasing is impossible by
  construction.
* **`alloc` is your `malloc`** -- and `free` consumes the key. A
  forgotten `free` is a compile-time error (`HA-E1004 leaked key`).
* **`seal` downgrades forever.** A sealed key rejects stores -- proven
  statically when visible, faulting dynamically when not.
* **`.64` / `.32`** is one source for both ARM widths.

---

<a name="the-witness-in-action"></a>
## The Witness in action

Take `examples/refused_copy.ha` -- it moves a key, then tries the dead
register:

```console
$ ha run examples/refused_copy.ha
HA-E1002 [error]: use of a moved away key
  --> line 29, col 5
   |
29 |     str   x1, [x0]          ; REFUSED: x0 was moved away
   |     ^
this key was already moved away; dead keys cannot be used
hint: every key lives exactly once -- allocate a fresh one

RESULT: REFUSED -- 1 error(s)
```

And a healthy program gets a **proof report** (`ha prove`):

```console
$ ha prove examples/keys_buffer.ha
key lifecycle
  key#0      alloc 64B rw@15 -> write@19 -> read@26 -> sealed read-only@32 -> freed@33

RESULT: PROVEN SAFE -- 18 ops in 1 rite(s), 1 load(s) and 1 store(s) proven,
1 key(s) tracked
```

Four laws, proven per rite: **key discipline** (no copy, no alias, no
leak), **bounded memory** (static accesses inside bounds), **total
init** (no uninitialized reads), **key purity** (keys never enter
arithmetic). Whatever the Witness cannot prove, the VM still checks at
run-time -- two independent layers.

---

<a name="the-transactional-machine"></a>
## The transactional machine

`examples/atomic_rites.ha` -- a helper writes `77` over our `111`,
then calls `revert`:

```armasm
rite ghost:
    mov   x4, #77
    str   x4, [x0]         ; 77 overwrites 111 (transiently!)
    revert                 ; ...undo everything this rite did
```

```console
$ ha run examples/atomic_rites.ha
111
halted: exit=0 steps=11 rites committed=1 reverted=1
```

`111` survives, because a rite is a **transaction**: registers, the
key table, the heap and every written 4 KiB page (copy-on-write)
snapshots on entry and either **commits** (`ret`) or **rolls back**
(`revert` / fault). Even a crash is civilized -- `safe_crash.ha`
computes a bad offset at run-time:

```console
$ ha run examples/safe_crash.ha
HA-F3001 [runtime fault]: out-of-bounds access blocked
  --> line 25
   |
25 |     str   x1, [x0, x2]     ; BLOCKED: byte 64..71 of a 16-byte key
   | ^
`str` touches byte 64..71 of a 16B key in x0
hint: the machine rolled back to protect memory

rollback: rites [main] were atomically undone -- no partial state survived
```

The same program in C would silently corrupt memory. Here the machine
would not even *hold* a half-written state.

---

<a name="language"></a>
## Language

```ebnf
program  := [".32" | ".64"] rite+            ; width first, then rites
rite     := "rite" IDENT ":" { label | instruction | comment }
comment  := ";" ... | "//" ...
immediates := #42  #-7  #0xFF  #'A'
memory   := [xk]  |  [xk, #off]  |  [xk, xr] ; always through a key
```

* Registers `x0..x15` -- width-polymorphic (32-bit inside `.32`).
  Reserved: `x13` (sp), `x14` (lr), `x15` (emitter scratch).
* Values wrap two's-complement at the machine width.
* Flags: `Z`, `N` from `cmp`; branches `b.lt/le/gt/ge` read the sign
  (no overflow flag in v0.1 -- documented in the spec).

<a name="instruction-set"></a>
### Instruction set (v0.1 -- `ha isa` prints this)

| group | instructions |
|---|---|
| data | `mov` |
| arithmetic | `add` `sub` `mul` `and` `orr` `eor` `lsl` `lsr` `asr` `cmp` |
| control | `b` `b.eq` `b.ne` `b.lt` `b.le` `b.gt` `b.ge` `cbz` `cbnz` `bl` `ret` `halt` |
| keys | `alloc` `seal` `free` |
| memory | `ldr` `str` `ldrb` `strb` |
| console | `emit` (dec/hex/char) `emit.s` |
| transaction | `revert` |
| other | `nop` |

<a name="calling-convention"></a>
### Calling convention

| group | registers | rule |
|---|---|---|
| arguments / returns | `x0`-`x3` | caller-saved; **keys return in their slot** |
| callee-saved | `x4`-`x11` | preserved across `bl` (the emitter saves what each rite writes) |
| caller-saved | `x12` | clobbered by `bl`; holding a key here is refused |
| reserved | `x13` `x14` `x15` | sp / lr / scratch |

Return value: `x0`. A rite that receives a key **must** return it in
its argument slot or `free` it.

---

<a name="building-for-real-hardware"></a>
## Building for real hardware

The Witness must prove a program before it may target silicon:

```console
$ ha build examples/fib.ha --emit arm64 -o fib.s
emitted fib.s (arm64)

$ cc runtime/ha_rt.c fib.s -o fib && ./fib      # Termux: pkg install clang
55
```

| target | flag | ISA |
|---|---|---|
| AArch64 phones / SBCs | `--emit arm64` | ARMv8-A, registers `x0..x30` |
| 32-bit ARM | `--emit arm32` | ARMv7-A, registers `r0..r12` |

What changes on hardware: keys become plain addresses, `alloc/free`
call the tiny runtime (`runtime/ha_rt.c`), and `seal` emits *no
code at all* -- the permission was already proven. The static
guarantee travels with your binary; the dynamic checks stay behind in
the simulator. `revert` is simulator-only in v0.1.

---

<a name="architecture"></a>
## Architecture

```
            examples/*.ha
                 |
                 v
   +---------- LEXER ----------+
   |  tokens, exact positions  |
   +---------------------------+
                 v
   +---------- PARSER ---------+
   |  ISA-validated IR, rites  |
   +---------------------------+
                 v
   ++++++++++++ WITNESS ++++++++++++
   +  abstract interpreter:        +
   +  CFG blocks, loop fixpoints,  +
   +  path joins, key lifecycles   +
   +++++++++++++++++++++++++++++++++
        |                       |
        v (refused?)            v (proven)
   HA-Exxxx + caret      +---------------- HA-VM ----------------+
   precise diagnostics   | deterministic 32/64-bit simulator      |
   (run/prove/build      | atomic rites, page-CoW rollback,       |
    all refuse)          | key table, faults -> cascade rollback  |
                         +------------------+---------------------+
                                            |
                                            v
                              +---------- EMITTER ----------+
                              | A64: movz/movk, stp/ldp ...  |
                              | A32: movw/movt, push/pop ... |
                              +---------------+--------------+
                                              v
                              cc runtime/ha_rt.c out.s -o demo
```

<a name="project-layout"></a>
## Project layout

```
Holy-Arm/
├── ha                    # zero-install launcher (./ha run ...)
├── holyarm/              # the toolchain -- fully modular
│   ├── lexer.py          # tokens with exact line:col
│   ├── parser.py         # ISA-validated IR
│   ├── isa.py            # single table of truth for all mnemonics
│   ├── witness.py        # the static prover (abstract interpreter)
│   ├── vm.py             # 32/64-bit simulator with atomic rites
│   ├── emit_arm.py       # A64 / A32 lowering
│   ├── errors.py         # structured diagnostics + carets + hints
│   └── cli.py            # ha run | prove | build | isa | test
├── examples/             # runnable + one intentional refusal
├── tests/                # 55 tests: lexer..emitters, VM, witness
├── docs/                 # SPEC.md (behavior) · DESIGN.md (novelty)
├── runtime/ha_rt.c       # tiny C runtime for emitted assembly
├── install.sh            # Termux one-shot installer
└── LICENSE               # GPLv3
```

<a name="testing"></a>
## Testing

```console
$ ha test
Ran 55 tests in 0.05s
OK
```

The suite covers the lexer, parser, every Witness law (positive and
negative), VM semantics (loops, calls, transactions, faults, rollback,
32/64-bit wrap), both emitters, and every shipped example. The console
outputs shown above are real transcripts of these tests passing.

---

<a name="roadmap"></a>
## Roadmap

| version | theme | items |
|---|---|---|
| **v0.1 (now)** | First Light | core ISA, linear keys, atomic rites, Witness, A64/A32 emission |
| v0.2 | Borrowing | scoped `lend`/borrows, interprocedural key proof, real key returns in any slot |
| v0.2 | Ergonomics | constants, macros, `.include`, data sections, better A32 immediates |
| v0.3 | Machines | hardware lowering for `revert` (journal + undo pass), interrupt hooks, MMIO keys |
| v0.4 | Speed | bytecode cache, threaded VM, optional A64 JIT |
| someday | Self-hosting | the compiler written in Holy Arm |

---

<a name="license"></a>
## License

Holy Arm is **free software**: [GPLv3](LICENSE) -- the GNU General
Public License v3 or later. Share it, study it, fork it; improvements
belong to everyone.

<div align="center">
<sub>Built for the machines in your pocket. May your rites always commit.</sub>
</div>
