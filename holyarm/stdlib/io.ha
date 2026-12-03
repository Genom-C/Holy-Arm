; =========================================================================
.use str                     ; io_print_i64 builds on str.itoa
; =========================================================================
; io.ha -- the Holy Arm standard library: console helpers.
;
;   io_print_i64  x0 = value  -> prints the signed decimal, no newline
;   io_eol                      -> prints "\n"
;   io_print_ln   x0 = value  -> prints the signed decimal + "\n"
; =========================================================================

rite io_print_i64:
    alloc x4, #32, rw            ; scratch buffer for itoa
    mov x5, x0                   ; save the value
    mov x0, x4                   ; buffer into the key slot
    mov x1, x5
    bl itoa                      ; x1 = length
    mov x6, x1
    mov x7, #0
pio_loop:
    cmp x7, x6
    b.hs pio_out
    ldrb x8, [x0, x7]
    emit x8, char
    add x7, x7, #1
    b pio_loop
pio_out:
    free x0
    ret

rite io_eol:
    emit.s "\n"
    ret

rite io_print_ln:
    bl io_print_i64
    bl io_eol
    ret
