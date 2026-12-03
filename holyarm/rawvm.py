"""Holy Arm FastVM -- the guard-free raw engine (v0.3 "Solo").

This engine implements the RAW machine: the same ISA, but with the
safety guard switched off.  It is what a `.raw` file (or `ha run
--no-guard`) executes, and it is the fastest way to run Holy Arm code
in the simulator:

  * registers are plain machine words -- a key is just an address,
    exactly like real ARM silicon (the Witness is not consulted),
  * no ownership states, no borrows, no transactional snapshots:
    rites are plain calls, memory writes hit RAM directly,
  * the calling convention (x0-x3 args, x4-x11 callee-saved) is still
    honoured so the standard library works unmodified,
  * the black box still records the tape of the last instructions,
  * `revert` cannot roll back (nothing was snapshotted): it stops the
    machine with exit code 1.  `panic` still reports through the
    black box.

Faults that even a bare machine cannot ignore are still raised:
out-of-RAM access, division by zero, stack over/underflow, step
budget, call depth, and device-window discipline for ioin/ioout.
"""

from __future__ import annotations

import sys
from collections import deque

from . import isa
from .errors import HolyError
from .parser import OP_CODES

PAGE = 4096
MAX_CALL_DEPTH = 200
DEFAULT_STEP_BUDGET = 10_000_000
STACK_TOP = (1 << 20)
STACK_BASE = STACK_TOP - isa.STACK_RESERVE
BLACKBOX_SIZE = 24

# operand encodings compiled for the hot loop
OP_IMM, OP_REG, OP_MEM, OP_FMT, OP_STR, OP_SPEC, OP_REL, OP_EMB = \
    range(8)

C = OP_CODES

# hot-loop integer opcodes (mirrors isa.OP_CODES; bound as locals in _loop)
_MOV = C["mov"]; _ADD = C["add"]; _SUB = C["sub"]; _MUL = C["mul"]
_DIV = C["div"]; _MOD = C["mod"]; _AND = C["and"]; _ORR = C["orr"]
_EOR = C["eor"]; _NOT = C["not"]; _NEG = C["neg"]; _LSL = C["lsl"]
_LSR = C["lsr"]; _ASR = C["asr"]; _CMP = C["cmp"]; _SDIV = C["sdiv"]
_SMOD = C["smod"]; _MULH = C["mulh"]; _B = C["b"]; _BEQ = C["b.eq"]
_BNE = C["b.ne"]; _BLT = C["b.lt"]; _BLE = C["b.le"]; _BGT = C["b.gt"]
_BGE = C["b.ge"]; _BHS = C["b.hs"]; _BLO = C["b.lo"]; _BHI = C["b.hi"]
_BLS = C["b.ls"]; _CBZ = C["cbz"]; _CBNZ = C["cbnz"]; _BR = C["br"]
_BLR = C["blr"]; _BL = C["bl"]; _TAIL = C["tail"]; _RET = C["ret"]
_PUSH = C["push"]; _POP = C["pop"]; _ALLOC = C["alloc"]; _CARVE = C["carve"]
_SEAL = C["seal"]; _LEND = C["lend"]; _TAKE = C["take"]; _FREE = C["free"]
_LDR = C["ldr"]; _LDRB = C["ldrb"]; _STR = C["str"]; _STRB = C["strb"]
_GET = C["get"]; _SET = C["set"]; _MRS = C["mrs"]; _MSR = C["msr"]
_IOIN = C["ioin"]; _IOOUT = C["ioout"]; _EMBED = C["embed"]
_EMIT = C["emit"]; _EMITS = C["emit.s"]; _HEAR = C["hear"]
_REVERT = C["revert"]; _PANIC = C["panic"]; _HALT = C["halt"]; _NOP = C["nop"]


