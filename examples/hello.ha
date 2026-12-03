; ---------------------------------------------------------------
; hello.ha -- the classic first words, in blessed assembly.
;
;   $ ha run examples/hello.ha
;   Holy Arm, armored in safety.
;   halted: exit=0 steps=9 rites committed=1 reverted=0
; ---------------------------------------------------------------

.64

rite main:
    emit.s "Holy Arm, armored in safety.\n"
    mov  x1, #'A'          ; char literals are immediates
    emit x1, char
    emit.s "\n"
    mov  x0, #0            ; exit code (syscalls clobber x0 on hardware)
    halt
