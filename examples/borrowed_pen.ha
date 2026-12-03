; ---------------------------------------------------------------
; borrowed_pen.ha -- Lend/Take: scoped borrows at the assembly level.
;
; `lend` freezes the owner register and hands a live borrow to a
; second register.  While the borrow is out, the owner is frozen:
; the Witness refuses any access through it, any move of it, any
; seal or free of it.  `take` returns the borrow; the owner wakes.
;
;   $ ha run examples/borrowed_pen.ha
;   2121
;   2121
;   halted: exit=0 steps=15 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #16, rw
    lend x0, x1            ; the borrow lives in x1; x0 is frozen
    mov  x2, #2121
    str  x2, [x1]          ; write THROUGH the borrow
    ldr  x3, [x1]          ; read THROUGH the borrow
    emit x3, dec
    take x1, x0            ; hand the pen back
    ldr  x4, [x0]          ; the owner is awake again
    emit x4, dec
    free x0
    halt
