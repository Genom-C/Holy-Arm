/*
 * Holy Arm minimal runtime for emitted ARM assembly.
 *
 * The emitted .s files contain no syscalls; they call into this stub.
 * Build:  cc runtime/ha_rt.c out.s -o demo        (aarch64 or arm)
 */

#include <stdio.h>
#include <stdlib.h>

long ha_rt_alloc(long size) {
    void *p = malloc((size_t) size);
    if (p == NULL) {
        fputs("ha: out of memory\n", stderr);
        exit(1);
    }
    return (long) p;
}

void ha_rt_free(long p) {
    free((void *) p);
}

void ha_rt_emit_dec(long v) {
    printf("%ld\n", v);
}

void ha_rt_emit_hex(unsigned long v) {
    printf("0x%lx\n", v);
}

void ha_rt_emit_char(long v) {
    putchar((int) (v & 0xFF));
}

void ha_rt_print(const char *s) {
    fputs(s, stdout);
}

void ha_rt_halt(long code) {
    exit((int) (code & 0xFF));
}

void ha_main(void);

int main(void) {
    ha_main();
    return 0;
}
