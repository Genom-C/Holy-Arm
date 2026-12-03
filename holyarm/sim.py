"""Holy Arm subset simulators (v0.3 "Solo").

`ha elfrun` loads a Holy Arm-built ELF executable (A64 or A32) and
executes it on a subset CPU model -- enough to run everything the
native backend emits, on ANY host. This is how the zero-dependency
native builds are tested end-to-end without real ARM hardware:

    HA source -> text -> machine code -> ELF -> this simulator

Syscalls are limited to the embedded runtime's needs: read/write/exit.
"""

from __future__ import annotations

import struct

PAGE = 0x1000


class SimFault(Exception):
    pass


class Memory:
    """Two flat regions: RX image and RW image."""

    def __init__(self):
        self.regions = []            # (start, bytearray, writable)

    def add(self, start, data, writable):
        self.regions.append((start, bytearray(data), writable))

    def _find(self, addr):
        for start, buf, w in self.regions:
            if start <= addr < start + len(buf):
                return start, buf, w
        raise SimFault("segfault at 0x%x" % addr)

    def read(self, addr, n):
        start, buf, _ = self._find(addr)
        off = addr - start
        return bytes(buf[off:off + n])

    def write(self, addr, data):
        start, buf, w = self._find(addr)
        if not w:
            raise SimFault("write to read-only memory at 0x%x" % addr)
        off = addr - start
        buf[off:off + len(data)] = data


# ---------------------------------------------------------------------------
# A64 subset CPU
# ---------------------------------------------------------------------------

A64_COND = ["eq", "ne", "cs", "cc", "mi", "pl", "vs", "vc", "hi", "ls",
            "ge", "lt", "gt", "le", "al", "nv"]


