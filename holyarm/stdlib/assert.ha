; =========================================================================
; assert.ha -- the Holy Arm standard library: checked expectations.
;
; These rites turn a broken assumption into a PANIC -- a clean crash
; that rolls back the entire call chain atomically.  Nothing needs
; freeing first: rollback IS the cleanup, so asserts are leak-proof by
; construction.
;
;   assert_eq    x0 = a, x1 = b  -> panics unless a == b
;   assert_ne    x0 = a, x1 = b  -> panics unless a != b
;   assert_zero  x0 = v          -> panics unless v == 0
;   assert_true  x0 = v          -> panics unless v != 0
; =========================================================================

rite assert_eq:
    cmp x0, x1
    b.eq asr_eq_ok
    panic "assert_eq failed: the two values differ"
asr_eq_ok:
    ret

rite assert_ne:
    cmp x0, x1
    b.ne asr_ne_ok
    panic "assert_ne failed: the two values are equal"
asr_ne_ok:
    ret

rite assert_zero:
    cbz x0, asr_z_ok
    panic "assert_zero failed: the value is not zero"
asr_z_ok:
    ret

rite assert_true:
    cbnz x0, asr_t_ok
    panic "assert_true failed: the value is zero"
asr_t_ok:
    ret
