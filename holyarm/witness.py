"""The Witness -- Holy Arm's built-in static proof engine.

Before any program runs, the Witness proves -- or refuses -- the program
against four laws:

  L1  KEY DISCIPLINE    keys never copy, never alias, never leak
  L2  BOUNDED MEMORY     every static access is provably inside its key
  L3  TOTAL INIT         no register is read before it is written
  L4  KEY PURITY         keys are never used as integers

It is a flow-sensitive abstract interpreter over each rite's CFG with
loop fixpoint iteration.  Phase 1 runs silently to a fixpoint; phase 2
re-runs the converged states once with diagnostics enabled (so every
error is reported exactly once).  Where the Witness stays silent, the
VM still checks dynamically -- two independent safety layers.
"""

from __future__ import annotations

from . import isa
from .errors import HolyError

# ---- abstract register states -----------------------------------------
#   None                written never
#   ("int",)            plain integer
#   ("top",)            argument slot: int or key, decided at run-time
#   ("key", kid, perm)  live key
#   ("moved", kid)      key moved away -- reading it is a bug
#   ("freed", kid)      key consumed  -- reading it is a bug
#   ("ambig_key",)      join of disagreeing key paths
#   ("maybe",)          maybe-uninitialized

UN = None
INT = ("int",)
COND_BRANCHES = ("b", "b.eq", "b.ne", "b.lt", "b.le", "b.gt", "b.ge",
                 "cbz", "cbnz")
TERMINALS = ("ret", "halt", "revert")


def _keyish(s):
    return s is not None and s[0] in ("key", "moved", "freed", "ambig_key")


def _join(a, b):
    if a == b:
        return a
    ka, kb = _keyish(a), _keyish(b)
    if ka or kb:
        a_live = ka and a[0] in ("key", "ambig_key")
        b_live = kb and b[0] in ("key", "ambig_key")
        if a_live or b_live:
            return ("ambig_key",)      # a live key may survive on one path
        if ka and kb:
            return a                   # both dead: stay dead
        return a if ka else b          # dead wins over uninit/int
    if a == ("top",) or b == ("top",):
        other = b if a == ("top",) else a
        if other == INT:
            return ("top",)
        if other is None or other == ("maybe",):
            return ("maybe",)
        return ("maybe",)
    if a is None or b is None:
        return ("maybe",)
    return ("maybe",)


def _join_state(s1, s2):
    return [_join(x, y) for x, y in zip(s1, s2)]


class KeyEvent:
    __slots__ = ("rite", "kid", "event", "line", "detail")

    def __init__(self, rite, kid, event, line, detail=""):
        self.rite = rite
        self.kid = kid
        self.event = event
        self.line = line
        self.detail = detail

    def label(self):
        if isinstance(self.kid, tuple) and self.kid and self.kid[0] == "a":
            return f"key#{self.kid[2]}"
        return "key#arg"


class WitnessReport:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.events = []
        self.loads_proven = 0
        self.stores_proven = 0
        self.keys_tracked = 0
        self.ops_analyzed = 0
        self.rites_analyzed = 0

    @property
    def ok(self):
        return not self.errors

    def render_summary(self, color) -> str:
        if self.errors:
            return color.red(f"RESULT: REFUSED -- {len(self.errors)} error(s)")
        w = f", {len(self.warnings)} warning(s)" if self.warnings else ""
        return (
            color.green("RESULT: PROVEN SAFE")
            + color.gray(
                f" -- {self.ops_analyzed} ops in {self.rites_analyzed} rite(s), "
                f"{self.loads_proven} load(s) and {self.stores_proven} store(s) proven, "
                f"{self.keys_tracked} key(s) tracked{w}"
            )
        )


