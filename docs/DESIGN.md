# Holy Arm -- Design Notes: what is actually new here

Holy Arm is not "another assembly syntax". Three of its pillars are
combinations that, to the best of our knowledge, no shipped language
has offered together at the assembly level. This document states the
ideas, their ancestry, and what is genuinely new -- honestly.

## Idea 1 -- Linear Keys: ownership types *inside* an assembly language

**Ancestry.** Linear/affine types come from linear logic and were
industrialized by Rust (ownership + borrows) and Clean/Linear ML.
Capability systems (CHERI, CHERI-Clang, Early Access) bind bounds and
permissions to pointers, usually in hardware. Managed languages
(WebAssembly, JVM, eBPF) ban raw pointers entirely.

**The new combination.** Nobody ships an *assembly-level* language where:

* registers hold either machine words or **first-class capabilities**,
* the capability is a *value* you move (`mov` moves it; the source
  register dies -- exactly one owner, always, statically),
* aliasing is impossible by construction because there is nothing to
  alias: a second reference to a region cannot be minted in v0.1,
* and the same file still lowers to bare-metal ARM code where keys
  become plain addresses **with the static proof carried over**.

"Rust's discipline, expressed with assembly vocabulary" is the
one-line pitch. The Witness enforces it statically; the VM re-checks
it dynamically (defense in depth).

## Idea 2 -- Atomic Rites: every routine is a database transaction

**Ancestry.** Hardware transactional memory (x86 RTM, ARM TME) and
software TM exist, but as an *opt-in* accelerator or library feature.
Erlang processes crash cleanly but at process granularity, not per
call. Database transactions are never available to assembly.

**The new combination.** In Holy Arm, transactionality is the *default
semantics of a routine*: on entry, snapshot; on `ret`, commit; on
`revert` or a fault, roll back -- pages (copy-on-write), registers,
key table, heap. A fault mid-program therefore cannot leave a half-
mutated heap: the whole call chain unwinds to the initial state and
the machine reports exactly which rites were undone. "Crash-only
assembly" and `revert` as an instruction are, as far as we know,
without precedent in a low-level language.

## Idea 3 -- The Witness: an assembly toolchain that *proves before it runs*

**Ancestry.** Proof-carrying code (Necula/Lee), SPARK Ada, ESC/Java,
IRust's borrow checker, and every model checker prove properties of
high-level or annotated code.

**The new combination.** Holy Arm integrates a flow-sensitive abstract
interpreter (loop fixpoints, path joins, argument-slot polymorphism)
directly into the run loop of the language: `ha run` refuses to start
unless the proof succeeds, and `ha prove` prints the key-lifecycle
timeline as a human-readable certificate. A scripting-grade assembly
language whose *default* mode of operation is "prove, then execute,
and show your proof" is the part we have not seen anywhere.

## Deliberately honest limitations (v0.1)

* Argument slots are typed `top` (int-or-key): key discipline inside a
  rite is fully proven; the discipline *across* a call boundary is
  re-checked by the VM, not proven statically yet.
* `revert` is simulator-only; there is no hardware lowering for
  transactional rollback yet.
* The A32/A64 emitters cover the core integer subset only.
* One file, no linker, no floats, no atomics.

All five are the v0.2 roadmap, not hidden gaps: the safety claims
above are exactly what the 55-test suite checks.
