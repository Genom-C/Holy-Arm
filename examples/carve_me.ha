; ---------------------------------------------------------------
; carve_me.ha -- CARVE: one linear key becomes exactly two.
;
; The source key dies; two fresh keys are born over the low and
; high halves of the same memory.  Ownership is conserved: exactly
; one owner per key, before and after.  No aliasing is possible
; because the halves are disjoint and equally linear.
;
;   $ ha run examples/carve_me.ha
;   LH
;   halted: exit=0 steps=17 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #16, rw
    mov  x1, #'L'
    strb x1, [x0]          ; low half, byte 0
    mov  x1, #'H'
    strb x1, [x0, #8]      ; high half, byte 0
    carve x0, x5, x6       ; one owner becomes two owners
    ldrb x2, [x5]          ; first byte of the low key
    emit x2, char
    ldrb x3, [x6]          ; first byte of the high key
    emit x3, char
    emit.s "\n"
    free x5
    free x6
    halt
