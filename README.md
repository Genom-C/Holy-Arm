<div align="center">

# H O L Y   A R M

**assembly-grade language for real ARM 32/64 silicon**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Status](https://img.shields.io/badge/v1.0-Naked%20Metal%20foundation-8A2BE2.svg)](docs/NAKED-METAL.md)

</div>

---

This branch carries the v1.0 "Naked Metal" rebuild: a Holy Arm system
with **zero dependence on anything but the operating system kernel**.
No other language appears anywhere in the toolchain, the standard
library, the tests or the installer. See docs/NAKED-METAL.md for the
engineering status.

## Layout

    src/sys.harm     raw Linux syscall layer (AArch64 + ARMv7 EABI)
    src/util.harm    arenas, buffers, strings, hashing, symbol table
    src/lex.harm     the tokenizer (tested end to end)
    src/wip/         harc frontend + encoder work in progress
    docs/            the v1.0 engineering notes

## License

[GPL-3.0-or-later](LICENSE) -- (c) Genom-C
