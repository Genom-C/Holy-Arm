; ---------------------------------------------------------------
; fib.ha -- rite calls, argument keys and the return convention.
; fib(10) = 55
;
;   $ ha run examples/fib.ha
;   55
; ---------------------------------------------------------------

.64

rite main:
    alloc x0, #16, rw      ; x0: result slot owned by this rite
    mov   x1, #10          ; n
    bl    fib              ; fill(16) = fib(10)
    ldr   x2, [x0]         ; read the result through our key
    emit  x2, dec
    free  x0               ; the key dies exactly once
    halt

; fib: expects a 16-byte key in x0 and n in x1.
; Writes fib(n) into [x0]; the key returns in its slot (x0).
rite fib:
    mov   x5, #0           ; a = 0
    mov   x6, #1           ; b = 1
    mov   x7, #0           ; i = 0
loop:
    cmp   x7, x1
    b.ge done
    mov   x8, x5
    add   x5, x5, x6       ; a, b = b, a+b
    mov   x6, x8
    add   x7, x7, #1
    b     loop
done:
    str   x5, [x0]         ; store fib(n) through the borrowed key
    ret                    ; the key in x0 returns to the caller