class Witness:
    def __init__(self, program):
        self.prog = program
        self.report = WitnessReport()
        self.width = isa.width_bytes(program.mode)

    # ------------------------------------------------------------------
    def analyze(self) -> WitnessReport:
        for rname in self.prog.order:
            self._analyze_rite(self.prog.rites[rname])
        return self.report

    # ------------------------------------------------------------------
    def _key_size(self, rite, kid):
        if isinstance(kid, tuple) and kid and kid[0] == "a" and kid[1] == rite.name:
            if 0 <= kid[2] < len(rite.ops) and rite.ops[kid[2]].name == "alloc":
                return rite.ops[kid[2]].args[1][1]
        return None

    def _analyze_rite(self, rite):
        rep = self.report
        rep.rites_analyzed += 1
        blocks = self._build_blocks(rite)
        n = len(rite.ops)
        entry = [("top",)] * 4 + [UN] * 12
        blk_of = {}
        for b in blocks:
            blk_of[b[0]] = b

        def succs(blk):
            if blk[0] >= blk[1]:
                return []
            op = rite.ops[blk[1] - 1]
            if op.name in TERMINALS:
                return []
            if op.name == "b":
                tgt = blk_of.get(rite.label_index(op.args[0][1]))
                return [tgt] if tgt else []
            out = []
            if op.name in COND_BRANCHES:
                tgt = blk_of.get(rite.label_index(op.args[-1][1]))
                if tgt:
                    out.append(tgt)
            if blk[1] < n:
                out.append(blk_of.get(blk[1], None))
            return [s for s in out if s]

        preds = {b: [] for b in blocks}
        for b in blocks:
            for s in succs(b):
                preds[s].append(b)

        # ---- phase 1: silent fixpoint ---------------------------------
        state_out = {}
        work = [blocks[0]]
        guard = 0
        while work and guard < 4000:
            guard += 1
            blk = work.pop()
            if blk == blocks[0]:
                inp = entry
            else:
                ps = [state_out[p] for p in preds[blk] if p in state_out]
                if not ps:
                    continue  # unreachable for now
                acc = ps[0]
                for q in ps[1:]:
                    acc = _join_state(acc, q)
                inp = acc
            out, _ = self._transfer(rite, blk, inp, report=False)
            prev = state_out.get(blk)
            if prev is not None and prev != out:
                out = [p if p == q else _join(p, q) for p, q in zip(prev, out)]
            if prev != out:
                state_out[blk] = out
                work.extend(succs(blk))
            else:
                state_out.setdefault(blk, out)

        # dead blocks
        for b in blocks:
            if b not in state_out and b != blocks[0]:
                if b[0] < b[1]:
                    rep.warnings.append(HolyError(
                        "HA-W9001", "dead code",
                        f"rite `{rite.name}`: ops {b[0]}..{b[1] - 1} are unreachable",
                        rite.ops[b[0]].line))

        # ---- phase 2: reporting pass on converged states --------------
        for b in blocks:
            if b not in state_out:
                continue
            inp = entry if b == blocks[0] else None
            if inp is None:
                ps = [state_out[p] for p in preds[b] if p in state_out]
                if not ps:
                    continue
                acc = ps[0]
                for q in ps[1:]:
                    acc = _join_state(acc, q)
                inp = acc
            self._transfer(rite, b, inp, report=True)

        # implicit return at rite end
        last = blocks[-1]
        if last in state_out and not self._ends_terminal(rite, last):
            self._leak_check(state_out[last], max(1, len(rite.ops)), "rite end", True)

    def _ends_terminal(self, rite, blk):
        if blk[0] >= blk[1]:
            return True
        return rite.ops[blk[1] - 1].name in TERMINALS + ("b",)

    def _build_blocks(self, rite):
        n = len(rite.ops)
        if n == 0:
            return [(0, 0)]
        leaders = {0, n}
        for op in rite.ops:
            if op.name in COND_BRANCHES:
                leaders.add(rite.label_index(op.args[-1][1]))
                leaders.add(op.index + 1)
            if op.name in TERMINALS:
                leaders.add(op.index + 1)
        starts = sorted(x for x in leaders if 0 <= x < n)
        blocks = []
        for i, s in enumerate(starts):
            e = starts[i + 1] if i + 1 < len(starts) else n
            if s < e:
                blocks.append((s, e))
        return blocks or [(0, n)]

    # ------------------------------------------------------------------
    def _transfer(self, rite, blk, inp, report):
        """Abstractly run one block.  Returns (out_state, stopped_early)."""
        rep = self.report
        regs = list(inp)
        i = blk[0]
        while i < blk[1]:
            op = rite.ops[i]
            if report:
                rep.ops_analyzed += 1
            a = op.args
            nm = op.name

            if nm == "mov":
                dst = a[0][1]
                src = a[1]
                self._readable(regs, src, op, report, arith=False)
                if src[0] == "imm":
                    new = INT
                else:
                    k = regs[src[1]]
                    if dst == src[1]:
                        i += 1
                        continue
                    if k is not None and k[0] == "key":
                        if report:
                            rep.events.append(KeyEvent(rite.name, k[1], "moved", op.line))
                        regs[src[1]] = ("moved", k[1])
                        new = ("key", k[1], k[2])
                    else:
                        new = k
                self._drop_check(regs[dst], op, report)
                regs[dst] = new
                i += 1
                continue

            if nm in ("add", "sub", "mul", "and", "orr", "eor",
                      "lsl", "lsr", "asr", "cmp"):
                self._readable(regs, a[1], op, report, arith=True)
                if len(a) > 2:
                    self._readable(regs, a[2], op, report, arith=True)
                if nm != "cmp":
                    self._drop_check(regs[a[0][1]], op, report)
                    regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "b":
                break

            if nm in ("b.eq", "b.ne", "b.lt", "b.le", "b.gt", "b.ge"):
                break

            if nm in ("cbz", "cbnz"):
                self._readable(regs, a[0], op, report, arith=True)
                break

            if nm == "bl":
                # argument keys are handed to the callee and must come back
                # in the same argument slots (calling convention)
                for r in isa.CALLER_SAVED:
                    k = regs[r]
                    if r in isa.ARG_REGS:
                        if report and k is not None and k[0] == "key":
                            rep.events.append(KeyEvent(
                                rite.name, k[1], "passed to callee", op.line))
                        regs[r] = ("top",)
                    else:  # x12 plain clobber
                        if report and k is not None and k[0] == "key":
                            self._err("HA-E1003", "key dropped",
                                      f"x12 holds {KeyEvent('', k[1], '', 0).label()} "
                                      f"but bl clobbers x12; the key would be lost",
                                      op.line, op.col,
                                      hint="keys travel only in x0-x3")
                        regs[r] = UN
                i += 1
                continue

            if nm == "alloc":
                dst = a[0][1]
                kid = ("a", rite.name, op.index)
                self._drop_check(regs[dst], op, report)
                perms = a[2][1] if len(a) > 2 else "rw"
                regs[dst] = ("key", kid, perms)
                if report:
                    rep.events.append(KeyEvent(
                        rite.name, kid, f"alloc {a[1][1]}B {perms}", op.line))
                    rep.keys_tracked += 1
                i += 1
                continue

            if nm == "seal":
                k = regs[a[0][1]]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{a[0][1]} is sealed before any write", op.line, op.col, report)
                elif k[0] in ("moved", "freed"):
                    self._dead_key(k, op, report, reg=a[0][1])
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=a[0][1])
                elif k[0] == "key":
                    if a[1][1] == "rw" and k[2] == "ro":
                        if report:
                            self._err("HA-E0003", "cannot upgrade permissions",
                                      "seal only restricts: rw -> ro is allowed, ro stays ro",
                                      op.line, op.col)
                    elif a[1][1] == "ro" and k[2] == "rw":
                        regs[a[0][1]] = ("key", k[1], "ro")
                        if report:
                            rep.events.append(KeyEvent(rite.name, k[1], "sealed read-only", op.line))
                i += 1
                continue

            if nm == "free":
                k = regs[a[0][1]]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{a[0][1]} is freed before any write", op.line, op.col, report)
                elif k[0] in ("moved", "freed"):
                    self._dead_key(k, op, report, reg=a[0][1])
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=a[0][1])
                elif k[0] == "key":
                    regs[a[0][1]] = ("freed", k[1])
                    if report:
                        rep.events.append(KeyEvent(rite.name, k[1], "freed", op.line))
                # ('top',): dynamic -- the VM decides; state stays unknown
                else:
                    regs[a[0][1]] = ("top",)
                i += 1
                continue

            if nm in ("ldr", "ldrb", "str", "strb"):
                acc = 1 if nm.endswith("b") else self.width
                base, off = a[1][1], a[1][2]
                k = regs[base]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{base} is used as a memory key before any write",
                              op.line, op.col, report)
                elif k[0] in ("moved", "freed"):
                    self._dead_key(k, op, report, reg=base)
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=base)
                elif k[0] == "top":
                    pass  # argument key -- the VM re-checks at run-time
                elif k[0] == "key":
                    ro_store = k[2] == "ro" and nm in ("str", "strb")
                    if ro_store and report:
                        self._err("HA-E2002", "write to read-only key",
                                  f"{KeyEvent('', k[1], '', 0).label()} is read-only; "
                                  f"`{nm}` is refused", op.line, op.col,
                                  hint="stores need rw keys; seal only when done writing")
                    elif not ro_store and report:
                        if nm in ("ldr", "ldrb"):
                            rep.loads_proven += 1
                        else:
                            rep.stores_proven += 1
                        rep.events.append(KeyEvent(
                            rite.name, k[1], "read" if nm.startswith("ldr") else "write",
                            op.line))
                    size = self._key_size(rite, k[1])
                    if off[0] == "imm" and report:
                        if off[1] < 0:
                            self._err("HA-E2001", "negative offset",
                                      f"offset {off[1]} pokes below the key's bounds",
                                      op.line, op.col)
                        elif size is not None and off[1] + acc > size:
                            self._err("HA-E2001", "static out-of-bounds access",
                                      f"bytes {off[1]}..{off[1] + acc - 1} exceed "
                                      f"{KeyEvent('', k[1], '', 0).label()} size {size}B",
                                      op.line, op.col,
                                      hint=f"alloc at least #{off[1] + acc} bytes")
                else:  # integer used as base
                    if report:
                        self._err("HA-E1006", "memory access without a key",
                                  f"x{base} holds an integer, not a key; Holy Arm has "
                                  f"no raw pointers", op.line, op.col,
                                  hint=f"`alloc x{base}, #size` first, then load/store through it")
                if off[0] == "reg":
                    self._readable(regs, off, op, report, arith=True)
                if nm in ("str", "strb"):
                    self._readable(regs, a[0], op, report, arith=True)
                else:
                    self._drop_check(regs[a[0][1]], op, report)
                    regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "emit":
                self._readable(regs, a[0], op, report, arith=True)
                i += 1
                continue

            if nm in ("emit.s", "nop"):
                i += 1
                continue

            if nm == "halt":
                self._leak_check(regs, op.line, "halt", report)
                break

            if nm == "revert":
                self._leak_check(regs, op.line, "revert", report)
                break

            if nm == "ret":
                self._leak_check(regs, op.line, "ret", report)
                break

            i += 1

        return regs, False

    # ------------------------------------------------------------------
    def _err(self, code, title, msg, line, col, report=None, hint=None):
        if report is False:
            return
        self.report.errors.append(HolyError(code, title, msg, line, col, hint))

    def _readable(self, regs, src, op, report, arith):
        if src[0] == "imm":
            return
        r = src[1]
        k = regs[r]
        if k is None or k[0] == "maybe":
            if report:
                self._err("HA-E2003", "use of uninitialized register",
                          f"x{r} is read before any write", op.line, op.col)
                self.report.errors[-1].hint = \
                    "write it first, e.g. `mov x" + str(r) + ", #0`"
        elif k[0] in ("moved", "freed"):
            self._dead_key(k, op, report, reg=r)
        elif k[0] == "key" and arith:
            if report:
                self._err("HA-E1001", f"keys cannot enter `{op.name}`",
                          f"x{r} holds a key; keys are capabilities, not numbers",
                          op.line, op.col,
                          hint="read/write THROUGH the key: `ldr x0, [x" + str(r) + "]`")
        elif k[0] == "ambig_key":
            self._ambig(op, report, reg=r)

    def _drop_check(self, old, op, report):
        if old is not None and old[0] == "key":
            if report:
                self._err("HA-E1003", "key overwritten without free",
                          f"{KeyEvent('', old[1], '', 0).label()} is discarded by "
                          f"`{op.name}` without `free`", op.line, op.col,
                          hint="`free` it first, or move it to another register")
        elif old is not None and old[0] == "ambig_key":
            if report:
                self._err("HA-E1005", "ambiguous key state",
                          "x" + str(op.args[0][1]) + " may hold a live key here",
                          op.line, op.col)

    def _dead_key(self, k, op, report, reg=None):
        if not report:
            return
        what = "moved away" if k[0] == "moved" else "freed"
        self._err("HA-E1002", f"use of a {what} key",
                  f"this key was already {what}; dead keys cannot be used",
                  op.line, op.col,
                  hint="every key lives exactly once -- allocate a fresh one")

    def _ambig(self, op, report, reg):
        if report:
            self._err("HA-E1005", "ambiguous key state",
                      f"x{reg} holds a key on one path but not on another",
                      op.line, op.col,
                      hint="make every path agree: free/move the key identically")

    def _leak_check(self, regs, line, where, report):
        if not report:
            return
        for r, k in enumerate(regs):
            is_key = k is not None and k[0] == "key"
            is_ambig = k is not None and k[0] == "ambig_key"
            if not (is_key or is_ambig):
                continue
            if where in ("ret", "rite end") and r in isa.ARG_REGS and is_key:
                continue  # argument keys may be returned in their slots
            if is_key:
                self._err("HA-E1004", "leaked key",
                          f"{KeyEvent('', k[1], '', 0).label()} is still alive at {where} "
                          f"(x{r})", line, None,
                          hint="add `free x" + str(r) + "` first")
            else:
                self._err("HA-E1004", "possibly leaked key",
                          f"a key in x{r} is alive on at least one path reaching {where}",
                          line, None,
                          hint="free the key on every path before leaving the rite")
