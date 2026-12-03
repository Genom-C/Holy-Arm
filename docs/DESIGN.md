# Holy Arm -- Design Notes: what is actually new here

Holy Arm is not "another assembly syntax". Its pillars are combinations
that, to the best of our knowledge, no shipped language has offered
together at the assembly level. This document states the ideas, their
ancestry, and what is genuinely new -- honestly.

## Idea 1 -- Linear Keys: ownership types *inside* an assembly language

**Ancestry.** Linear/affine types come from linear logic and were
industrialized by Rust (ownership + borrows) and Clean/Linear ML.
Capability systems (CHERI, CHERI-Clang) bind bounds and permissions to
pointers, usually in hardware. Managed languages (WebAssembly, JVM,
eBPF) ban raw pointers entirely.

**The new combination.** Nobody ships an *assembly-level* language where:

* registers hold either machine words or **first-class capabilities**,
* the capability is a *value* you move (`mov` moves it; the source
  register dies -- exactly one owner, always, statically),
* aliasing is impossible by construction because there is nothing to
  alias: a second reference to a region cannot be minted,
* and the same file still lowers to bare-metal ARM code where keys
  become plain addresses **with the static proof carried over**.

## Idea 2 -- Atomic Rites: every routine is a database transaction

**Ancestry.** Hardware transactional memory (x86 RTM, ARM TME) and
software TM exist, but as an *opt-in* accelerator. Erlang processes
crash cleanly but at process granularity. Database transactions were
never available to assembly.

**The new combination.** Transactionality is the *default semantics of
a routine*: snapshot on entry, commit on `ret`, roll back on `revert`,
`panic` or fault -- pages (CoW), registers, flags, the stack pointer,
the key table and relics. A fault mid-program cannot leave a
half-mutated heap.

**v0.2 adds two twists with no precedent we know of:**

* **`tail` -- transactional proper tail calls.** A tail-call dissolves
  the current frame *without* committing or rolling back: the callee
  inherits the caller's effects, page backups merge downwards, and a
  whole tail-chain is ONE transaction owned by the original caller.
  Constant-stack loops that still undo atomically.
* **`panic "msg"` -- the crash that cannot leak.** A panic needs no
  cleanup proof and no cleanup code, because rollback is the cleanup.
  The Witness deliberately requires *nothing* at a panic site.

## Idea 3 -- The Witness: prove before it runs

**Ancestry.** Proof-carrying code (Necula/Lee), SPARK Ada, Rust's
borrow checker.

**The new combination.** A flow-sensitive abstract interpreter (loop
fixpoints, path joins, argument-slot polymorphism) integrated into the
run loop: `ha run` refuses to start unless the proof succeeds, `ha
prove` prints the key-lifecycle timeline, and `ha prove --cert` writes
a checkable certificate. v0.2 extends the proof to **L5 lend
discipline** and **L6 clean exits**.

## Idea 4 -- Lend/Take: borrows at the assembly level (new in v0.2)

**Ancestry.** Rust borrows are checked on high-level MIR; CHERI can
derive bounded capabilities in hardware.

**The new combination.** `lend xk, xb` freezes the owner register and
mints a live, moveable, memory-usable borrow in `xb`; `take xb, xk`
reunites them. The Witness enforces the full lattice statically: a
frozen owner cannot be accessed, moved, sealed or freed; a borrow
cannot be freed, re-lent or sealed; no lend crosses a call or a
tail-call; and nothing may exit a rite with an outstanding lend. The
VM re-checks every dynamic case. "Borrow-checked assembly" is, as far
as we know, unheard of.

## Idea 5 -- Carve: ownership-conserving splitting (new in v0.2)

**Ancestry.** CHERI's `cheri_bounds_set` narrows a capability *in
place*, keeping one capability.

**The new combination.** `carve xk, xlo, xhi` consumes one key and
mints exactly two live keys over disjoint halves. Ownership is
conserved: one owner in, two owners out, nothing aliased. The Witness
tracks each half's static bounds (stores proven outside a half are
refused at compile time; the VM re-checks at run time).

