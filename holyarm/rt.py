"""Holy Arm embedded runtime (v0.3 "Solo") -- pure assembly, zero C.

The whole Holy Arm toolchain depends on NOTHING outside itself: no C
compiler, no C runtime, no libc.  When a program is lowered to real
ARM code, this module provides the tiny machine support that remains:
a bump allocator, console output, one byte of input, soft division, a
clean halt and a clean panic -- all in pure assembly, speaking raw
Linux syscalls.

Rendered by `ha build --emit arm64|arm32` directly into the emitted
.s file (no external runtime file exists at all), and encoded into
machine code by `ha build --elf`.

Syscalls (Linux EABI):
  A64: x8 = number; exit=93 write=64 read=63   svc #0
  A32: r7 = number; exit=1  write=4  read=3    svc 0x00000000
"""

from __future__ import annotations

ARENA_SIZE = 1 << 20          # 1 MiB bump arena for hardware builds


def _a64_text(mode: str) -> str:
    """AArch64 runtime as GNU-as source. rheap = x28 (never touched by
    generated rites, which keep their callee-saved set in x19-x26)."""
    hear_eof = "movn\tw0, #0" if mode == ".64" else \
        "movz\tw0, #0xFFFF\n\tmovk\tw0, #0xFFFF, lsl #16"
    return f"""
// ---------------- embedded runtime (pure assembly, no libc) ----------------
\t.text
\t.global\t_start
_start:
\tadrp\tx28, ha_arena
\tadd\tx28, x28, :lo12:ha_arena
\tbl\tha_main
// exit(x0) -- x0 is already the Holy Arm exit code
ha_rt_halt:
\tmov\tx8, #93
\tsvc\t#0

// bump allocator: x0 = size -> x0 = 16-byte-aligned address
ha_rt_alloc:
\tmov\tx9, x0
\tadd\tx10, x28, #15
\tmovn\tx11, #15
\tand\tx0, x10, x11
\tadd\tx28, x0, x9
\tret

ha_rt_free:
\tret

// write(1, ptr, len) helper: x0 must already be fd 1 setup
// console char: x0 = value
ha_rt_emit_char:
\tadrp\tx9, ha_scratch
\tadd\tx9, x9, :lo12:ha_scratch
\tstrb\tw0, [x9]
\tmov\tx0, #1
\tmov\tx1, x9
\tmov\tx2, #1
\tmov\tx8, #64
\tsvc\t#0
\tret

// NUL-terminated string: x0 = pointer
ha_rt_print:
\tmov\tx1, x0
1:\tldrb\tw2, [x1]
\tcbz\tw2, 2f
\tadd\tx1, x1, #1
\tb\t1b
2:\tsub\tx2, x1, x0
\tmov\tx1, x0
\tmov\tx0, #1
\tmov\tx8, #64
\tsvc\t#0
\tret

// one byte of input: -> x0 = byte, or all-ones at end of input
ha_rt_hear:
\tadrp\tx9, ha_scratch
\tadd\tx9, x9, :lo12:ha_scratch
\tmov\tx0, #0
\tmov\tx1, x9
\tmov\tx2, #1
\tmov\tx8, #63
\tsvc\t#0
\tcbz\tx0, 1f
\tldrb\tw0, [x9]
\tret
1:\t{hear_eof}
\tret

// signed decimal: x0 = value (prints digits + newline, like the simulator)
ha_rt_emit_dec:
\tsub\tsp, sp, #48
\tadd\tx9, sp, #47
\tmov\tx1, x0
\tcmp\tx1, #0
\tb.ge\t2f
\tneg\tx1, x1
2:\tmov\tx11, #10
3:\tudiv\tx12, x1, x11
\tmsub\tx13, x12, x11, x1
\tadd\tx13, x13, #48
\tsub\tx9, x9, #1
\tstrb\tw13, [x9]
\tmov\tx1, x12
\tcbnz\tx1, 3b
\tcmp\tx0, #0
\tb.ge\t4f
\tsub\tx9, x9, #1
\tmov\tx14, #45
\tstrb\tw14, [x9]
4:\tmov\tx2, sp
\tadd\tx2, x2, #48
\tsub\tx2, x2, x9
\tmov\tx0, #1
\tmov\tx1, x9
\tmov\tx8, #64
\tsvc\t#0
\tbl\tha_rt_newline
\tadd\tsp, sp, #48
\tret

// hexadecimal: x0 = value (prints 0x... + newline, like the simulator)
ha_rt_emit_hex:
\tsub\tsp, sp, #48
\tadd\tx9, sp, #47
\tmov\tx11, #16
3:\tudiv\tx12, x0, x11
\tmsub\tx13, x12, x11, x0
\tcmp\tx13, #9
\tb.ls\t5f
\tadd\tx13, x13, #87
\tb\t6f
5:\tadd\tx13, x13, #48
6:\tsub\tx9, x9, #1
\tstrb\tw13, [x9]
\tmov\tx0, x12
\tcbnz\tx0, 3b
\tsub\tx9, x9, #1
\tmov\tx13, #120
\tstrb\tw13, [x9]
\tsub\tx9, x9, #1
\tmov\tx13, #48
\tstrb\tw13, [x9]
\tmov\tx2, sp
\tadd\tx2, x2, #48
\tsub\tx2, x2, x9
\tmov\tx0, #1
\tmov\tx1, x9
\tmov\tx8, #64
\tsvc\t#0
\tbl\tha_rt_newline
\tadd\tsp, sp, #48
\tret

// newline helper
ha_rt_newline:
\tadrp\tx9, ha_newline
\tadd\tx9, x9, :lo12:ha_newline
\tmov\tx0, #1
\tmov\tx1, x9
\tmov\tx2, #1
\tmov\tx8, #64
\tsvc\t#0
\tret

// panic: x0 = message pointer -- print, newline, exit 1
ha_rt_panic:
\tbl\tha_rt_print
\tbl\tha_rt_newline
\tmov\tx0, #1
\tb\tha_rt_halt

// ---------------- runtime data ----------------
\t.section\t.rodata
ha_newline:
\t.byte\t10
\t.data
\t.balign\t8
ha_scratch:
\t.byte\t0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
\t.balign\t16
\t.global\tha_arena
ha_arena:
\t.skip\t{ARENA_SIZE}
"""


