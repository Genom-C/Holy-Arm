; ---------------------------------------------------------------
; tail_spin.ha -- proper tail calls with transactional frames.
;
; `tail` dissolves the current frame and hands its effects to the
; callee: a loop built from tail calls runs in CONSTANT stack, and
; the whole chain is still ONE transaction owned by the original
; caller -- a single `revert` inside any link undoes every write
; the whole chain ever made.
;
;   $ ha run examples/tail_spin.ha
;   10
;   9
;   ...
;   1
;   halted: exit=0 steps=51 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

rite main:
    mov x0, #10
    bl  countdown
    halt

rite countdown:
    cbz x0, done
    emit x0, dec
    sub  x0, x0, #1
    tail countdown        ; O(1) stack: one frame, forever
done:
    ret
