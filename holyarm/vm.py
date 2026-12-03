"""Holy Arm VM -- the deterministic 32/64-bit simulator.

Execution model:
  * rites are the unit of ATOMICITY -- each invocation snapshots machine
    state (registers, flags, keys, relics, heap, written pages, the
    stack pointer) and either COMMITS on a normal return or ROLLS BACK
    on `revert`/`panic`/fault: all-or-nothing.
  * every memory access is checked at run-time against the key it uses:
    bounds, permissions, use-after-free, wrong-kind -- even where the
    Witness already proved safety statically.
  * faults cascade: a fault rolls the entire call chain back, so the
    machine NEVER rests in a half-written state.
  * a flight recorder (the "black box") keeps the last executed
    instructions and is printed when the machine crashes.

Snapshots use page-level copy-on-write (4 KiB) so rollback costs scale
with dirt, not with heap size.
"""

from __future__ import annotations

import sys
from collections import deque

from . import isa
from .errors import HolyError

PAGE = 4096
MAX_CALL_DEPTH = 200
DEFAULT_STEP_BUDGET = 10_000_000
STACK_TOP = (1 << 20)                          # stack lives at the very top
STACK_BASE = STACK_TOP - isa.STACK_RESERVE
BLACKBOX_SIZE = 24


class Snapshot:
    __slots__ = ("regs", "kinds", "keys", "heap", "next_key",
                 "z", "n", "c", "sp", "relics", "pages")

    def __init__(self, vm):
        self.regs = list(vm.regs)
        self.kinds = list(vm.kinds)
        self.keys = {k: (e.alive, e.perms) for k, e in vm.keys.items()}
        self.heap = vm.heap
        self.next_key = vm.next_key
        self.z = vm.z
        self.n = vm.n
        self.c = vm.c
        self.sp = vm.sp
        self.relics = {n: tuple(v) for n, v in vm.relics.items()}
        self.pages = {}


class KeyEntry:
    __slots__ = ("size", "perms", "alive", "addr")

    def __init__(self, size, perms, addr):
        self.size = size
        self.perms = perms
        self.alive = True
        self.addr = addr


