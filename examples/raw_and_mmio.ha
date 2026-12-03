; ---------------------------------------------------------------
; raw_and_mmio.ha -- the guard is OFF: registers are addresses,
; devices are real addresses.  Works identically in `ha run`
; (raw engine) and `ha run --no-guard`.
;
;   $ ha run examples/raw_and_mmio.ha
; ---------------------------------------------------------------

.raw
.64
.const UART,   #0x20000000
.const TIMER,  #0x20000004
.const HALT,   #0x2000000c

rite main:
    alloc x0, #32            ; plain bump address, no key
    mov   x1, #4242
    str   x1, [x0]           ; bare RAM store
    ldr   x2, [x0]
    emit  x2, dec            ; 4242

    mov   x3, #UART
    mov   x4, #'!'
    ioout [x3], x4           ; device write

    mov   x3, #TIMER
    ioin  x5, [x3]           ; steps executed so far (deterministic)
    emit  x5, dec

    mov   x3, #HALT
    mov   x4, #0
    ioout [x3], x4           ; device halt, exit code 0
