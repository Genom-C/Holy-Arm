; ---------------------------------------------------------------
; holy_dice.ha -- deterministic entropy from the Reliquary.
;
; `.use random` splices the stdlib's random module in.  Its state
; lives in a relic -- a named global that STILL respects rollback:
; a rite that reverts un-rolls the dice stream with it.
; Same seed, same width, same throws -- forever.
;
;   $ ha run examples/holy_dice.ha
;   4
;   2
;   5
;   halted: exit=0 steps=42 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

.use random

rite main:
    mov x0, #2024
    bl  random_seed
    mov x0, #6
    bl  random_below
    add x0, x0, #1          ; faces are 1..6
    emit x0, dec
    mov x0, #6
    bl  random_below
    add x0, x0, #1
    emit x0, dec
    mov x0, #6
    bl  random_below
    add x0, x0, #1
    emit x0, dec
    halt
