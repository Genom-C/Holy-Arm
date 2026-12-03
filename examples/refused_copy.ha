; ---------------------------------------------------------------
; refused_copy.ha -- what the Witness refuses, and why.
;
; Keys are LINEAR: `mov` of a key is a move (the source dies).
; This program stores through x0 AFTER moving the key to x4.
;
;   $ ha run examples/refused_copy.ha
;   HA-E1002 [error]: use of a moved away key
;      --> line 29, col 5
;      |
;   29 |     str   x1, [x0]          ; REFUSED: x0 was moved away
;      |     ^
;   this key was already moved away; dead keys cannot be used
;   hint: every key lives exactly once -- allocate a fresh one
;
;   RESULT: REFUSED -- 1 error(s)
; ---------------------------------------------------------------
; NOTE: this file intentionally fails.  The Witness stops it before
; any instruction executes.  It ships as the negative test of the
; safety contract -- delete a `free` in any example and you will
; meet the same wall.

.64

rite main:
    alloc x0, #16, rw
    mov   x4, x0            ; x0's key MOVES to x4; x0 is now dead
    mov   x1, #5
    str   x1, [x0]          ; REFUSED: x0 was moved away
    free  x4
    halt