class FastVM:
    """The raw (guard-free) machine."""

    def __init__(self, program, trace=False, step_budget=DEFAULT_STEP_BUDGET,
                 preembed=None):
        if program.main is None:
            raise HolyError(
                "HA-E0004", "no entry rite",
                "the program has no `rite main:` -- nothing to execute")
        self.prog = program
        self.mode = program.mode
        self.mask = isa.mask_for(program.mode)
        self.wbits = isa.width_bits(program.mode)
        self.sign_bit = 1 << (self.wbits - 1)
        self.wbytes = isa.width_bytes(program.mode)
        self.trace = trace
        self.step_budget = step_budget

        # ---- compiled form: per-rite flat tuples --------------------
        self.relic_names = program.relic_order
        self.relic_vals = [program.relics[n][1] & self.mask
                           for n in self.relic_names]
        self.relic_idx = {n: i for i, n in enumerate(self.relic_names)}
        self.rites = {}                     # name -> (code_ops, labels)
        self.rite_order_idx = {n: i for i, n in enumerate(program.order)}
        for rname in program.order:
            self.rites[rname] = self._compile(program.rites[rname])

        self.mem = bytearray(STACK_TOP)
        self.heap = 0x10000
        self.regs = [0] * 16
        self.z = self.n = self.c = False
        self.sp = STACK_TOP
        self.rng_state = 0x9E3779B97F4A7C15 & ((1 << 64) - 1)
        self.frames = []                    # (rname, ret_ip, saved x4-x11)
        self.cur = program.main.name        # current rite NAME (dict key)
        self.ip = 0
        self.blackbox = deque(maxlen=BLACKBOX_SIZE)

        self.steps = 0
        self.halted = False
        self.exit_code = 0
        self.fault = None
        self.rolled_back = []

        if preembed is not None:
            blob = bytes(preembed)
            addr = (self.heap + 15) & ~15
            if addr + len(blob) > STACK_BASE:
                raise HolyError("HA-F3007", "allocation failed",
                                "cannot pre-embed the payload (heap exhausted)",
                                fault=True)
            self.heap = addr + len(blob)
            self.mem[addr:addr + len(blob)] = blob
            self.regs[0] = addr

    # ------------------------------------------------------------------
    def _enc(self, arg):
        """Compile one parsed operand into a hot-loop tuple."""
        k, v = arg[0], arg[1]
        if k == "imm":
            return (OP_IMM, v)
        if k == "reg":
            return (OP_REG, v)
        if k == "mem":
            off = arg[2]
            okind = OP_IMM if off[0] == "imm" else OP_REG
            return (OP_MEM, v, okind, off[1])
        if k == "fmt":
            return (OP_FMT, ("dec", "hex", "char").index(v))
        if k == "str":
            return (OP_STR, v)
        if k == "spec":
            return (OP_SPEC, ("sp", "lr", "pc", "flags").index(v))
        if k == "name":
            return (OP_REL, self.relic_idx[v])
        if k == "embed":
            return (OP_EMB, v)
        raise AssertionError("unencodable operand " + str(arg))

    def _compile(self, rite):
        out = []
        labels = dict(rite.labels)
        for op in rite.ops:
            code = op.code
            tgt = op.tgt
            args = op.args
            if op.name == "b" or op.name.startswith("b."):
                args = ()                   # target lives in tgt
            elif op.name in ("cbz", "cbnz"):
                args = (args[0],)           # register only; target in tgt
            elif op.name in ("bl", "tail"):
                tgt = op.args[0][1]        # callee name resolved at run
                args = ()
            elif op.name in ("blr",):
                tgt = -1
                args = (args[0],)
            elif op.name == "alloc":
                # permission sets are proof-time concepts: raw machines
                # only track the size
                args = tuple(x for x in args if x[0] != "perm")
            elif op.name in ("seal",):
                args = ()                   # no code on silicon, none here
            a = tuple(self._enc(x) for x in args)
            out.append((code, tgt, op.line, a))
        return (out, labels)

    # ------------------------------------------------------------------
    def _fault(self, code, title, msg, line=None, hint=None):
        raise HolyError(code, title, msg, line, None, hint, fault=True)

    def _val(self, src):
        if src[0] == OP_IMM:
            return src[1] & self.mask
        return self.regs[src[1]]

    # ------------------------------------------------------------------
    def run(self):
        try:
            self._run_inner()
        except HolyError as e:
            if not e.fault:
                raise
            self.fault = e
            self.halted = True
            self.exit_code = 1
            self.rolled_back = [f[0] for f in self.frames]
        return self

    def _run_inner(self):
        regs = self.regs
        mem = self.mem
        mask = self.mask
        wbits = self.wbits
        sign_bit = self.sign_bit
        wbytes = self.wbytes
        rites = self.rites
        order = self.prog.order
        strings = self.prog.strings
        relic_vals = self.relic_vals
        frames = self.frames
        blackbox = self.blackbox
        budget = self.step_budget
        out = sys.stdout

        cur_name = self.cur
        ops, labels = rites[cur_name]
        n_ops = len(ops)
        ip = 0
        steps = 0
        rng = self.rng_state
        sp = self.sp
        self._loop(regs, mem, mask, wbits, sign_bit, wbytes, rites, order,
                   strings, relic_vals, frames, blackbox, budget, out,
                   cur_name, ops, n_ops, ip, steps, rng, sp)

    def _loop(self, regs, mem, mask, wbits, sign_bit, wbytes, rites, order,
              strings, relic_vals, frames, blackbox, budget, out,
              cur_name, ops, n_ops, ip, steps, rng, sp):
        """The hot loop: machine state lives in locals; every exit path
        (halt, fault, budget) syncs it back through the finally."""
        # local opcode aliases (dict-free dispatch)
        mov = _MOV
        add = _ADD
        sub = _SUB
        mul = _MUL
        div = _DIV
        mod = _MOD
        op_and = _AND
        orr = _ORR
        eor = _EOR
        op_not = _NOT
        neg = _NEG
        lsl = _LSL
        lsr = _LSR
        asr = _ASR
        cmp = _CMP
        sdiv = _SDIV
        smod = _SMOD
        mulh = _MULH
        b = _B
        b_eq = _BEQ
        b_ne = _BNE
        b_lt = _BLT
        b_le = _BLE
        b_gt = _BGT
        b_ge = _BGE
        b_hs = _BHS
        b_lo = _BLO
        b_hi = _BHI
        b_ls = _BLS
        cbz = _CBZ
        cbnz = _CBNZ
        br = _BR
        blr = _BLR
        bl = _BL
        tail = _TAIL
        ret = _RET
        push = _PUSH
        pop = _POP
        alloc = _ALLOC
        carve = _CARVE
        seal = _SEAL
        lend = _LEND
        take = _TAKE
        free = _FREE
        ldr = _LDR
        ldrb = _LDRB
        op_str = _STR
        strb = _STRB
        get = _GET
        op_set = _SET
        mrs = _MRS
        msr = _MSR
        ioin = _IOIN
        ioout = _IOOUT
        embed = _EMBED
        emit = _EMIT
        emits = _EMITS
        hear = _HEAR
        revert = _REVERT
        panic = _PANIC
        halt = _HALT
        nop = _NOP

        def enter(name, rip):
            nonlocal cur_name, ops, labels, n_ops, ip
            if len(frames) >= MAX_CALL_DEPTH:
                self._fault("HA-F3004", "call depth exceeded",
                            f"more than {MAX_CALL_DEPTH} nested rite calls "
                            f"(runaway recursion?)")
            frames.append((cur_name, rip, regs[4:12]))
            cur_name = name
            ops, labels = rites[name]
            n_ops = len(ops)
            ip = 0

        try:
            while True:
                if steps >= budget:
                    self._fault("HA-F3009", "step budget exceeded",
                                f"the machine executed {budget} steps "
                                f"without halting (infinite loop?)")
                if ip >= n_ops:
                    if cur_name == "main":
                        self.exit_code = 0
                        self.halted = True
                        return
                    f = frames.pop()
                    regs[4:12] = f[2]
                    if not frames:
                        self.halted = True
                        self.exit_code = 0
                        return
                    cur_name, ip, saved = f
                    ops, labels = rites[cur_name]
                    n_ops = len(ops)
                    continue

                code, tgt, line, a = ops[ip]
                steps += 1
                blackbox.append((steps, cur_name, ip, line))
                if self.trace:
                    self._trace_line(cur_name, ip, code, a)

                # ---- moves & arithmetic ------------------------------
                if code == mov:
                    src = a[1]
                    d = a[0][1]
                    if src[0] == OP_IMM:
                        regs[d] = src[1] & mask
                    else:
                        regs[d] = regs[src[1]]
                    ip += 1
                    continue

                if code <= mulh and code != cmp:
                    x = self._val(a[1])
                    y = self._val(a[2])
                    if code == add:
                        r = x + y
                    elif code == sub:
                        r = x - y
                    elif code == mul:
                        r = x * y
                    elif code == div:
                        if y == 0:
                            self._fault("HA-F3010", "division by zero",
                                        "`div` by #0 halted the raw machine", line)
                        r = x // y
                    elif code == mod:
                        if y == 0:
                            self._fault("HA-F3010", "division by zero",
                                        "`mod` by #0 halted the raw machine", line)
                        r = x % y
                    elif code == op_and:
                        r = x & y
                    elif code == orr:
                        r = x | y
                    elif code == eor:
                        r = x ^ y
                    elif code == lsl:
                        r = x << (y & (wbits - 1))
                    elif code == lsr:
                        r = x >> (y & (wbits - 1))
                    elif code == asr:
                        sh = y & (wbits - 1)
                        sv = x - (1 << wbits) if x >= sign_bit else x
                        r = sv >> sh
                    elif code == sdiv:
                        if y == 0:
                            self._fault("HA-F3010", "division by zero",
                                        "`sdiv` by #0 halted the raw machine", line)
                        sx = x - (1 << wbits) if x >= sign_bit else x
                        sy = y - (1 << wbits) if y >= sign_bit else y
                        q = abs(sx) // abs(sy)
                        r = -q if (sx < 0) != (sy < 0) else q
                    elif code == smod:
                        if y == 0:
                            self._fault("HA-F3010", "division by zero",
                                        "`smod` by #0 halted the raw machine", line)
                        sx = x - (1 << wbits) if x >= sign_bit else x
                        sy = y - (1 << wbits) if y >= sign_bit else y
                        q = abs(sx) // abs(sy)
                        if (sx < 0) != (sy < 0):
                            q = -q
                        r = sx - q * sy
                    else:  # mulh
                        r = (x * y) >> wbits
                    regs[a[0][1]] = r & mask
                    ip += 1
                    continue

                if code == op_not or code == neg:
                    x = self._val(a[1])
                    regs[a[0][1]] = (~x if code == op_not else -x) & mask
                    ip += 1
                    continue

                if code == cmp:
                    x = self._val(a[0])
                    y = self._val(a[1])
                    r = (x - y) & mask
                    self.z = r == 0
                    self.n = bool(r & sign_bit)
                    self.c = x >= y
                    ip += 1
                    continue

                # ---- branches ----------------------------------------
                if code == b:
                    ip = tgt
                    continue

                if b_eq <= code <= b_ls:
                    z, n, c = self.z, self.n, self.c
                    take = (
                        z, not z, n, n or z, (not n) and (not z), (not n),
                        c, (not c), c and (not z), ((not c) or z),
                    )[code - b_eq]
                    if take:
                        ip = tgt
                    else:
                        ip += 1
                    continue

                if code == cbz or code == cbnz:
                    v = regs[a[0][1]]
                    if (v == 0) == (code == cbz):
                        ip = tgt
                    else:
                        ip += 1
                    continue

                if code == br:
                    ip = regs[a[0][1]]
                    continue

                # ---- calls -------------------------------------------
                if code == bl:
                    enter(tgt, ip + 1)
                    continue

                if code == blr:
                    idx = regs[a[0][1]]
                    if idx >= len(order):
                        self._fault("HA-F3017", "computed call out of range",
                                    f"blr: rite table index {idx} does not exist "
                                    f"(the program has {len(order)} rite(s))", line)
                    enter(order[idx], ip + 1)
                    continue

                if code == tail:
                    # dissolve this frame; the callee inherits its return ip
                    if frames:
                        f = frames.pop()
                        ret_ip = f[1]
                    else:
                        ret_ip = 0
                    if len(frames) >= MAX_CALL_DEPTH:
                        self._fault("HA-F3004", "call depth exceeded",
                                    f"more than {MAX_CALL_DEPTH} nested rite calls",
                                    line)
                    frames.append((cur_name, ret_ip, regs[4:12]))
                    cur_name = tgt
                    ops, labels = rites[tgt]
                    n_ops = len(ops)
                    ip = 0
                    continue

                if code == ret:
                    if not frames:
                        self.halted = True
                        self.exit_code = 0
                        return
                    f = frames.pop()
                    regs[4:12] = f[2]
                    cur_name = f[0]
                    ip = f[1]
                    ops, labels = rites[cur_name]
                    n_ops = len(ops)
                    continue

                # ---- stack -------------------------------------------
                if code == push:
                    sp -= isa.STACK_STRIDE
                    if sp < STACK_BASE:
                        sp += isa.STACK_STRIDE
                        self._fault("HA-F3013", "stack overflow",
                                    f"push would pass the "
                                    f"{isa.STACK_RESERVE // 1024}KiB machine stack",
                                    line)
                    mem[sp:sp + wbytes] = regs[a[0][1]].to_bytes(wbytes, "little")
                    ip += 1
                    continue

                if code == pop:
                    if sp + wbytes > STACK_TOP:
                        self._fault("HA-F3014", "stack underflow",
                                    "`pop` found an empty stack", line)
                    regs[a[0][1]] = int.from_bytes(mem[sp:sp + wbytes], "little")
                    sp += isa.STACK_STRIDE
                    ip += 1
                    continue

                # ---- raw memory (keys are plain addresses) -----------
                if code == alloc:
                    size = a[1][1]
                    addr = (self.heap + 15) & ~15
                    if size <= 0 or addr + size > STACK_BASE:
                        self._fault("HA-F3007", "allocation failed",
                                    f"cannot allocate {size} bytes "
                                    f"(RAM exhausted or bad size)", line)
                    self.heap = addr + size
                    regs[a[0][1]] = addr
                    ip += 1
                    continue

                if code == carve:
                    self._fault("HA-F3011", "carve refused",
                                "carve needs the guard: a raw machine has no "
                                "object sizes to split by", line,
                                hint="drop `.raw` (or drop carve) -- in raw mode "
                                     "you own the addresses")
                    return

                if code == seal or code == free or \
                        code == lend or code == take:
                    # proof-time concepts; silicon needs no code
                    if code == lend:
                        regs[a[1][1]] = regs[a[0][1]]
                    ip += 1
                    continue

                if code == ldr or code == ldrb or \
                        code == str or code == strb:
                    base, okind, oval = a[1][1], a[1][2], a[1][3]
                    delta = oval if okind == OP_IMM else regs[oval]
                    addr = regs[base] + delta
                    acc = 1 if (code == ldrb or code == strb) else wbytes
                    if addr < 0 or addr + acc > STACK_TOP:
                        self._fault("HA-F3001", "out-of-bounds access blocked",
                                    f"`{self._mn(code)}` touches 0x{addr:x}.."
                                    f"0x{addr + acc - 1:x} outside physical RAM "
                                    f"(0..0x{STACK_TOP:x})", line,
                                    hint="devices live at 0x%x..0x%x and are "
                                         "reached with ioin/ioout"
                                         % (isa.MMIO_BASE,
                                            isa.MMIO_BASE + isa.MMIO_SIZE - 1))
                    if code == ldr:
                        regs[a[0][1]] = int.from_bytes(mem[addr:addr + acc],
                                                       "little")
                    elif code == ldrb:
                        regs[a[0][1]] = mem[addr]
                    elif code == op_str:
                        mem[addr:addr + acc] = (self._val(a[0]) & mask) \
                            .to_bytes(acc, "little")
                    else:
                        mem[addr] = self._val(a[0]) & 0xFF
                    ip += 1
                    continue

                # ---- relics ------------------------------------------
                if code == get:
                    regs[a[0][1]] = relic_vals[a[1][1]]
                    ip += 1
                    continue

                if code == op_set:
                    relic_vals[a[1][1]] = self._val(a[0]) & mask
                    ip += 1
                    continue

                # ---- special registers -------------------------------
                if code == mrs:
                    spec = a[1][1]
                    if spec == 0:                     # sp
                        v = sp
                    elif spec == 1:                   # lr
                        v = frames[-1][1] if frames else 0
                    elif spec == 2:                   # pc
                        v = ip
                    else:                             # flags
                        v = ((1 if self.z else 0) | (2 if self.n else 0)
                             | (4 if self.c else 0))
                    regs[a[0][1]] = v & mask
                    ip += 1
                    continue

                if code == msr:
                    spec = a[0][1]
                    v = self._val(a[1])
                    if spec == 0:
                        sp = v
                    elif spec == 3:
                        self.z = bool(v & 1)
                        self.n = bool(v & 2)
                        self.c = bool(v & 4)
                    else:
                        self._fault("HA-F3018", "write to a read-only register",
                                    f"`msr` supports sp and flags only", line)
                    ip += 1
                    continue

                # ---- devices -----------------------------------------
                if code == ioin:
                    base, okind, oval = a[1][1], a[1][2], a[1][3]
                    addr = regs[base] + (oval if okind == OP_IMM else regs[oval])
                    if not (isa.MMIO_BASE <= addr < isa.MMIO_BASE + isa.MMIO_SIZE) \
                            or addr & 3:
                        self._fault("HA-F3016", "device access outside the MMIO window",
                                    f"0x{addr:x} is not a word-aligned device",
                                    line)
                    off = addr - isa.MMIO_BASE
                    if off == 0x00:
                        b = sys.stdin.buffer.read(1)
                        v = b[0] if b else mask
                    elif off == 0x04:
                        v = steps & mask
                    elif off == 0x08:
                        rng = (rng * 6364136223846793005
                               + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
                        v = (rng >> 33) & mask
                    elif off == 0x10:
                        v = STACK_TOP & mask
                    else:
                        v = 0
                    regs[a[0][1]] = v
                    ip += 1
                    continue

                if code == ioout:
                    base, okind, oval = a[0][1], a[0][2], a[0][3]
                    addr = regs[base] + (oval if okind == OP_IMM else regs[oval])
                    if not (isa.MMIO_BASE <= addr < isa.MMIO_BASE + isa.MMIO_SIZE) \
                            or addr & 3:
                        self._fault("HA-F3016", "device access outside the MMIO window",
                                    f"0x{addr:x} is not a word-aligned device",
                                    line)
                    off = addr - isa.MMIO_BASE
                    v = self._val(a[1])
                    if off == 0x00:
                        out.write(chr(v & 0xFF))
                    elif off == 0x08:
                        rng = v & 0xFFFFFFFFFFFFFFFF
                    elif off == 0x0C:
                        self.exit_code = v & 0xFF
                        self.halted = True
                        return
                    ip += 1
                    continue

                # ---- embed -------------------------------------------
                if code == embed:
                    blob = self.prog.embeds[a[1][1]]
                    addr = (self.heap + 15) & ~15
                    size = len(blob)
                    if size <= 0 or addr + size > STACK_BASE:
                        self._fault("HA-F3007", "allocation failed",
                                    f"cannot embed {size} bytes "
                                    f"(RAM exhausted)", line)
                    self.heap = addr + size
                    mem[addr:addr + size] = blob
                    regs[a[0][1]] = addr
                    ip += 1
                    continue

                # ---- console -----------------------------------------
                if code == emit:
                    fmt = a[1][1]
                    v = regs[a[0][1]]
                    if fmt == 0:
                        sv = v if v < sign_bit else v - (1 << wbits)
                        out.write(str(sv))
                        out.write("\n")
                    elif fmt == 1:
                        out.write(hex(v))
                        out.write("\n")
                    else:
                        out.write(chr(v & 0xFF))
                    ip += 1
                    continue

                if code == emits:
                    out.write(strings[a[0][1]])
                    ip += 1
                    continue

                if code == hear:
                    b = sys.stdin.buffer.read(1)
                    regs[a[0][1]] = b[0] if b else mask
                    ip += 1
                    continue

                # ---- raw exits ---------------------------------------
                if code == revert:
                    # nothing was snapshotted: stopping IS the rollback
                    self.exit_code = 1
                    self.halted = True
                    return

                if code == panic:
                    self._fault("HA-F3015", "panic",
                                strings[a[0][1]], line,
                                hint="raw mode: nothing to roll back, the machine "
                                     "stopped")
                    return

                if code == halt:
                    self.exit_code = regs[0] & 0xFF
                    self.halted = True
                    return

                # nop
                ip += 1


        finally:
            # sync machine-level counters no matter how we exited
            self.steps = steps
            self.rng_state = rng
            self.sp = sp

    # ------------------------------------------------------------------
    def _mn(self, code):
        for name, c in C.items():
            if c == code:
                return name
        return "?"

    def _trace_line(self, rname, ip, code, a):
        parts = []
        for x in a:
            if x[0] == OP_IMM:
                parts.append("#%d" % x[1])
            elif x[0] == OP_REG:
                parts.append("x%d" % x[1])
            elif x[0] == OP_MEM:
                inner = "x%d" % x[1]
                if x[2] == OP_IMM and x[3]:
                    inner += ", #%d" % x[3]
                elif x[2] == OP_REG:
                    inner += ", x%d" % x[3]
                parts.append("[" + inner + "]")
            elif x[0] == OP_FMT:
                parts.append(("dec", "hex", "char")[x[1]])
            elif x[0] == OP_STR:
                parts.append('"%s"' % self.prog.strings[x[1]].replace("\n", "\\n"))
            elif x[0] == OP_SPEC:
                parts.append(("sp", "lr", "pc", "flags")[x[1]])
            elif x[0] == OP_REL:
                parts.append(self.prog.relic_order[x[1]])
        print(f"[{self.steps:>6} {rname}:{ip:>3}] "
              f"{self._mn(code)} {' '.join(parts)}")

    # ------------------------------------------------------------------
    def blackbox_lines(self):
        """Human-readable flight-recorder tape of the last instructions."""
        out = []
        for steps, rname, ip, line in list(self.blackbox):
            ops, _ = self.rites[rname]
            what = "?"
            if ip < len(ops):
                code, tgt, _l, a = ops[ip]
                parts = []
                for x in a:
                    if x[0] == OP_IMM:
                        parts.append("#%d" % x[1])
                    elif x[0] == OP_REG:
                        parts.append("x%d" % x[1])
                    elif x[0] == OP_MEM:
                        inner = "x%d" % x[1]
                        if x[2] == OP_IMM and x[3]:
                            inner += ", #%d" % x[3]
                        elif x[2] == OP_REG:
                            inner += ", x%d" % x[3]
                        parts.append("[" + inner + "]")
                    elif x[0] == OP_FMT:
                        parts.append(("dec", "hex", "char")[x[1]])
                    elif x[0] == OP_STR:
                        parts.append('"%s"' % self.prog.strings[x[1]]
                                     .replace("\n", "\\n"))
                    elif x[0] == OP_SPEC:
                        parts.append(("sp", "lr", "pc", "flags")[x[1]])
                    elif x[0] == OP_REL:
                        parts.append(self.prog.relic_order[x[1]])
                what = self._mn(code) + (" " + " ".join(parts) if parts else "")
            out.append(f"  step {steps:>8}  {rname}:{ip:<4} (line {line})  {what}")
        return out
