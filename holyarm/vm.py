"""Holy Arm VM -- the deterministic 32/64-bit simulator.

Execution model:
  * rites are the unit of ATOMICITY -- each invocation snapshots machine
    state (registers, keys, heap, written pages) and either COMMITS on a
    normal return or ROLLS BACK on `revert`/fault: all-or-nothing.
  * every memory access is checked at run-time against the key it uses:
    bounds, permissions, use-after-free, wrong-kind -- even where the
    Witness already proved safety statically.
  * faults cascade: a fault rolls the entire call chain back, so the
    machine NEVER rests in a half-written state.

Snapshots use page-level copy-on-write (4 KiB) so rollback costs scale
with dirt, not with heap size.
"""

from __future__ import annotations

from . import isa
from .errors import HolyError

PAGE = 4096
MAX_CALL_DEPTH = 200
DEFAULT_STEP_BUDGET = 10_000_000


class Snapshot:
    __slots__ = ("regs", "kinds", "keys", "heap", "next_key", "z", "n", "pages")

    def __init__(self, vm):
        self.regs = list(vm.regs)
        self.kinds = list(vm.kinds)
        self.keys = {k: (e.alive, e.perms) for k, e in vm.keys.items()}
        self.heap = vm.heap
        self.next_key = vm.next_key
        self.z = vm.z
        self.n = vm.n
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

        self.mem = bytearray(1 << 20)
        self.heap = 0x10000
        self.regs = [0] * 16
        self.kinds = [None] * 16          # None | 'int' | ('key', id)
        self.z = False
        self.n = False
        self.keys = {}
        self.next_key = 1
        self.rite_stack = []              # (name, return_ip)
        self.snapshots = []
        self.cur = program.main
        self.ip = 0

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
        self.snapshots.append(Snapshot(self))
        self.rite_stack.append((name, return_ip))
        self.cur = self.prog.rites[name]
        self.ip = 0
        # callee starts clean except the argument slots it was handed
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
        base_snap = self.snapshots[0]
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
            chain = [name for name, _ in self.rite_stack]
            self.fault = e
            self.halted = True
            self.exit_code = 1
            # cascade rollback to the program's initial state
            self._restore(base_snap)
            self.snapshots.clear()
            self.rite_stack.clear()
            self.rolled_back = chain
        return self

    # ------------------------------------------------------------------
    def _write_mem(self, addr, data):
        pid = addr // PAGE
        if self.snapshots and pid not in self.snapshots[-1].pages:
            start = pid * PAGE
            self.snapshots[-1].pages[pid] = bytes(self.mem[start:start + PAGE])
        self.mem[addr:addr + len(data)] = data

    def _key_of(self, regn, op, need_write=False):
        kind = self.kinds[regn]
        if kind is None or isinstance(kind, str):
            self._fault("HA-F3006", "memory access without a key",
                        f"x{regn} holds no key; Holy Arm has no raw pointers",
                        op.line, hint="`alloc x" + str(regn) + ", #size` first")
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

    # ------------------------------------------------------------------
    def _exec(self, op):
        nm, a = op.name, op.args
        line = op.line
        if self.trace:
            print(self._fmt_trace(op))

        if nm == "mov":
            src = a[1]
            dst = a[0][1]
            if src[0] == "imm":
                self._set_reg(dst, src[1] & self.mask, op)
            else:
                s = src[1]
                if isinstance(self.kinds[s], tuple) and self.kinds[s][0] == "key":
                    # keys MOVE
                    self._set_reg(dst, self.regs[s], op)
                    self.kinds[dst] = self.kinds[s]
                    self.kinds[s] = None
                    self.regs[s] = 0
                else:
                    self._set_reg(dst, self.regs[s], op)

        elif nm in ("add", "sub", "mul", "and", "orr", "eor",
                    "lsl", "lsr", "asr"):
            x = self._value(a[1], op)
            y = self._value(a[2], op)
            if nm == "add":
                r = x + y
            elif nm == "sub":
                r = x - y
            elif nm == "mul":
                r = x * y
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

        elif nm == "cmp":
            x = self._value(a[0], op)
            y = self._value(a[1], op)
            r = (x - y) & self.mask
            self.z = r == 0
            self.n = bool(r & self.sign_bit)

        elif nm == "b":
            self.ip = self.cur.label_index(a[0][1])
            return

        elif nm in ("b.eq", "b.ne", "b.lt", "b.le", "b.gt", "b.ge"):
            take = {
                "b.eq": self.z, "b.ne": not self.z,
                "b.lt": self.n, "b.le": self.n or self.z,
                "b.gt": not self.n and not self.z,
                "b.ge": not self.n,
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

        elif nm == "ret":
            self._do_ret()
            return

        elif nm == "alloc":
            size = a[1][1]
            perms = a[2][1] if len(a) > 2 else "rw"
            addr = (self.heap + 15) & ~15
            if size <= 0 or addr + size >= len(self.mem) - PAGE:
                self._fault("HA-F3007", "allocation failed",
                            f"cannot allocate {size} bytes (heap exhausted or bad size)",
                            line)
            kid = self.next_key
            self.next_key += 1
            self.heap = addr + size
            self.keys[kid] = KeyEntry(size, perms, addr)
            self._set_reg(a[0][1], kid, op)
            self.kinds[a[0][1]] = ("key", kid)

        elif nm == "seal":
            entry = self._key_of(a[0][1], op)
            if a[1][1] == "rw" and entry.perms == "ro":
                self._fault("HA-F3002", "permission upgrade refused",
                            "seal cannot reopen a read-only key", line)
            entry.perms = a[1][1]

        elif nm == "free":
            kind = self.kinds[a[0][1]]
            if kind is None:
                self._fault("HA-F3006", "free of a non-key",
                            f"x{a[0][1]} holds no key", line)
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

        elif nm == "revert":
            name, rip = self.rite_stack.pop()
            self._restore(self.snapshots.pop())
            self.reverted += 1
            if not self.rite_stack:
                self.halted = True
                self.exit_code = 1 if self.exit_code == 0 else self.exit_code
            else:
                self.cur = self.prog.rites[self.rite_stack[-1][0]]
                self.ip = rip
            return

        elif nm == "halt":
            self._do_halt(self.regs[0] & 0xFF)
            return

        elif nm == "nop":
            pass

        self.ip += 1

    def _do_ret(self):
        name, rip = self.rite_stack.pop()
        # argument slots may return keys; anywhere else is a leak
        for r, k in enumerate(self.kinds):
            if isinstance(k, tuple) and r not in isa.ARG_REGS:
                self._fault("HA-F3005", "key leaked across ret",
                            f"rite `{name}` returns while a key lives in x{r}",
                            None, hint="argument keys return in x0-x3; free the rest")
        snap = self.snapshots.pop()  # commit
        # callee-saved registers survive the call; x0-x3 carry the returns
        for r in list(range(4, 13)) + [15]:
            self.regs[r] = snap.regs[r]
            self.kinds[r] = snap.kinds[r]
        self.z, self.n = snap.z, snap.n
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

    # ------------------------------------------------------------------
    def _fmt(self, reg):
        kind = self.kinds[reg]
        v = self.regs[reg]
        if kind is not None and isinstance(kind, tuple):
            return f"x{reg}=key#{kind[1]}"
        return f"x{reg}=0x{v:0{self.wbytes * 2}x}"

    def _after_unused(self):
        return " "

    def _fmt_trace(self, op):
        return f"[{self.steps:>6} {self.cur.name}:{self.ip:>3}] {self._op_str(op)}"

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
            elif a[0] == "label":
                parts.append(a[1])
            elif a[0] == "rite":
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
