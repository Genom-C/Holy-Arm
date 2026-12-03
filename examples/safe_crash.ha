; ---------------------------------------------------------------
; safe_crash.ha -- even a crash is civilized here.
; This program computes an offset that runs off the end of its
; key at RUN-TIME.  Compare with C, where this silently corrupts
; unrelated memory: Holy Arm blocks the store, rolls the rite
; back, and reports the exact instruction.
;
;   $ ha run examples/safe_crash.ha
;   HA-F3001 [runtime fault]: out-of-bounds access blocked
;      --> line 25, col 5
;   ...
;   rollback: rites [main] were atomically undone -- no partial state survived
; ---------------------------------------------------------------
; NOTE: intentionally faults at run-time (dynamic offset the static
; Witness cannot bound).  This file demonstrates the second,
; independent safety layer inside the HA-VM.

.64

rite main:
    alloc x0, #16, rw
    mov   x1, #1
    str   x1, [x0, #0]     ; this store lands safely
    mov   x2, #64          ; a "bad" offset only known at run-time
    str   x1, [x0, x2]     ; BLOCKED: byte 64..71 of a 16-byte key
    emit.s "never printed\n"
    free  x0
    halt
