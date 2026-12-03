; ---------------------------------------------------------------
; native_demo.ha -- build this into a standalone ARM64 executable
; with ZERO dependencies (no compiler, no libc):
;
;   $ ha build examples/native_demo.ha --elf -o demo
;   $ ha elfrun demo          # run it anywhere on the simulator
;   $ ./demo                  # or on real ARM64 silicon
; ---------------------------------------------------------------

.64
rite main:
    mov  x0, #1
    bl   tri
    emit x0, dec              ; 5050
    mov  x0, #0
    halt

; sum of 1..100
rite tri:
    mov  x1, #0
    mov  x2, #1
tri_loop:
    add  x1, x1, x2
    add  x2, x2, #1
    cmp  x2, #100
    b.le tri_loop
    mov  x0, x1
    ret
