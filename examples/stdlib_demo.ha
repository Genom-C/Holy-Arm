; ---------------------------------------------------------------
; stdlib_demo.ha -- the standard library at work.
;
; One `.use` line per module; rites are spliced in and proven
; together with yours.  gcd(48,18)=6, sqrt(2025)=45, | -404 | = 404.
;
;   $ ha run examples/stdlib_demo.ha
;   6
;   45
;   404
;   halted: exit=0 steps=163 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

.use math
.use io

rite main:
    mov x0, #48
    mov x1, #18
    bl  math_gcd
    bl  io_print_ln          ; 6

    mov x0, #2025
    bl  math_sqrt
    bl  io_print_ln          ; 45

    mov x0, #-404
    bl  math_abs
    bl  io_print_ln          ; 404
    halt
