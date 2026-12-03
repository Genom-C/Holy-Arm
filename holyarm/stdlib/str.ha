; =========================================================================
; str.ha -- the Holy Arm standard library: NUL-terminated byte strings.
;
; A "string" is any key whose bytes end with 0x00.  Reading past a
; string's NUL is safe as long as the key is large enough; reading past
; the KEY is a rollback fault, so strings must be NUL-terminated inside
; their bounds.
;
;   str_len   x0 = key            -> x0 = key, x1 = length
;   str_eq    x0 = a, x1 = b      -> x0/x1 = keys kept, x3 = 1 | 0
;   emit_str  x0 = key            -> prints the string
;   str_chr   x0 = key, x1 = char -> x0 = key, x1 = index or #-1
;   itoa      x0 = buf (rw), x1 = value
;                                 -> x0 = buf, x1 = length
;             (buf must hold >= 22 bytes; digits fill from the back)
;   atoi      x0 = key            -> x0 = key, x1 = value (optional '-')
;
; RESULT CONVENTION: keys stay in their argument slots; integer results
; land in the first argument slot that is not a key.
; =========================================================================

rite str_len:
    mov x1, #0
len_loop:
    ldrb x2, [x0, x1]
    cbz x2, len_out
    add x1, x1, #1
    b len_loop
len_out:
    ret                          ; x1 already holds the length

rite str_eq:
    mov x2, #0
seq_loop:
    ldrb x3, [x0, x2]
    ldrb x4, [x1, x2]
    cmp x3, x4
    b.ne seq_diff
    cbz x3, seq_same
    add x2, x2, #1
    b seq_loop
seq_same:
    mov x3, #1
    ret
seq_diff:
    mov x3, #0
    ret

rite emit_str:
    mov x1, #0
ems_loop:
    ldrb x2, [x0, x1]
    cbz x2, ems_out
    emit x2, char
    add x1, x1, #1
    b ems_loop
ems_out:
    ret

rite str_chr:
    mov x2, #0
chr_loop:
    ldrb x3, [x0, x2]
    cbz x3, chr_miss
    cmp x3, x1
    b.eq chr_hit
    add x2, x2, #1
    b chr_loop
chr_hit:
    mov x1, x2
    ret
chr_miss:
    mov x1, #-1
    ret

; itoa -- decimal conversion, digits produced from the back of the
; buffer then shifted to the front.  The NUL sentinel is planted at
; index 20 first so the shift always terminates inside the buffer.
rite itoa:
    cmp x1, #0
    b.ge itoa_prep
    mov x5, #1                   ; negative flag
    neg x1, x1
    b itoa_fill
itoa_prep:
    mov x5, #0
itoa_fill:
    mov x3, #20
    mov x6, #0
    strb x6, [x0, x3]            ; sentinel
itoa_digits:
    mod x6, x1, #10
    add x6, x6, #'0'
    sub x3, x3, #1
    strb x6, [x0, x3]
    div x1, x1, #10
    cbnz x1, itoa_digits
    cmp x5, #0
    b.eq itoa_shift
    sub x3, x3, #1
    mov x6, #'-'
    strb x6, [x0, x3]
itoa_shift:
    mov x7, #0                   ; destination index
itoa_copy:
    ldrb x8, [x0, x3]
    strb x8, [x0, x7]
    cbz x8, itoa_fin             ; the sentinel traveled too
    add x3, x3, #1
    add x7, x7, #1
    b itoa_copy
itoa_fin:
    mov x1, x7                   ; length in x1, buffer returns in slot x0
    ret

rite atoi:
    mov x1, #0                   ; accumulator
    mov x2, #0                   ; index
    ldrb x4, [x0, x2]
    cmp x4, #'-'
    b.ne atoi_pos
    mov x3, #1                   ; negative flag
    add x2, x2, #1
    b atoi_dig
atoi_pos:
    mov x3, #0
atoi_dig:
    ldrb x4, [x0, x2]
    cbz x4, atoi_fin
    cmp x4, #'0'
    b.lo atoi_fin
    cmp x4, #'9'
    b.hi atoi_fin
    sub x4, x4, #'0'
    mul x1, x1, #10
    add x1, x1, x4
    add x2, x2, #1
    b atoi_dig
atoi_fin:
    cmp x3, #0
    b.ne atoi_neg_out
    ret                          ; x1 already holds the value
atoi_neg_out:
    neg x1, x1
    ret
