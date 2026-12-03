"""Holy Arm -- the blessed assembly language for ARM 32/64.

A low-level scripting language that keeps assembly's raw power but adds
things raw assembly never had:

  * Linear Keys  -- memory is only reachable through move-only capability
    registers (Rust-grade aliasing safety at assembly level).
  * Atomic Rites -- every rite commits all-or-nothing; faults roll back.
  * The Witness  -- a built-in static prover that refuses unsafe programs
    with precise, human diagnostics before a single instruction runs.
  * Lend/Take    -- scoped borrows, proven statically.
  * The Reliquary-- guarded named globals that still respect rollback.
  * A stdlib     -- math / mem / str / io / random / assert, one `.use`
    directive away.
"""

__version__ = "0.3.0"
TAGLINE = "assembly, but blessed -- now with the guard optional"
