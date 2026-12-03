; ---------------------------------------------------------------
; atomic_rites.ha -- the transactional machine.
; `revert` undoes EVERYTHING a rite did: its stores vanish from
; memory as if it never ran.  This is all-or-nothing assembly.
;
;   $ ha run examples/atomic_rites.ha
;   111      <- the write made by `ghost` is gone; 111 survived
;   reverted 1 rite call(s)
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #16, rw
    mov   x1, #111
    str   x1, [x0]         ; main writes 111
    bl    ghost            ; ghost writes 77 ... then regrets it
    ldr   x2, [x0]         ; memory still says 111 -- proof of rollback
    emit  x2, dec
    free  x0
    halt

rite ghost:
    mov   x4, #77
    str   x4, [x0]         ; 77 overwrites 111 (transiently!)
    revert                 ; ...undo everything this rite did
