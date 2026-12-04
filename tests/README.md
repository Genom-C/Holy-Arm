# Holy Arm tests

Self-checking Holy Arm programs. Each program computes its own pass /
fail result and signals it through the exit code and stdout -- no test
framework, no foreign tooling.

| Program            | What it checks                                            | Expected output    | Expected exit |
|--------------------|-----------------------------------------------------------|--------------------|---------------|
| `encoder.harm`     | encoder builders against golden A64 constants             | `fails=0`          | 9             |
| `encoder64.harm`   | full encoder differential: 160 builder cases + 18 move-immediate sequences against the reference oracle | `fails=0` | 9 |
| `smoke-lexer.harm` | tokenizer over `tests/sample.txt`                         | `tokens: 9`        | 9             |

The development-side reference pipeline (dev machines only; never
shipped with the language) assembles and runs these programs on real
AArch64 machine code. Once the self-hosted `harc` reaches milestone M2
(see docs/NAKED-METAL.md), these same sources are built by `harc`
itself and the outputs are compared byte-for-byte against the
reference build as part of the release checklist.
