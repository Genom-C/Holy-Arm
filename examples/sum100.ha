; ---------------------------------------------------------------
; sum100.ha -- a classic loop: 1 + 2 + ... + 100 = 5050
;
;   $ ha run examples/sum100.ha
;   5050
; ---------------------------------------------------------------

.64

rite main:
    mov  x1, #0            ; x1 = sum
    mov  x2, #1            ; x2 = i
loop:
    add  x1, x1, x2
    add  x2, x2, #1
    cmp  x2, #100
    b.le loop              ; flags from cmp: loop while i <= 100
    emit x1, dec
    halt
