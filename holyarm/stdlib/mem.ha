; =========================================================================
; mem.ha -- the Holy Arm standard library: block operations on keys.
;
; These rites TAKE keys as arguments (argument slots x0-x3).  The key
; travels in its slot and is handed back the same way -- the linear
; chain of ownership is never broken:
;
;   mem_set   x0 = key (rw), x1 = byte, x2 = count -> fill
;   mem_zero  x0 = key (rw), x1 = count            -> fill with zeros
;   mem_copy  x0 = dst (rw), x1 = src, x2 = count  -> byte-wise copy
;   mem_eq    x0 = a, x1 = b, x2 = count           -> x3 = 1 | 0
;
; RESULT CONVENTION: keys stay in their argument slots; an integer
; result is returned in the first argument slot that is not a key
; (x1, or x3 when both x0 and x1 carry keys).
;
; All counts are unsigned; an access outside a key's bounds is a
; rollback fault, so every count here must fit inside BOTH keys.
; =========================================================================

rite mem_set:
    mov x3, #0
set_loop:
    cmp x3, x2
    b.hs set_out
    strb x1, [x0, x3]
    add x3, x3, #1
    b set_loop
set_out:
    ret

rite mem_zero:
    mov x2, x1                   ; count
    mov x1, #0                   ; fill byte
    bl mem_set
    ret                          ; the key rides home in slot x0

rite mem_copy:
    mov x3, #0
copy_loop:
    cmp x3, x2
    b.hs copy_out
    ldrb x4, [x1, x3]
    strb x4, [x0, x3]
    add x3, x3, #1
    b copy_loop
copy_out:
    ret

rite mem_eq:
    mov x3, #0
eq_loop:
    cmp x3, x2
    b.hs eq_same
    ldrb x4, [x0, x3]
    ldrb x5, [x1, x3]
    cmp x4, x5
    b.ne eq_diff
    add x3, x3, #1
    b eq_loop
eq_same:
    mov x3, #1
    ret
eq_diff:
    mov x3, #0
    ret
