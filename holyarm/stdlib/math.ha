; =========================================================================
; math.ha -- the Holy Arm standard library: integer arithmetic.
;
; Width-polymorphic: behaves correctly in both .32 and .64 programs.
; Every rite keeps its contract:
;
;   math_abs   x0 = n            -> x0 = |n|
;   math_min   x0 = a, x1 = b    -> x0 = smaller (signed)
;   math_max   x0 = a, x1 = b    -> x0 = larger  (signed)
;   math_pow   x0 = base, x1 = e -> x0 = base^e (wraps, e >= 0)
;   math_gcd   x0 = a, x1 = b    -> x0 = gcd(a, b)
;   math_sqrt  x0 = n            -> x0 = floor(sqrt(n)), n >= 0
; =========================================================================

rite math_abs:
    cmp x0, #0
    b.ge keep_sign
    neg x0, x0
keep_sign:
    ret

rite math_min:
    cmp x0, x1
    b.le keep_a
    mov x0, x1
keep_a:
    ret

rite math_max:
    cmp x0, x1
    b.ge keep_b
    mov x0, x1
keep_b:
    ret

rite math_pow:
    mov x2, #1
pow_loop:
    cmp x1, #0
    b.eq pow_out
    mul x2, x2, x0
    sub x1, x1, #1
    b pow_loop
pow_out:
    mov x0, x2
    ret

rite math_gcd:
gcd_loop:
    cmp x1, #0
    b.eq gcd_out
    mod x2, x0, x1
    mov x0, x1
    mov x1, x2
    b gcd_loop
gcd_out:
    ret

; Newton's method on the unsigned magnitude: repeat x = (x + n/x) / 2
; while the sequence still falls; the landing point is floor(sqrt(n)).
rite math_sqrt:
    cmp x0, #0
    b.ne sqrt_nz
    ret                          ; sqrt(0) = 0
sqrt_nz:
    mov x1, x0                   ; first guess: n itself
sqrt_loop:
    div x3, x0, x1               ; n / guess
    cmp x3, x1
    b.ge sqrt_done               ; converged: guess <= n/guess
    add x3, x3, x1
    lsr x3, x3, #1
    mov x1, x3
    b sqrt_loop
sqrt_done:
    mov x0, x1
    ret
