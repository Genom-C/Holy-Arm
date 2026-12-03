; ---------------------------------------------------------------
; keys_buffer.ha -- the Holy Arm idea in one screen:
; memory exists only behind move-only keys, and the Witness
; proves every access before the program runs.
;
;   $ ha prove examples/keys_buffer.ha
;   key lifecycle
;     key#0   alloc 64B rw@8 -> write@13 -> read@15 -> freed@20
;   RESULT: PROVEN SAFE -- ...
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #64, rw      ; key#0: 64 bytes, read+write
    mov   x1, #0           ; i = 0
fill:
    mul   x2, x1, x1       ; x2 = i * i
    strb  x2, [x0, x1]     ; buf[i] = i*i       (byte store)
    add   x1, x1, #1
    cmp   x1, #10
    b.lt fill
    mov   x5, #0           ; total = 0
    mov   x1, #0
total:
    ldrb  x3, [x0, x1]     ; total += buf[i]    (byte load)
    add   x5, x5, x3
    add   x1, x1, #1
    cmp   x1, #10
    b.lt total
    emit  x5, dec          ; 0+1+4+...+81 = 285
    seal  x0, ro           ; forever read-only
    free  x0               ; key consumed -- linear, exactly once
    halt
