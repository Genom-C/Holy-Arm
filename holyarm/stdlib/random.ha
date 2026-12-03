; =========================================================================
; random.ha -- the Holy Arm standard library: deterministic entropy.
;
; The generator is a Lehmer / LCG stream whose state lives in a relic,
; so it persists across rites yet stays inside the transactional model:
; a `revert` rolls the stream back too.  Fully deterministic: the same
; program, width and seed always produce the same sequence, which makes
; reproducible builds and repeatable simulations possible.
;
;   random_seed   x0 = seed       -> restart the stream
;   random_next                 -> x0 = new 32-bit-ish value
;   random_below  x0 = n > 0     -> x0 = uniform value in [0, n)
;
; In .32 mode the state wraps modulo 2^32 (an LCG of its own), so both
; widths produce valid streams from the same source.
; =========================================================================

relic rng_state: word #577171257642139741

rite random_seed:
    set x0, rng_state
    ret

rite random_next:
    get x1, rng_state
    mul x1, x1, #6364136223846793005
    add x1, x1, #1442695040888963407
    set x1, rng_state
    lsr x0, x1, #16
    ret

rite random_below:
    mov x4, x0                   ; n (callee-saved across the call)
    bl random_next
    mod x0, x0, x4
    ret