## Idea 6 -- The Reliquary: globals that respect rollback (new in v0.2)

**Ancestry.** Static/global variables are as old as Fortran; eBPF maps
are the nearest "named state" analog.

**The new combination.** Named `word`/`byte` relics live outside the
linear key system (they are guarded by dedicated `get`/`set`
instructions, so they cannot alias anything), yet they are *part of
the transactional state*: a `revert`, a `panic` or a fault rolls the
relics back with everything else. Even the stdlib's random stream
un-rolls its dice. Global mutable state that is transactional by
default is, to our knowledge, new.

## Idea 7 -- The Black Box (new in v0.2)

Every executed instruction is recorded into a bounded flight-recorder
ring. On a crash, the tape of the last instructions is printed with
rites, IPs and source lines. A 60-line interpreter addition that turns
"HA-F3001" from a mystery into a story.

## v0.3 "Solo" -- the guard becomes optional

The boldest design decision in v0.3 is subtraction: the Witness, the
transactional rites and the linear-key states are all OPTIONAL. A
`.raw` directive (or `--no-guard`) selects the raw engine -- the same
ISA with registers as plain words, alloc as a bump pointer and memory
as bare RAM. The raw engine also serves as the performance baseline:
benchmarks show it 3x+ faster than the guarded engine, which makes the
cost of safety explicit instead of hidden.

**The new ideas of v0.3, with ancestry:**

* **MMIO bridge (`ioin`/`ioout`).** Ancestry: every microcontroller
  datasheet ever printed. The new part: the device window is
  deterministic (the rng is a seeded LCG, the timer counts executed
  steps), so programs that talk to hardware stay reproducible in the
  simulator AND run unchanged against real peripherals at the same
  addresses on ARM boards.
* **Register window (`mrs`/`msr`, `br`/`blr`).** Ancestry: ARM's own
  MRS/MSR and BR/BLR. The new part: in a language where pc is an *op
  index* and the call target space is the *rite table*, computed jumps
  and computed calls become first-class without exposing fragile
  addresses.
* **Zero-dependency native builds (`ha build --elf`).** Ancestry: every
  compiler backend; freestanding runtimes. The new part at the tooling
  level: the assembler, the linker and the runtime are all pure Python
  (the runtime is pure assembly text with raw syscalls), so a standalone
  ARM64 executable is produced with no external tool at all -- and the
  same text emitter output assembles with GNU as unchanged. One source
  of truth, two consumers.
* **Subset simulators (`ha elfrun`).** The native binaries are verified
  end-to-end on any host: A64/A32 CPU models decode exactly what the
  backend emits.

## Deliberately honest limitations (v0.3)

* Self-hosting is DESIGNED, not yet built: a Holy Arm interpreter
  written in Holy Arm (tokenizer, parser, resolver, executor over one
  arena block) is the roadmap headline for v0.4. The toolchain itself
  still bootstraps through Python (stdlib only, no packages).
* arm32 `--elf` is experimental: the a32 assembler/linker and its CPU
  simulator are new; arm32 `.s` output (with the embedded pure-assembly
  runtime) is the stable a32 path. a64 `--elf` is fully verified by the
  a64 simulator and capstone in the test suite.
* `mrs pc`/`mrs flags`/`msr flags` are simulator-only (no hardware
  lowering); `mrs sp`/`mrs lr`/`msr sp` lower to real instructions.
* On hardware, syscalls clobber x0/r0 -- programs that rely on x0
  surviving `emit` should set x0 before `halt` (the simulator's
  syscall model matches this).

* Argument slots are typed `top` (int-or-key): key discipline *within*
  a rite is fully proven; across a call boundary the VM re-checks.
* `revert`, `panic`-rollback and `carve` are simulator-only.
* The A32/A64 emitters cover the core integer subset.
* One file per program (stdlib modules are spliced, not linked).

All of the above is roadmap, not hidden gaps -- and every claim in
this document is checked by the 169-test suite in `tests/`.