def _sign(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def _flags_add(a, b, carry_in=0, bits=64):
    mask = (1 << bits) - 1
    ua, ub = a & mask, b & mask
    r = ua + ub + carry_in
    return r & mask, (r >> bits) & 1


class CPU64:
    """Executes the A64 instruction subset produced by the backend."""

    def __init__(self, elf, stdin_bytes=b"", max_steps=50_000_000):
        self.max_steps = max_steps
        self.stdin = stdin_bytes
        self.stdin_pos = 0
        self.out = bytearray()
        self.exit_code = None
        self.steps = 0
        self._load(elf)

    def _load(self, elf):
        assert elf[:4] == b"\x7fELF" and elf[4] == 2
        entry = struct.unpack_from("<Q", elf, 24)[0]
        phoff, phentsize, phnum = struct.unpack_from("<Q", elf, 32)[0], \
            struct.unpack_from("<H", elf, 54)[0], struct.unpack_from("<H", elf, 56)[0]
        self.mem = Memory()
        self.pc = entry
        for i in range(phnum):
            off = phoff + i * phentsize
            p_type, flags, p_off, p_vaddr, p_paddr, p_filesz, p_memsz, _a = \
                struct.unpack_from("<IIQQQQQQ", elf, off)
            if p_type != 1:
                continue
            self.mem.add(p_vaddr, elf[p_off:p_off + p_filesz], bool(flags & 2))
            if p_memsz > p_filesz:
                tail = bytearray(p_memsz - p_filesz)
                self.mem.add(p_vaddr + p_filesz, bytes(tail), True)
        self.stack_base = 0x7FF00000
        self.mem.add(self.stack_base, b"\x00" * (1 << 20), True)
        self.r = [0] * 32
        self.sp = self.stack_base + (1 << 20)
        self.nzcv = 0

    # register helpers: index 31 = sp for address math, xzr elsewhere
    def rget(self, i, sp_ok=False):
        if i == 31:
            return self.sp if sp_ok else 0
        return self.r[i]

    def rset(self, i, v, sp_ok=False):
        if i == 31:
            if sp_ok:
                self.sp = v
            return
        self.r[i] = v & ((1 << 64) - 1)

    def _setflags_sub(self, a, b):
        mask = (1 << 64) - 1
        r = (a - b) & mask
        z = 1 if r == 0 else 0
        n = (r >> 63) & 1
        c = 1 if a >= b else 0                       # unsigned no-borrow
        v = 1 if _sign(a, 64) - _sign(b, 64) != _sign(r, 64) else 0
        self.nzcv = z | n << 1 | v << 2 | c << 3
        return r

    def cond_holds(self, cond):
        z = self.nzcv & 1
        n = (self.nzcv >> 1) & 1
        c = (self.nzcv >> 3) & 1
        v = (self.nzcv >> 2) & 1
        return {
            0: z, 1: not z, 2: c, 3: not c, 4: n, 5: not n,
            6: v, 7: not v, 8: c and not z, 9: (not c) or z,
            10: n == v, 11: n != v, 12: (not z) and (n == v),
            13: z or (n != v), 14: True, 15: True,
        }[cond]

    def syscall(self):
        nr = self.r[8]
        if nr == 93:                                  # exit
            self.exit_code = self.r[0] & 0xFF
            return
        if nr == 64:                                  # write(fd, buf, len)
            data = self.mem.read(self.r[1], self.r[2])
            self.out += data
            self.r[0] = len(data)
            return
        if nr == 63:                                  # read(fd, buf, len)
            n = min(self.r[2], len(self.stdin) - self.stdin_pos)
            if n > 0:
                self.mem.write(self.r[1], self.stdin[self.stdin_pos:
                                                     self.stdin_pos + n])
                self.stdin_pos += n
            self.r[0] = n
            return
        raise SimFault("unsupported syscall %d" % nr)

    def run(self):
        mem = self.mem
        while self.exit_code is None:
            self.steps += 1
            if self.steps > self.max_steps:
                raise SimFault("step budget exceeded")
            w = struct.unpack("<I", mem.read(self.pc, 4))[0]
            self.pc += 4
            self._exec(w)

    def _exec(self, w):
        r, mem = self.r, self.mem

        if w == 0xD65F03C0:                            # ret
            self.pc = self.r[30]
            return
        if w == 0xD503201F:                            # nop
            return
        if (w >> 25) & 0x7F == 0x6D:                   # br / blr / ret
            rn = (w >> 5) & 31
            opc = (w >> 21) & 3
            if opc == 0:
                self.pc = self.rget(rn)
            elif opc == 1:
                self.r[30] = self.pc
                self.pc = self.rget(rn)
            return

        # ---------- move wide (movz/movn/movk) --------------------------
        # sf | opc(2) | 100101 | hw(2) | imm16 | Rd
        if (w >> 23) & 0x1FF in (0b100100101, 0b110100101, 0b111100101):
            opc = (w >> 29) & 3
            hw = (w >> 21) & 3
            imm16 = (w >> 5) & 0xFFFF
            rd = w & 31
            v = imm16 << (hw * 16)
            if opc == 2:
                self.rset(rd, v)
            elif opc == 3:
                mask = 0xFFFF << (hw * 16)
                self.rset(rd, (r[rd] & ~mask) | v)
            else:
                self.rset(rd, ~v)
            return

        # ---------- adrp --------------------------------------------------
        # sf | 1 | immlo(2) | 10000 | immhi(19) | Rd
        if (w >> 24) & 0x1F == 0b10000 and (w >> 31) & 1:
            immlo = (w >> 29) & 3
            immhi = (w >> 5) & 0x7FFFF
            imm = immhi << 2 | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            rd = w & 31
            self.rset(rd, ((self.pc - 4) & ~0xFFF) + (imm << 12))
            return

        # ---------- add/sub immediate --------------------------------------
        # sf | op | S | 100010 | sh | imm12 | Rn | Rd
        if (w >> 23) & 0x3F == 0b100010:
            op = (w >> 30) & 1
            S = (w >> 29) & 1
            imm12 = (w >> 10) & 0xFFF
            rn = (w >> 5) & 31
            rd = w & 31
            a = self.rget(rn, sp_ok=True)
            if op:
                res = (a - imm12) & ((1 << 64) - 1)
                if S:
                    self._setflags_sub(a, imm12)
            else:
                res = (a + imm12) & ((1 << 64) - 1)
            self.rset(rd, res, sp_ok=True)
            return

        # ---------- compare immediate (SUBS/ADDS with Rd=xzr) --------------
        if (w >> 23) & 0x3F == 0b110010:
            op = (w >> 30) & 1
            imm12 = (w >> 10) & 0xFFF
            rn = (w >> 5) & 31
            a = self.rget(rn)
            if op:
                self._setflags_sub(a, imm12)
            else:
                self.nzcv = 0
            return

        # ---------- logical shifted register -------------------------------
        # sf | opc(2) | 01010 | shift(2) | N | Rm | imm6 | Rn | Rd
        if (w >> 24) & 0x1F == 0b01010:
            opc = (w >> 29) & 3
            N = (w >> 21) & 1
            rm = (w >> 16) & 31
            rn = (w >> 5) & 31
            rd = w & 31
            a = self.rget(rn)
            b = self.rget(rm)
            b2 = ~b & ((1 << 64) - 1) if N else b
            if opc == 0:
                res = a & b2
            elif opc == 1:
                res = a | b2
            else:
                res = a ^ b2
            self.rset(rd, res)
            return

        # ---------- add/sub shifted register (incl. cmp reg, neg) ----------
        # sf | op | S | 01011 | shift(2) | 0 | Rm | imm6 | Rn | Rd
        if (w >> 24) & 0xFF == 0b01011000 + 0x80 and False:
            pass
        if (w >> 24) & 0x1F == 0b01011:
            op = (w >> 30) & 1
            S = (w >> 29) & 1
            rm = (w >> 16) & 31
            rn = (w >> 5) & 31
            rd = w & 31
            a = self.rget(rn, sp_ok=True)
            b = self.rget(rm)
            if op:
                res = self._setflags_sub(a, b) if S else \
                    (a - b) & ((1 << 64) - 1)
            else:
                res = (a + b) & ((1 << 64) - 1)
            self.rset(rd, res, sp_ok=True)
            return

        # ---------- variable shifts (lslv/lsrv/asrv) ------------------------
        # sf | 00 | 0110101 | Rm | 001000 | opc(2) | Rn | Rd
        if (w >> 21) & 0x7FF == 0x4D4:
            opc = (w >> 10) & 3
            rm = (w >> 16) & 31
            rn = (w >> 5) & 31
            rd = w & 31
            x = self.rget(rn)
            sh = self.rget(rm) & 63
            if opc == 0:
                res = x << sh
            elif opc == 1:
                res = x >> sh
            else:
                res = _sign(x, 64) >> sh
            self.rset(rd, res)
            return

        # ---------- divide / multiply family --------------------------------
        if (w >> 21) & 0x7FF in (0x4D6, 0x4D8, 0x4D9, 0x4E8):
            kind = (w >> 21) & 0x7FF
            rm = (w >> 16) & 31
            rn = (w >> 5) & 31
            rd = w & 31
            a, b = self.rget(rn), self.rget(rm)
            if kind == 0x4D6:                     # udiv / sdiv
                if (w >> 10) & 1:                 # sdiv
                    sa, sb = _sign(a, 64), _sign(b, 64)
                    if sb == 0:
                        self.rset(rd, 0)
                    else:
                        q = abs(sa) // abs(sb)
                        if (sa < 0) != (sb < 0):
                            q = -q
                        self.rset(rd, q)
                else:                             # udiv
                    self.rset(rd, a // b if b else 0)
                return
            if kind == 0x4E8:                     # umulh
                self.rset(rd, (a * b) >> 64)
                return
            ra = (w >> 15) & 31
            if kind == 0x4D8:                     # madd / mul (Ra=xzr)
                self.rset(rd, a * b + self.rget(ra))
            else:                                 # msub (0x4D9)
                self.rset(rd, self.rget(ra) - a * b)
            return

        # ---------- moves between registers (orr alias) ----------------------
        if (w >> 23) & 0x3F == 0b010101:
            return                                 # handled above

        # ---------- stp / ldp ------------------------------------------------
        # opc(2) | 101 | V | 0 | opc2? -- use: (w>>25)&0x7F patterns
        opc = (w >> 30) & 3
        if (w >> 25) & 0x7F in (0x52, 0x53, 0x56, 0x57) or \
                (w & 0x7FC00000) == 0x29000000 or \
                (w & 0x7FC00000) == 0x29400000:
            L = (w >> 22) & 1
            imm7 = (w >> 15) & 0x7F
            if imm7 & 0x40:
                imm7 -= 128
            rt = w & 31
            rn = (w >> 5) & 31
            rt2 = (w >> 10) & 31
            scale = 8 if opc in (2, 3) else 4
            base = self.rget(rn, sp_ok=True)
            P = (w >> 23) & 1
            U = (w >> 24) & 1
            off = imm7 * scale
            addr = base + off if U else base - off
            if not L:
                mem.write(addr, struct.pack("<QQ", self.rget(rt),
                                            self.rget(rt2)))
            else:
                lo, hi = struct.unpack("<QQ", mem.read(addr, 16))
                self.rset(rt, lo)
                self.rset(rt2, hi)
            if not P:                              # writeback
                if U and (w >> 23) & 1 == 0:       # post-index: wb base only
                    self.rset(rn, base, sp_ok=True)
                else:                              # pre-index: wb addr
                    self.rset(rn, addr, sp_ok=True)
            return

        # ---------- memory single (imm unsigned / unscaled / reg / pre/post)
        top9 = (w >> 23) & 0x1FF
        if (w >> 24) & 0x3F in (0x38, 0x39, 0x3C, 0x3D) or \
                (w >> 24) & 0x3F in (0x38,) or \
                top9 in (0b111110000, 0b111110001, 0b111110010, \
                         0b111110011, 0b111110100, 0b111110101, \
                         0b111110110, 0b111110111):
            self._mem_op(w)
            return
        # catch the common sizes directly (str/ldr/ldrb/strb all forms)
        size = (w >> 30) & 3
        if size in (0, 2, 3) and ((w >> 25) & 0x1F == 0x1E):
            self._mem_op(w)
            return

        # ---------- b / bl -----------------------------------------------------
        if (w >> 26) in (0x05, 0x25):
            off = w & 0x3FFFFFF
            if off & (1 << 25):
                off -= 1 << 26
            if (w >> 31) & 1:
                self.r[30] = self.pc
            self.pc = (self.pc - 4) + off * 4
            return

        # ---------- b.cond ------------------------------------------------------
        if (w >> 24) & 0xFF == 0x54:
            off = (w >> 5) & 0x7FFFF
            if off & (1 << 18):
                off -= 1 << 19
            if self.cond_holds(w & 0xF):
                self.pc = (self.pc - 4) + off * 4
            return

        # ---------- cbz / cbnz ---------------------------------------------------
        if (w >> 25) & 0x7F in (0x5A, 0x5B):
            off = (w >> 5) & 0x7FFFF
            if off & (1 << 18):
                off -= 1 << 19
            rt = w & 31
            if (self.rget(rt) == 0) != bool((w >> 24) & 1):
                self.pc = (self.pc - 4) + off * 4
            return

        if (w >> 21) & 0x7FF == 0x6A0:                 # svc
            self.syscall()
            return
        raise SimFault("unhandled A64 word 0x%08x at 0x%x" % (w, self.pc - 4))

    def _mem_op(self, w):
        mem = self.mem
        size = (w >> 30) & 3
        opc = (w >> 22) & 3
        rt = w & 31
        rn = (w >> 5) & 31
        nbytes = 1 if size == 0 else (4 if size == 1 else 8)
        mask = (1 << (nbytes * 8)) - 1

        grp = (w >> 27) & 7          # bits 29-27
        sub = (w >> 24) & 7          # bits 26-24

        if grp == 0b111 and sub == 0b001:
            # unsigned immediate, scaled by size
            imm12 = (w >> 10) & 0xFFF
            addr = self.rget(rn, sp_ok=True) + imm12 * nbytes
            self._mem_access(opc, rt, addr, nbytes)
            return

        if grp == 0b111 and sub == 0b000:
            if (w >> 21) & 1:
                # register offset: opc 1 Rm option S 10 Rn Rt
                rm = (w >> 16) & 31
                addr = self.rget(rn, sp_ok=True) + self.rget(rm)
                self._mem_access(opc, rt, addr, nbytes)
                return
            mode = (w >> 10) & 3
            imm9 = (w >> 12) & 0x1FF
            if imm9 & 0x100:
                imm9 -= 512
            base = self.rget(rn, sp_ok=True)
            if mode == 0:            # ldur / stur
                self._mem_access(opc, rt, base + imm9, nbytes)
                return
            if mode == 1:            # post-index: access at base, wb base+imm9
                self._mem_access(opc, rt, base, nbytes)
                self.rset(rn, base + imm9, sp_ok=True)
                return
            if mode == 3:            # pre-index: access at base+imm9, wb it
                self._mem_access(opc, rt, base + imm9, nbytes)
                self.rset(rn, base + imm9, sp_ok=True)
                return
            raise SimFault("unhandled mem mode %d (0x%08x)" % (mode, w))

        if grp == 0b101 and sub in (0b010, 0b011, 0b110, 0b111):
            # stp / ldp (signed offset, pre/post forms)
            L = (w >> 22) & 1
            imm7 = (w >> 15) & 0x7F
            if imm7 & 0x40:
                imm7 -= 128
            rt2 = (w >> 10) & 31
            scale = 8 if size in (2, 3) else 4
            base = self.rget(rn, sp_ok=True)
            P = (w >> 23) & 1
            U = (w >> 23) & 2
            V = (w >> 26) & 1
            if V:
                raise SimFault("SIMD stp/ldp unsupported")
            off = imm7 * scale
            if L:
                lo, hi = struct.unpack("<QQ", mem.read(base + off, 16))
                self.rset(rt, lo)
                self.rset(rt2, hi)
            else:
                mem.write(base + off, struct.pack("<QQ", self.rget(rt),
                                                  self.rget(rt2)))
            if not P:                # post-index: writeback = base
                self.rset(rn, base, sp_ok=True)
            elif True:               # pre-index: writeback = base+off
                self.rset(rn, base + off, sp_ok=True)
            return

        raise SimFault("unhandled memory word 0x%08x" % w)

    def _mem_access(self, opc, rt, addr, nbytes):
        if opc == 1:
            self.rset(rt, int.from_bytes(self.mem.read(addr, nbytes), "little"))
        elif opc == 0:
            val = self.rget(rt) & ((1 << (nbytes * 8)) - 1)
            self.mem.write(addr, val.to_bytes(nbytes, "little"))
        else:
            raise SimFault("mem opc %d" % opc)


# ---------------------------------------------------------------------------
# A32 subset CPU
# ---------------------------------------------------------------------------

A32_DP = {0: "and", 1: "eor", 2: "sub", 3: "rsb", 4: "add", 5: "adc",
          6: "sbc", 7: "rsc", 8: "tst", 9: "teq", 10: "cmp", 11: "cmn",
          12: "orr", 13: "mov", 14: "bic", 15: "mvn"}


class CPU32:
    """Executes the ARMv7-A instruction subset produced by the backend."""

    def __init__(self, elf, stdin_bytes=b"", max_steps=50_000_000):
        self.max_steps = max_steps
        self.stdin = stdin_bytes
        self.stdin_pos = 0
        self.out = bytearray()
        self.exit_code = None
        self.steps = 0
        self._load(elf)

    def _load(self, elf):
        assert elf[:4] == b"\x7fELF" and elf[4] == 1
        entry = struct.unpack_from("<I", elf, 24)[0]
        phoff, phentsize, phnum = struct.unpack_from("<I", elf, 28)[0], \
            struct.unpack_from("<H", elf, 42)[0], struct.unpack_from("<H", elf, 44)[0]
        self.mem = Memory()
        self.pc = entry
        for i in range(phnum):
            off = phoff + i * phentsize
            p_type, p_off, p_vaddr, p_paddr, p_filesz, p_memsz, flags, _a = \
                struct.unpack_from("<IIIIIIII", elf, off)
            if p_type != 1:
                continue
            self.mem.add(p_vaddr, elf[p_off:p_off + p_filesz], bool(flags & 2))
            if p_memsz > p_filesz:
                self.mem.add(p_vaddr + p_filesz,
                             bytes(p_memsz - p_filesz), True)
        self.stack_base = 0x7FF00000
        self.mem.add(self.stack_base, b"\x00" * (1 << 20), True)
        self.r = [0] * 16
        self.r[13] = self.stack_base + (1 << 20)
        self.flags = 0                      # z n c v packed

    def _setflags(self, res, a=None, b=None, sub=False):
        z = 1 if (res & 0xFFFFFFFF) == 0 else 0
        n = (res >> 31) & 1
        c = 0
        v = 0
        if sub and a is not None:
            c = 1 if (a & 0xFFFFFFFF) >= (b & 0xFFFFFFFF) else 0
            sv = _sign(a, 32) - _sign(b, 32)
            v = 1 if sv != _sign(res, 32) else 0
        self.flags = z | n << 1 | v << 2 | c << 3

    def cond_holds(self, cond):
        z = self.flags & 1
        n = (self.flags >> 1) & 1
        c = (self.flags >> 3) & 1
        v = (self.flags >> 2) & 1
        return {
            0: z, 1: not z, 2: c, 3: not c, 4: n, 5: not n,
            6: v, 7: not v, 8: c and not z, 9: (not c) or z,
            10: n == v, 11: n != v, 12: (not z) and (n == v),
            13: z or (n != v), 14: True, 15: True,
        }[cond]

    def syscall(self):
        nr = self.r[7]
        if nr == 1:
            self.exit_code = self.r[0] & 0xFF
            return
        if nr == 4:
            data = self.mem.read(self.r[1], self.r[2])
            self.out += data
            self.r[0] = len(data)
            return
        if nr == 3:
            n = min(self.r[2], len(self.stdin) - self.stdin_pos)
            if n > 0:
                self.mem.write(self.r[1], self.stdin[self.stdin_pos:
                                                     self.stdin_pos + n])
                self.stdin_pos += n
            self.r[0] = n
            return
        raise SimFault("unsupported a32 syscall %d" % nr)

    def run(self):
        mem = self.mem
        while self.exit_code is None:
            self.steps += 1
            if self.steps > self.max_steps:
                raise SimFault("step budget exceeded")
            w = struct.unpack("<I", mem.read(self.pc, 4))[0]
            self.pc += 4
            cond = (w >> 28) & 0xF
            if not self.cond_holds(cond):
                continue
            self._exec(w)

    def _operand2(self, w):
        I = (w >> 25) & 1
        if I:
            imm8 = w & 0xFF
            rot = ((w >> 8) & 0xF) * 2
            return ((imm8 >> rot) | (imm8 << (32 - rot))) & 0xFFFFFFFF \
                if rot else imm8
        rm = w & 0xF
        val = self.r[rm]
        sh = (w >> 5) & 3
        amt = (w >> 7) & 0x1F
        bit4 = (w >> 4) & 1
        if bit4:
            raise SimFault("register-specified shift unsupported")
        if sh == 0:
            return val
        if amt == 0:
            if sh == 1:
                return 0                       # lsr #32
            if sh == 2:
                return 0xFFFFFFFF if val >> 31 else 0   # asr #32
            return val
        if sh == 0:                            # lsl
            return (val << amt) & 0xFFFFFFFF
        if sh == 1:                            # lsr
            return (val & 0xFFFFFFFF) >> amt
        if sh == 2:                            # asr
            return (_sign(val, 32) >> amt) & 0xFFFFFFFF
        return ((val >> amt) | (val << (32 - amt))) & 0xFFFFFFFF  # ror

    def _exec(self, w):
        r = self.r
        # special DP-space forms first
        if w & 0x0FFFFFF0 == 0x012FFF10:               # bx rm
            self.pc = r[w & 0xF]
            return
        if w & 0x0FFFFFF0 == 0x012FFF30:               # blx rm
            r[14] = self.pc
            self.pc = r[w & 0xF]
            return
        if w & 0x0FE000F0 == 0x00000090:               # mul rd, rm, rs
            rd = (w >> 16) & 0xF
            r[rd] = (r[w & 0xF] * r[(w >> 8) & 0xF]) & 0xFFFFFFFF
            return
        if w & 0x0FE000F0 == 0x00800090:               # umull rdlo, rdhi
            prod = r[w & 0xF] * r[(w >> 8) & 0xF]
            r[(w >> 12) & 0xF] = prod & 0xFFFFFFFF
            r[(w >> 16) & 0xF] = (prod >> 32) & 0xFFFFFFFF
            return
        group = (w >> 26) & 3
        if group == 0:                                 # data processing
            op = (w >> 21) & 0xF
            S = (w >> 20) & 1
            rn = (w >> 16) & 0xF
            rd = (w >> 12) & 0xF
            op2 = self._operand2(w)
            a = r[rn] if rn != 15 else self.pc
            name = A32_DP[op]
            if name in ("mov", "mvn"):
                res = op2 if name == "mov" else ~op2 & 0xFFFFFFFF
                if S:
                    self._setflags(res)
                r[rd] = res & 0xFFFFFFFF
                return
            if name in ("cmp", "cmn", "tst", "teq"):
                b2 = op2 if name in ("cmp", "tst") else (-op2) & 0xFFFFFFFF
                res = (a - op2) & 0xFFFFFFFF if name == "cmp" else \
                    (a + op2) & 0xFFFFFFFF if name == "cmn" else \
                    (a & op2) if name == "tst" else (a ^ op2)
                self._setflags(res, a, op2, sub=name == "cmp")
                return
            b = op2
            if name == "add":
                res = (a + b) & 0xFFFFFFFF
                c = 1 if a + b > 0xFFFFFFFF else 0
            elif name == "adc":
                cflag = (self.flags >> 3) & 1
                res = (a + b + cflag) & 0xFFFFFFFF
                c = 1 if a + b + cflag > 0xFFFFFFFF else 0
            elif name == "sub":
                res = (a - b) & 0xFFFFFFFF
                c = 1 if a >= b else 0
            elif name == "rsb":
                res = (b - a) & 0xFFFFFFFF
                c = 1 if b >= a else 0
            elif name == "and":
                res = a & b
                c = 0
            elif name == "orr":
                res = a | b
                c = 0
            elif name == "eor":
                res = a ^ b
                c = 0
            elif name == "bic":
                res = a & (~b & 0xFFFFFFFF)
                c = 0
            else:
                raise SimFault("unhandled dp %s" % name)
            if S:
                z = 1 if res == 0 else 0
                n = (res >> 31) & 1
                v = 0
                self.flags = z | n << 1 | v << 2 | c << 3
            r[rd] = res
            return
        if group == 1:                                 # ldr/str/ldrb/strb
            I = (w >> 25) & 1
            P = (w >> 24) & 1
            U = (w >> 23) & 1
            B = (w >> 22) & 1
            W = (w >> 21) & 1
            L = (w >> 20) & 1
            rn = (w >> 16) & 0xF
            rd = (w >> 12) & 0xF
            if I:
                off = self._operand2(w)
            else:
                off = w & 0xFFF
            if rn == 15 and not I:
                # literal pool: base = current instruction + 8
                base = self.pc + 4
            else:
                base = r[rn]
            addr = base + off if U else base - off
            if not P:                                  # post-index
                addr = base
            nb = 1 if B else 4
            if L:
                val = int.from_bytes(self.mem.read(addr, nb), "little")
                if nb == 4 and addr % 4:
                    # rotate for unaligned word load (ARM7 style)
                    rot = (addr % 4) * 8
                    val = ((val >> rot) | (val << (32 - rot))) & 0xFFFFFFFF
                if rd == 15:
                    self.pc = val
                else:
                    r[rd] = val
            else:
                v = self.pc if rd == 15 else r[rd]
                self.mem.write(addr, (v & mask32(nb)).to_bytes(nb, "little"))
            if not P and W:                            # post-index writeback
                r[rn] = (base + off if U else base - off) & 0xFFFFFFFF
            elif P and W:                              # pre-index writeback
                r[rn] = addr & 0xFFFFFFFF
            return
        if group == 2:
            if (w >> 25) & 7 == 5:                     # b / bl
                off = w & 0xFFFFFF
                if off & (1 << 23):
                    off -= 1 << 24
                if (w >> 24) & 1:                      # bl
                    r[14] = self.pc
                self.pc = (self.pc - 4) + off * 4
                return
            if (w >> 25) & 7 == 4:                     # ldm/stm
                P = (w >> 24) & 1
                U = (w >> 23) & 1
                L = (w >> 20) & 1
                Wb = (w >> 21) & 1
                rn = (w >> 16) & 0xF
                lst = w & 0xFFFF
                base = r[rn]
                addr = base
                regs = [i for i in range(16) if lst & (1 << i)]
                if not U:
                    addr = base - 4 * len(regs)
                for i in regs:
                    if L:
                        d = self.mem.read(addr, 4)
                        val = int.from_bytes(d, "little")
                        if i == 15:
                            self.pc = val
                        else:
                            r[i] = val
                    else:
                        v = self.pc if i == 15 else r[i]
                        self.mem.write(addr, struct.pack("<I", v))
                    addr += 4
                if Wb:
                    r[rn] = (base - 4 * len(regs)) if not U \
                        else (base + 4 * len(regs))
                return
            raise SimFault("unhandled a32 group2 0x%08x" % w)
        if group == 3:                                 # svc
            if (w >> 24) & 0xF == 0xF:
                self.syscall()
                return
            raise SimFault("unhandled a32 group3 0x%08x" % w)
        raise SimFault("unhandled a32 word 0x%08x" % w)


def mask32(nb):
    return (1 << (nb * 8)) - 1