def _a32_text(mode: str) -> str:
    """ARMv7-A runtime as GNU-as source. Soft division (v7-A has no
    guaranteed hardware divider). Heap pointer: r8. The generated code
    keeps callee-saved r4-r11, so the runtime saves/restores any of
    them it touches."""
    hear_eof = "mvn\tr0, #0" if mode == ".64" else \
        "ldr\tr0, =0xFFFFFFFF"
    return f"""
// ---------------- embedded runtime (pure assembly, no libc) ----------------
\t.text
\t.syntax unified
\t.arm
\t.global\t_start
_start:
\tldr\tr8, =ha_arena
\tbl\tha_main
// exit(r0)
ha_rt_halt:
\tmov\tr7, #1
\tsvc\t0x00000000

// bump allocator: r0 = size -> r0 = 16-byte-aligned address
ha_rt_alloc:
\tpush\t{{r1, r9}}
\tmov\tr9, r0
\tadd\tr0, r8, #15
\tbic\tr0, r0, #15
\tadd\tr9, r0, r9
\tmov\tr8, r9
\tpop\t{{r1, r9}}
\tbx\tlr

ha_rt_free:
\tbx\tlr

// ---- soft unsigned divide: r0 = n, r1 = d -> r0 = quotient, r1 = remainder
// (callers guard d != 0 -- `div` by #0 is a fault in the language)
ha_rt_udivmod:
\tmov\tr2, #0
\tmov\tr3, #0
\tmov\tr12, #32
1:\tmov\tr3, r3, lsl #1
\torr\tr3, r3, r0, lsr #31
\tmov\tr0, r0, lsl #1
\tcmp\tr3, r1
\tsubhs\tr3, r3, r1
\tadc\tr2, r2, r2
\tsubs\tr12, r12, #1
\tbne\t1b
\tmov\tr1, r3
\tmov\tr0, r2
\tbx\tlr

// ---- soft signed divide (C truncation; remainder keeps the dividend sign)
ha_rt_sdivmod:
\tpush\t{{r4, r5, lr}}
\tmov\tr4, #0
\tmov\tr5, #0
\tcmp\tr0, #0
\tbge\t1f
\trsb\tr0, r0, #0
\tmov\tr5, #1
1:\tcmp\tr1, #0
\tbge\t2f
\trsb\tr1, r1, #0
\teor\tr4, r4, #1
2:\tbl\tha_rt_udivmod
\tcmp\tr5, #0
\trsbne\tr1, r1, #0
\tcmp\tr4, #0
\trsbne\tr0, r0, #0
\tpop\t{{r4, r5, pc}}

// console char: r0 = value
ha_rt_emit_char:
\tpush\t{{r1, r2, lr}}
\tldr\tr1, =ha_scratch
\tstrb\tr0, [r1]
\tmov\tr0, #1
\tmov\tr2, #1
\tmov\tr7, #4
\tsvc\t0x00000000
\tpop\t{{r1, r2, pc}}

// NUL-terminated string: r0 = pointer
ha_rt_print:
\tpush\t{{r2, lr}}
\tmov\tr2, r0
1:\tldrb\tr1, [r2]
\tadd\tr2, r2, #1
\tcmp\tr1, #0
\tbne\t1b
\tsub\tr2, r2, r0
\tsub\tr2, r2, #1
\tmov\tr7, #4
\tmov\tr1, r0
\tmov\tr0, #1
\tsvc\t0x00000000
\tpop\t{{r2, pc}}

// one byte of input: -> r0 = byte, or all-ones at end of input
ha_rt_hear:
\tpush\t{{r1, r2, lr}}
\tldr\tr1, =ha_scratch
\tmov\tr0, #0
\tmov\tr2, #1
\tmov\tr7, #3
\tsvc\t0x00000000
\tcmp\tr0, #1
\tbne\t2f
\tldrb\tr0, [r1]
\tpop\t{{r1, r2, pc}}
2:\t{hear_eof}
\tpop\t{{r1, r2, pc}}

// signed decimal: r0 = value (prints digits + newline, like the simulator)
ha_rt_emit_dec:
\tpush\t{{r1, r2, r4, r5, lr}}
\tldr\t r5, =ha_decbuf+47
\tmov\tr4, r0
\tcmp\tr0, #0
\tbge\t3f
\trsb\tr0, r0, #0
3:\tbl\tha_rt_udivmod
\tadd\tr1, r1, #48
\tsub\tr5, r5, #1
\tstrb\tr1, [r5]
\tcmp\tr0, #0
\tbne\t3b
\tcmp\tr4, #0
\tbge\t4f
\tsub\tr5, r5, #1
\tmov\tr1, #45
\tstrb\tr1, [r5]
4:\tldr\tr2, =ha_decbuf+48
\tsub\tr2, r2, r5
\tmov\tr0, #1
\tmov\tr1, r5
\tmov\tr7, #4
\tsvc\t0x00000000
\tbl\tha_rt_newline
\tpop\t{{r1, r2, r4, r5, pc}}

// hexadecimal: r0 = value (prints 0x... + newline, like the simulator)
ha_rt_emit_hex:
\tpush\t{{r1, r2, r4, r5, lr}}
\tldr\tr5, =ha_decbuf+47
3:\tbl\tha_rt_udivmod
\tcmp\tr1, #9
\tbhi\t5f
\tadd\tr1, r1, #48
\tb\t6f
5:\tadd\tr1, r1, #87
6:\tsub\tr5, r5, #1
\tstrb\tr1, [r5]
\tcmp\tr0, #0
\tbne\t3b
\tsub\tr5, r5, #1
\tmov\tr1, #120
\tstrb\tr1, [r5]
\tsub\tr5, r5, #1
\tmov\tr1, #48
\tstrb\tr1, [r5]
\tldr\tr2, =ha_decbuf+48
\tsub\tr2, r2, r5
\tmov\tr0, #1
\tmov\tr1, r5
\tmov\tr7, #4
\tsvc\t0x00000000
\tbl\tha_rt_newline
\tpop\t{{r1, r2, r4, r5, pc}}

// newline helper
ha_rt_newline:
\tpush\t{{r1, r2, lr}}
\tldr\tr1, =ha_newline
\tmov\tr0, #1
\tmov\tr2, #1
\tmov\tr7, #4
\tsvc\t0x00000000
\tpop\t{{r1, r2, pc}}

// panic: r0 = message pointer -- print, newline, exit 1
ha_rt_panic:
\tpush\t{{lr}}
\tbl\tha_rt_print
\tbl\tha_rt_newline
\tmov\tr0, #1
\tb\tha_rt_halt

// ---------------- runtime data ----------------
\t.section\t.rodata
ha_newline:
\t.byte\t10
\t.data
\t.balign\t8
ha_scratch:
\t.byte\t0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
ha_decbuf:
\t.skip\t64
\t.balign\t16
\t.global\tha_arena
ha_arena:
\t.skip\t{ARENA_SIZE}
"""


def runtime_text(target: str, mode: str) -> str:
    if target == "arm64":
        return _a64_text(mode)
    if target == "arm32":
        return _a32_text(mode)
    raise ValueError("unknown target " + target)