class VM:
    def __init__(self, program, trace=False, step_budget=DEFAULT_STEP_BUDGET):
        if program.main is None:
            raise HolyError(
                "HA-E0004", "no entry rite",
                "the program has no `rite main:` -- nothing to execute")
        self.prog = program
        self.mode = program.mode
        self.mask = isa.mask_for(program.mode)
        self.sign_bit = 1 << (isa.width_bits(program.mode) - 1)
        self.wbytes = isa.width_bytes(program.mode)
        self.trace = trace
        self.step_budget = step_budget

        self.mem = bytearray(STACK_TOP)
        self.heap = 0x10000
        self.regs = [0] * 16
        self.kinds = [None] * 16          # None | 'int' | key-state tuples
        self.z = False
        self.n = False
        self.c = False                    # carry: cmp set it if x >= y unsigned
        self.sp = STACK_TOP
        self.keys = {}
        self.next_key = 1
        self.relics = {}
        for name in program.relic_order:
            kind, init = program.relics[name]
            self.relics[name] = [kind, init & self.mask]
        self.rite_stack = []              # (name, return_ip, snapshot_or_None)
        self.cur = program.main
        self.ip = 0
        self.blackbox = deque(maxlen=BLACKBOX_SIZE)

        self.steps = 0
        self.halted = False
        self.exit_code = 0
        self.committed = 0
        self.reverted = 0
        self.fault = None                 # HolyError set on crash
        self.rolled_back = []

    # ------------------------------------------------------------------
    def _fault(self, code, title, msg, line=None, hint=None):
        raise HolyError(code, title, msg, line, None, hint, fault=True)

    def _enter_rite(self, name, return_ip=None):
        if len(self.rite_stack) >= MAX_CALL_DEPTH:
            self._fault("HA-F3004", "call depth exceeded",
                        f"more than {MAX_CALL_DEPTH} nested rite calls "
                        f"(runaway recursion?)")
        self.rite_stack.append((name, return_ip, Snapshot(self)))
        self.cur = self.prog.rites[name]
        self.ip = 0
        # callee starts clean except the argument slots it was handed
        args = self.kinds[:4]
        vals = self.regs[:4]
        self.kinds = [None] * 16
        self.regs = [0] * 16
        self.kinds[:4] = args
        self.regs[:4] = vals

    def _enter_tail(self, name, return_ip):
        """Tail-call: dissolve the current frame WITHOUT commit or rollback.

        The caller's page backups merge into the nearest owned snapshot
        below (or into the base snapshot), so the callee -- who now owns
        the transaction -- can still undo everything, or commit it all.
        A tail-chain is ONE transaction owned by its head's caller frame.
        """
        if len(self.rite_stack) >= MAX_CALL_DEPTH:
            self._fault("HA-F3004", "call depth exceeded",
                        f"more than {MAX_CALL_DEPTH} nested rite calls "
                        f"(runaway recursion?)")
        # a key or borrow stranded in a scratch register would be lost
        for r in range(4, 13):
            if isinstance(self.kinds[r], tuple):
                self._fault(
                    "HA-F3005", "key dropped across tail",
                    f"x{r} holds a key/borrow but `tail` dissolves the frame; "
                    f"only x0-x3 survive a tail-call",
                    None, hint="pass keys through x0-x3, as arguments")
        gone = self.rite_stack.pop()
        cur_snap = gone[2]
        if cur_snap is not None:
            # merge into the nearest owned snapshot below, else the base
            owner = None
            for entry in reversed(self.rite_stack):
                if entry[2] is not None:
                    owner = entry[2]
                    break
            if owner is None:
                owner = self._base
            for pid, data in cur_snap.pages.items():
                if pid not in owner.pages:
                    owner.pages[pid] = data
        self.rite_stack.append((name, return_ip, None))
        self.cur = self.prog.rites[name]
        self.ip = 0
        args = self.kinds[:4]
        vals = self.regs[:4]
        self.kinds = [None] * 16
        self.regs = [0] * 16
        self.kinds[:4] = args
        self.regs[:4] = vals

    def _restore(self, snap):
        self.regs = list(snap.regs)
        self.kinds = list(snap.kinds)
        self.heap = snap.heap
        self.next_key = snap.next_key
        self.z = snap.z
        self.n = snap.n
        self.c = snap.c
        self.sp = snap.sp
        self.relics = {n: list(v) for n, v in snap.relics.items()}
        for pid, data in snap.pages.items():
            start = pid * PAGE
            self.mem[start:start + PAGE] = data
        alive = {}
        for k, (al, perms) in snap.keys.items():
            alive[k] = (al, perms)
        for k, entry in self.keys.items():
            if k in alive:
                entry.alive, entry.perms = alive[k]
            else:
                entry.alive = False

    # ------------------------------------------------------------------
    def run(self):
        self._enter_rite("main")
        self._base = self.rite_stack[0][2]
        try:
            while not self.halted:
                if self.steps >= self.step_budget:
                    self._fault("HA-F3009", "step budget exceeded",
                                f"the machine executed {self.step_budget} steps "
                                f"without halting (infinite loop?)")
                if self.ip >= len(self.cur.ops):
                    # implicit return
                    if self.rite_stack[-1][0] == "main":
                        self._do_halt(0)
                    else:
                        self._do_ret()
                    continue
                op = self.cur.ops[self.ip]
                self.steps += 1
                self._exec(op)
        except HolyError as e:
            if not e.fault:
                raise
            chain = [name for name, _, _ in self.rite_stack]
            self.fault = e
            self.halted = True
            self.exit_code = 1
            # cascade rollback to the program's initial state
            self._restore(self._base)
            self.rite_stack.clear()
            self.rolled_back = chain
        return self

    # ------------------------------------------------------------------
    def blackbox_lines(self):
        """Human-readable flight-recorder tape of the last instructions."""
        out = []
        for steps, rname, ip, line in list(self.blackbox):
            op = self.prog.rites[rname].ops[ip] if ip < len(
                self.prog.rites[rname].ops) else None
            what = self._op_str(op) if op is not None else "?"
            out.append(f"  step {steps:>8}  {rname}:{ip:<4} (line {line})  {what}")
        return out

    def _write_mem(self, addr, data):
        pid = addr // PAGE
        owner = None
        for entry in reversed(self.rite_stack):
            if entry[2] is not None:
                owner = entry[2]
                break
        if owner is not None and pid not in owner.pages:
            start = pid * PAGE
            owner.pages[pid] = bytes(self.mem[start:start + PAGE])
        self.mem[addr:addr + len(data)] = data

    def _key_of(self, regn, op, need_write=False):
        kind = self.kinds[regn]
        if kind is None or isinstance(kind, str):
            self._fault("HA-F3006", "memory access without a key",
                        f"x{regn} holds no key; Holy Arm has no raw pointers",
                        op.line, hint="`alloc x" + str(regn) + ", #size` first")
        state = kind[0]
        if state == "frozen":
            self._fault("HA-F3012", "key lent out",
                        f"the key in x{regn} is currently lent; take the "
                        f"borrow back first (`take`)", op.line,
                        hint="while a key is lent, the original is frozen")
        if state not in ("key", "borrow"):
            self._fault("HA-F3003", "use-after-free",
                        f"the value in x{regn} is not a live key", op.line,
                        hint="every key lives exactly once")
        kid = kind[1]
        entry = self.keys.get(kid)
        if entry is None or not entry.alive:
            self._fault("HA-F3003", "use-after-free",
                        f"key in x{regn} was already freed", op.line,
                        hint="every key lives exactly once")
        if need_write and entry.perms != "rw":
            self._fault("HA-F3002", "permission denied",
                        f"key in x{regn} is read-only; `{op.name}` needs rw",
                        op.line, hint="seal keys only after the last store")
        return entry

    def _value(self, src, op):
        if src[0] == "imm":
            return src[1] & self.mask
        r = src[1]
        if isinstance(self.kinds[r], tuple):
            self._fault("HA-F3006", "key used as an integer",
                        f"x{r} holds a key; keys cannot enter `{op.name}`",
                        op.line, hint="load the value first: `ldr xt, [x" + str(r) + "]`")
        return self.regs[r]

    def _set_reg(self, regn, value, op):
        if isinstance(self.kinds[regn], tuple):
            self._fault("HA-F3008", "key overwritten without free",
                        f"`{op.name}` would discard the key in x{regn}", op.line,
                        hint="`free` it first")
        self.regs[regn] = value & self.mask
        self.kinds[regn] = "int"

    def _mint(self, regn, kid, op):
        if isinstance(self.kinds[regn], tuple):
            self._fault("HA-F3008", "key overwritten without free",
                        f"`{op.name}` would discard the key in x{regn}", op.line,
                        hint="`free` it first")
        self.regs[regn] = kid & self.mask
        self.kinds[regn] = ("key", kid)

    # ------------------------------------------------------------------
    def _exec(self, op):
        nm, a = op.name, op.args
        line = op.line
        self.blackbox.append((self.steps, self.cur.name, self.ip, line))
        if self.trace:
            print(self._fmt_trace(op))

        if nm == "mov":
            src = a[1]
            dst = a[0][1]
            if src[0] == "imm":
                self._set_reg(dst, src[1] & self.mask, op)
            else:
                s = src[1]
                sk = self.kinds[s]
                if isinstance(sk, tuple):
                    if sk[0] == "frozen":
                        self._fault(
                            "HA-F3012", "move of a lent key",
                            f"x{s} is frozen (lent out); it cannot move until "
                            f"the borrow is taken back", line)
                    if sk[0] in ("key", "borrow"):
                        # keys and borrows MOVE
                        self._set_reg(dst, self.regs[s], op)
                        self.kinds[dst] = sk
                        self.kinds[s] = None
                        self.regs[s] = 0
                    else:
                        self._fault("HA-F3003", "use of a dead key",
                                    f"x{s} holds a dead key", line)
                else:
                    self._set_reg(dst, self.regs[s], op)

        elif nm in ("add", "sub", "mul", "and", "orr", "eor", "div", "mod",
                    "lsl", "lsr", "asr"):
            x = self._value(a[1], op)
            y = self._value(a[2], op)
            if nm == "add":
                r = x + y
            elif nm == "sub":
                r = x - y
            elif nm == "mul":
                r = x * y
            elif nm == "div":
                if y == 0:
                    self._fault("HA-F3010", "division by zero",
                                f"`div` by #0 is refused; the machine rolled back",
                                line, hint="guard the divisor: `cbnz xd, ok`")
                r = x // y
            elif nm == "mod":
                if y == 0:
                    self._fault("HA-F3010", "division by zero",
                                f"`mod` by #0 is refused; the machine rolled back",
                                line, hint="guard the divisor: `cbnz xd, ok`")
                r = x % y
            elif nm == "and":
                r = x & y
            elif nm == "orr":
                r = x | y
            elif nm == "eor":
                r = x ^ y
            elif nm == "lsl":
                sh = y & (isa.width_bits(self.mode) - 1)
                r = x << sh
            elif nm == "lsr":
                sh = y & (isa.width_bits(self.mode) - 1)
                r = x >> sh
            else:  # asr -- arithmetic shift on the signed interpretation
                sh = y & (isa.width_bits(self.mode) - 1)
                sv = x if x < self.sign_bit else x - (1 << isa.width_bits(self.mode))
                r = sv >> sh
            self._set_reg(a[0][1], r, op)

        elif nm in ("not", "neg"):
            x = self._value(a[1], op)
            self._set_reg(a[0][1], (~x if nm == "not" else -x), op)

        elif nm == "cmp":
            x = self._value(a[0], op)
            y = self._value(a[1], op)
            r = (x - y) & self.mask
            self.z = r == 0
            self.n = bool(r & self.sign_bit)
            self.c = x >= y                    # unsigned "no borrow"

        elif nm == "b":
            self.ip = self.cur.label_index(a[0][1])
            return

        elif nm in ("b.eq", "b.ne", "b.lt", "b.le", "b.gt", "b.ge",
                    "b.hs", "b.lo", "b.hi", "b.ls"):
            take = {
                "b.eq": self.z, "b.ne": not self.z,
                "b.lt": self.n, "b.le": self.n or self.z,
                "b.gt": not self.n and not self.z,
                "b.ge": not self.n,
                "b.hs": self.c, "b.lo": not self.c,
                "b.hi": self.c and not self.z,
                "b.ls": (not self.c) or self.z,
            }[nm]
            if take:
                self.ip = self.cur.label_index(a[0][1])
                return

        elif nm == "cbz":
            if isinstance(self.kinds[a[0][1]], tuple):
                self._fault("HA-F3006", "key used as an integer",
                            f"cbz on x{a[0][1]} which holds a key", line)
            if self.regs[a[0][1]] == 0:
                self.ip = self.cur.label_index(a[1][1])
                return

        elif nm == "cbnz":
            if isinstance(self.kinds[a[0][1]], tuple):
                self._fault("HA-F3006", "key used as an integer",
                            f"cbnz on x{a[0][1]} which holds a key", line)
            if self.regs[a[0][1]] != 0:
                self.ip = self.cur.label_index(a[1][1])
                return

        elif nm == "bl":
            self._enter_rite(a[0][1], return_ip=self.ip + 1)
            return

        elif nm == "tail":
            self._enter_tail(a[0][1], return_ip=self.rite_stack[-1][1])
            return

        elif nm == "ret":
            self._do_ret()
            return

        elif nm == "alloc":
            size = a[1][1]
            perms = a[2][1] if len(a) > 2 else "rw"
            addr = (self.heap + 15) & ~15
            if size <= 0 or addr + size > STACK_BASE:
                self._fault("HA-F3007", "allocation failed",
                            f"cannot allocate {size} bytes (heap exhausted or bad size)",
                            line)
            kid = self.next_key
            self.next_key += 1
            self.heap = addr + size
            self.keys[kid] = KeyEntry(size, perms, addr)
            self._mint(a[0][1], kid, op)

        elif nm == "carve":
            src, lo_r, hi_r = a[0][1], a[1][1], a[2][1]
            kind = self.kinds[src]
            if kind is None or not isinstance(kind, tuple) or kind[0] != "key":
                self._fault("HA-F3006", "carve of a non-key",
                            f"x{src} does not hold a live key", line,
                            hint="carve splits one live key into two")
            kid = kind[1]
            entry = self.keys.get(kid)
            if entry is None or not entry.alive:
                self._fault("HA-F3003", "use-after-free",
                            f"key in x{src} was already freed", line)
            size = entry.size
            if size < 2:
                self._fault("HA-F3011", "carve refused",
                            f"a {size}B key cannot be split into two live keys",
                            line, hint="carve needs at least 2 bytes")
            half = size // 2
            self._mint(lo_r, self.next_key, op)
            self.keys[self.next_key] = KeyEntry(half, entry.perms, entry.addr)
            self.next_key += 1
            self._mint(hi_r, self.next_key, op)
            self.keys[self.next_key] = KeyEntry(
                size - half, entry.perms, entry.addr + half)
            self.next_key += 1
            # the source key dies: one owner became exactly two owners
            entry.alive = False
            self.kinds[src] = None
            self.regs[src] = 0

        elif nm == "seal":
            entry = self._key_of(a[0][1], op)
            kind = self.kinds[a[0][1]]
            if kind[0] == "borrow":
                self._fault("HA-F3012", "seal of a borrow",
                            "seal the key itself, not a borrow", line,
                            hint="take the borrow back, seal, then lend again")
            if a[1][1] == "rw" and entry.perms == "ro":
                self._fault("HA-F3002", "permission upgrade refused",
                            "seal cannot reopen a read-only key", line)
            entry.perms = a[1][1]

        elif nm == "lend":
            src, dst = a[0][1], a[1][1]
            kind = self.kinds[src]
            if kind is None or not isinstance(kind, tuple) or kind[0] != "key":
                self._fault("HA-F3006", "lend of a non-key",
                            f"x{src} does not hold a live key", line)
            kid = kind[1]
            entry = self.keys.get(kid)
            if entry is None or not entry.alive:
                self._fault("HA-F3003", "use-after-free",
                            f"key in x{src} was already freed", line)
            if isinstance(self.kinds[dst], tuple):
                self._fault("HA-F3008", "key overwritten without free",
                            f"`lend` would discard the key in x{dst}", line,
                            hint="`free` it first")
            self.kinds[src] = ("frozen", kid)
            self.kinds[dst] = ("borrow", kid)
            self.regs[dst] = self.regs[src]

        elif nm == "take":
            borrow_r, frozen_r = a[0][1], a[1][1]
            bk = self.kinds[borrow_r]
            fk = self.kinds[frozen_r]
            if not (isinstance(bk, tuple) and bk[0] == "borrow"):
                self._fault("HA-F3012", "take without a borrow",
                            f"x{borrow_r} holds no borrow", line,
                            hint="`take` returns a lend to its owner")
            if not (isinstance(fk, tuple) and fk[0] == "frozen"):
                self._fault("HA-F3012", "take without an owner",
                            f"x{frozen_r} does not hold the frozen original", line)
            if bk[1] != fk[1]:
                self._fault("HA-F3012", "mismatched take",
                            f"the borrow in x{borrow_r} belongs to a different key "
                            f"than the one frozen in x{frozen_r}", line)
            self.kinds[frozen_r] = ("key", fk[1])
            self.kinds[borrow_r] = None
            self.regs[borrow_r] = 0

        elif nm == "free":
            kind = self.kinds[a[0][1]]
            if kind is None:
                self._fault("HA-F3006", "free of a non-key",
                            f"x{a[0][1]} holds no key", line)
            if not isinstance(kind, tuple):
                self._fault("HA-F3006", "free of a non-key",
                            f"x{a[0][1]} holds no key", line)
            if kind[0] == "frozen":
                self._fault("HA-F3012", "free of a lent key",
                            "take the borrow back before freeing", line)
            if kind[0] == "borrow":
                self._fault("HA-F3012", "free of a borrow",
                            "borrows are taken back with `take`, never freed", line)
            entry = self.keys[kind[1]]
            if not entry.alive:
                self._fault("HA-F3003", "double free",
                            f"key in x{a[0][1]} was already freed", line)
            entry.alive = False
            self.kinds[a[0][1]] = None
            self.regs[a[0][1]] = 0

        elif nm in ("ldr", "ldrb", "str", "strb"):
            acc = 1 if nm.endswith("b") else self.wbytes
            base, off = a[1][1], a[1][2]
            entry = self._key_of(base, op, need_write=nm in ("str", "strb"))
            delta = off[1] if off[0] == "imm" else self._value(off, op)
            if delta < 0 or delta + acc > entry.size:
                self._fault(
                    "HA-F3001", "out-of-bounds access blocked",
                    f"`{nm}` touches byte {delta}..{delta + acc - 1} of a "
                    f"{entry.size}B key in x{base}", line,
                    hint="the machine rolled back to protect memory")
            addr = entry.addr + delta
            if nm == "ldr":
                val = int.from_bytes(self.mem[addr:addr + acc], "little")
                self._set_reg(a[0][1], val, op)
            elif nm == "ldrb":
                val = self.mem[addr]
                self._set_reg(a[0][1], val, op)
            elif nm == "str":
                self._write_mem(addr, (self._value(a[0], op) & self.mask)
                                .to_bytes(acc, "little"))
            else:
                self._write_mem(addr, bytes([self._value(a[0], op) & 0xFF]))

        elif nm == "push":
            reg = a[0][1]
            if isinstance(self.kinds[reg], tuple):
                self._fault("HA-F3006", "key pushed on the stack",
                            f"x{reg} holds a key; linear keys may never live "
                            f"on the stack", line,
                            hint="keys move only through registers and arg slots")
            self.sp -= isa.STACK_STRIDE
            if self.sp < STACK_BASE:
                self.sp += isa.STACK_STRIDE
                self._fault("HA-F3013", "stack overflow",
                            f"push would pass the {isa.STACK_RESERVE // 1024}KiB "
                            f"machine stack", line)
            self._write_mem(self.sp, self.regs[reg].to_bytes(self.wbytes, "little"))

        elif nm == "pop":
            reg = a[0][1]
            if self.sp + self.wbytes > STACK_TOP:
                self._fault("HA-F3014", "stack underflow",
                            "`pop` found an empty stack", line)
            val = int.from_bytes(self.mem[self.sp:self.sp + self.wbytes], "little")
            self.sp += isa.STACK_STRIDE
            self._set_reg(reg, val, op)

        elif nm == "get":
            name = a[1][1]
            kind, _ = self.relics[name]
            if kind == "byte":
                self._set_reg(a[0][1], self.relics[name][1] & 0xFF, op)
            else:
                self._set_reg(a[0][1], self.relics[name][1], op)

        elif nm == "set":
            name = a[1][1]
            kind = self.relics[name][0]
            v = self._value(a[0], op)
            self.relics[name][1] = (v & 0xFF) if kind == "byte" else (v & self.mask)

        elif nm == "emit":
            fmt = a[1][1]
            reg = a[0][1]
            if isinstance(self.kinds[reg], tuple):
                self._fault("HA-F3006", "key used as an integer",
                            f"emit on x{reg} which holds a key", line)
            v = self.regs[reg]
            if fmt == "dec":
                sv = v if v < self.sign_bit else v - (1 << isa.width_bits(self.mode))
                print(sv)
            elif fmt == "hex":
                print(hex(v))
            else:
                print(chr(v & 0xFF), end="")

        elif nm == "emit.s":
            print(self.prog.strings[a[0][1]], end="")

        elif nm == "hear":
            b = sys.stdin.buffer.read(1)
            if b:
                self._set_reg(a[0][1], b[0], op)
            else:
                self._set_reg(a[0][1], self.mask, op)   # end of input

        elif nm == "revert":
            # unwind dissolved (tail) frames to the transaction owner
            while self.rite_stack[-1][2] is None:
                self.rite_stack.pop()
            name, rip, snap = self.rite_stack.pop()
            self._restore(snap)
            self.reverted += 1
            if not self.rite_stack:
                self.halted = True
                self.exit_code = 1 if self.exit_code == 0 else self.exit_code
            else:
                self.cur = self.prog.rites[self.rite_stack[-1][0]]
                self.ip = rip
            return

        elif nm == "panic":
            msg = self.prog.strings[a[0][1]]
            self._fault("HA-F3015", "panic", msg, line,
                        hint="panic is a clean crash: every effect was rolled back")

        elif nm == "halt":
            self._do_halt(self.regs[0] & 0xFF)
            return

        elif nm == "nop":
            pass

        self.ip += 1

    def _do_ret(self):
        name, rip, snap = self.rite_stack.pop()
        # argument slots may return keys; anywhere else is a leak
        for r, k in enumerate(self.kinds):
            if isinstance(k, tuple) and r not in isa.ARG_REGS:
                self._fault("HA-F3005", "key leaked across ret",
                            f"rite `{name}` returns while a key lives in x{r}",
                            None, hint="argument keys return in x0-x3; free the rest")
            if isinstance(k, tuple) and k[0] in ("borrow", "frozen") \
                    and r in isa.ARG_REGS:
                self._fault(
                    "HA-F3012", "borrow escaped across ret",
                    f"rite `{name}` returns with a lend/borrow in x{r}",
                    None, hint="take borrows back before returning")
        if snap is None:
            # a dissolved (tail) frame owns no snapshot: its effects are
            # still pending in the transaction of the frame below
            if not self.rite_stack:
                self.halted = True
                self.exit_code = 0
            else:
                self.cur = self.prog.rites[self.rite_stack[-1][0]]
                self.ip = rip
            return
        # callee-saved registers survive the call; x0-x3 carry the returns
        for r in list(range(4, 13)) + [15]:
            self.regs[r] = snap.regs[r]
            self.kinds[r] = snap.kinds[r]
        self.z, self.n, self.c = snap.z, snap.n, snap.c
        self.committed += 1
        if not self.rite_stack:
            self.halted = True
            self.exit_code = 0
        else:
            self.cur = self.prog.rites[self.rite_stack[-1][0]]
            self.ip = rip

    def _do_halt(self, code):
        for r, k in enumerate(self.kinds):
            if isinstance(k, tuple):
                self._fault("HA-F3005", "key leaked at halt",
                            f"a key still lives in x{r} at halt",
                            None, hint="free every key before halting")
        self.exit_code = code & 0xFF
        self.halted = True
        self.committed += 1
        self.rite_stack.clear()

    # ------------------------------------------------------------------
    def _fmt(self, reg):
        kind = self.kinds[reg]
        v = self.regs[reg]
        if kind is not None and isinstance(kind, tuple):
            tag = {"key": "key#", "borrow": "borrow#", "frozen": "frozen#"}.get(
                kind[0], kind[0] + "#")
            return f"x{reg}={tag}{kind[1]}"
        return f"x{reg}=0x{v:0{self.wbytes * 2}x}"

    def _fmt_trace(self, op):
        return (f"[{self.steps:>6} {self.cur.name}:{self.ip:>3}] "
                f"{self._op_str(op)}   | " +
                " ".join(self._fmt(r) for r in range(5)))

    def _op_str(self, op):
        parts = [op.name]
        for a in op.args:
            if a[0] == "reg":
                parts.append("x%d" % a[1])
            elif a[0] == "imm":
                parts.append("#%d" % a[1])
            elif a[0] == "perm":
                parts.append(a[1])
            elif a[0] == "fmt":
                parts.append(a[1])
            elif a[0] in ("label", "rite", "name"):
                parts.append(a[1])
            elif a[0] == "str":
                parts.append('"%s"' % self.prog.strings[a[1]].replace("\n", "\\n"))
            elif a[0] == "mem":
                base, off = a[1], a[2]
                inner = "x%d" % base
                if off[0] == "imm" and off[1]:
                    inner += ", #%d" % off[1]
                elif off[0] == "reg":
                    inner += ", x%d" % off[1]
                parts.append("[" + inner + "]")
        return " ".join(parts)
