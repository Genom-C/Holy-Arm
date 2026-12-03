; ---------------------------------------------------------------
; panic_button.ha -- PANIC: the crash that cannot leak.
;
; A panic rolls back the ENTIRE call chain atomically -- registers,
; keys, relics, heap pages -- and prints the message through the
; black box.  Nothing needs freeing first: rollback IS the cleanup.
;
;   $ ha run examples/panic_button.ha
;   HA-F3015 [runtime fault]: panic
;   the ritual failed -- nothing survives
;   rollback: rites [main, doomed] were atomically undone -- no partial state survived
;   black box (last instructions before the crash)
;     ...
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #16, rw
    mov  x1, #111
    str  x1, [x0]          ; this write is about to be erased
    bl   doomed

rite doomed:
    mov  x4, #222
    str  x4, [x0]          ; so is this one
    panic "the ritual failed -- nothing survives"
