# Holy Arm v1.0 "Naked Metal" -- engineering status

The v1.0 rebuild makes the whole system real ARM machine language with
zero dependence on any other language or external tool. Nothing in the
shipped tree is written in, or requires, Python, Hare, shell, C, or any
other language: the runtime, the tokenizer and the instruction encoder
are Holy Arm programs, and the only interface to the outside world is
the kernel syscall ABI.

## Validated in this tree

* **The raw system call layer** (`src/sys.harm`): open/read/write/
  close/lseek/mmap/munmap/mkdir/chmod/unlink wrappers speaking the
  Linux EABI directly (AArch64 and ARMv7 shapes selected at assembly
  time by `.if64`). No libc, no runtime.
* **The core runtime** (`src/util.harm`): 1 MiB mmap arenas with a bump
  allocator, doubling dynamic byte buffers, string primitives,
  decimal/hex conversion both ways, FNV-1a, an open-addressing symbol
  table and diagnostics. Pointer-sized state stays width-portable
  through the `ldw`/`stw` macros.
* **The tokenizer** (`src/lex.harm`): identifiers (including leading
  dots), decimal/hex literals, strings with escapes, comments and line
  tracking. Validated end to end: a Holy Arm program opens a file,
  tokenizes it and reports the token count, running on the AArch64
  Linux ABI (tests/smoke-lexer.harm, expected exit 9).
* **The instruction encoder** (`src/enc.harm`): builders for the move
  family (movz/movn/movk), add/sub immediate and shifted-register,
  the logical family (and/or/eor/bic/orn/eon/ands, immediate and
  shifted), bitfield moves (sbfm/bfm/ubfm with the LSL/LSR/ASR
  aliases), divides, multiply-accumulate, conditional select
  (csel/csinc/csinv/csneg), the branch set (b/bl/b.cond/cbz/cbnz/tbz/
  tbnz/br/blr/ret), load/store (scaled and unscaled immediate,
  register offset, pre/post-index), load/store pair, exclusive and
  LSE atomics (ldadd/ldclr/ldeor/ldset/ldsmax/ldsmin/ldumax/ldumin/
  swp/cas), system registers (MSR/MRS over a lookup table), barriers
  (DMB/DSB/ISB with the full option table) and cache operations
  (IC IALLU/IC IVAU, DC ZVA/CVAC/CIVAC/CVAU). Scalar FP follows
  ISO/IEC 60559:2020 through the ARM FPCR/FPSR model.
  Every encoding is differential-tested against an independent
  assembler oracle: 204/204 A64 golden forms, 62/62 A32 golden
  forms, and the self-hosted differential suite (tests/encoder64.harm)
  -- 160 builder cases plus 18 deterministic move-immediate
  sequences including the bitmask-immediate inverse of
  DecodeBitMasks -- all executing as real AArch64 machine code,
  all byte-exact. Instructions outside the builder table remain
  reachable through `.raw`.
  The golden self-checks run as Holy Arm programs:
  tests/encoder.harm and tests/encoder64.harm (expected exit 9,
  zero failures).
* **Examples** (`examples/`): hello, loop sum (5050) and iterative
  Fibonacci (6765) all build and run on real AArch64 code paths.

## In progress (`src/wip/`)

`asm.harm`, `parse.harm` and `enc64.harm` carry the statement loop,
operand parser and A64 encoder of `harc`, the self-hosted assembler.
The operand parser (registers, immediates, labels, memory operands)
and the section/fixup/label infrastructure are complete; the mnemonic
dispatch table and the executable-format writers are being ported
1:1 from the reference pipeline.

## Bootstrap milestones

* **M0 -- foundation (done):** syscalls, runtime, tokenizer, encoders,
  all oracle-validated; smoke tests run on AArch64 code. The encoder
  extension pass (mov/mvn, shifts, extends, mul aliases, cset family,
  ccmp/ccmn, exclusive + LSE atomics, barriers, cache ops, the
  bitmask-immediate encoder and the deterministic move-immediate
  sequencer) is landed and fully differential-tested.
* **M1 -- seed compiler builds a reference program:** the development
  pipeline assembles `src/` into the first `harc` seed; the seed
  compiles `examples/hello.harm` and the output is byte-identical to
  the reference pipeline's output.
* **M2 -- fixed point:** `harc` compiles its own sources; generation 2
  is byte-identical to generation 1.
* **M3 -- ELF32 differential:** the same sources through the A32 path;
  ELF32 outputs byte-identical.
* **M4 -- Mach-O differential:** ad-hoc-signed Mach-O outputs
  byte-identical; SHA-256 (implemented in Holy Arm) signs the blobs.
* **M5 -- seeds shipped:** self-compiled `bin/` executables land on
  main, `install.sh` drives the rebuild-yourself flow, and main flips
  to v1.0 with zero foreign-language code anywhere.

## Layout

    src/sys.harm     raw Linux syscall layer
    src/util.harm    arena, buffers, strings, hash map, diagnostics
    src/lex.harm     tokenizer
    src/enc.harm     A64/A32 instruction builders (oracle-validated)
    src/wip/         harc frontend/encoder work in progress
    examples/        runnable programs
    tests/           self-checking programs (expected exits documented)
