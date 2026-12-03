"""The Witness -- Holy Arm's built-in static proof engine.

Before any program runs, the Witness proves -- or refuses -- the program
against six laws:

  L1  KEY DISCIPLINE     keys never copy, never alias, never leak
  L2  BOUNDED MEMORY     every static access is provably inside its key
  L3  TOTAL INIT         no register is read before it is written
  L4  KEY PURITY         keys are never used as integers
  L5  LEND DISCIPLINE    a borrow is taken back before the owner moves,
                          frees, seals, retires or crosses a boundary
  L6  CLEAN EXITS        ret/halt leak nothing; panic/revert need no
                          cleanup at all -- rollback IS the cleanup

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
#   ("frozen", kid)     owner register: the key exists but is lent out
#   ("borrow", kid, perm) a borrow of a live key (non-owning)
#   ("moved", kid)      key moved away -- reading it is a bug
#   ("freed", kid)      key consumed / borrow taken -- reading it is a bug
#   ("ambig_key",)      join of disagreeing key paths
#   ("maybe",)          maybe-uninitialized

UN = None
INT = ("int",)
COND_BRANCHES = ("b", "b.eq", "b.ne", "b.lt", "b.le", "b.gt", "b.ge",
                 "b.hs", "b.lo", "b.hi", "b.ls", "cbz", "cbnz")
TERMINALS = ("ret", "halt", "revert", "panic")
ARITH_3OP = ("add", "sub", "mul", "div", "mod", "and", "orr", "eor",
             "lsl", "lsr", "asr", "sdiv", "smod", "mulh")
ARITH_2OP = ("not", "neg")
LIVE_KEY_STATES = ("key", "ambig_key", "frozen", "borrow")
DEAD_KEY_STATES = ("moved", "freed")


def _keyish(s):
    return s is not None and s[0] in ("key", "moved", "freed", "ambig_key",
                                      "frozen", "borrow")


def _join(a, b):
    if a == b:
        return a
    ka, kb = _keyish(a), _keyish(b)
    if ka or kb:
        a_live = ka and a[0] in LIVE_KEY_STATES
        b_live = kb and b[0] in LIVE_KEY_STATES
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
        if isinstance(self.kid, tuple) and self.kid and self.kid[0] in ("a", "c"):
            return f"key#{self.kid[2]}{'lo' if self.kid[0] == 'c' and self.kid[3] == 'lo' else ''}"
        return "key#arg"


class WitnessReport:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.events = []
        self.loads_proven = 0
        self.stores_proven = 0
        self.keys_tracked = 0
        self.lends_tracked = 0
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
                f"{self.keys_tracked} key(s) tracked, "
                f"{self.lends_tracked} lend(s) checked{w}"
            )
        )


class Witness:
    def __init__(self, program):
        self.prog = program
        self.report = WitnessReport()
        self.width = isa.width_bytes(program.mode)
        self.sizes = {}            # carve kid -> static size (may be None)

    # ------------------------------------------------------------------
    def analyze(self) -> WitnessReport:
        for rname in self.prog.order:
            self._analyze_rite(self.prog.rites[rname])
        return self.report

    # ------------------------------------------------------------------
    def _key_size(self, rite, kid):
        if isinstance(kid, tuple) and kid and kid[0] == "c":
            return self.sizes.get(kid)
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
            if op.name == "br":
                return []            # dynamic target: analysis stops here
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
            if op.name in TERMINALS or op.name == "br":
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
                    elif k is not None and k[0] == "borrow":
                        regs[src[1]] = ("freed", k[1])
                        new = ("borrow", k[1], k[2])
                    elif k is not None and k[0] == "frozen":
                        self._err("HA-E1010", "illegal move of a lent key",
                                  f"x{src[1]} is frozen (a borrow is outstanding); "
                                  f"take the borrow back before moving the key",
                                  op.line, op.col, report,
                                  hint="`take xb, xk` restores the owner")
                        new = k
                    else:
                        new = k
                self._drop_check(regs[dst], op, report)
                regs[dst] = new
                i += 1
                continue

            if nm in ARITH_3OP or nm == "cmp":
                self._readable(regs, a[1], op, report, arith=True)
                if len(a) > 2:
                    self._readable(regs, a[2], op, report, arith=True)
                if nm != "cmp":
                    self._drop_check(regs[a[0][1]], op, report)
                    regs[a[0][1]] = INT
                i += 1
                continue

            if nm in ARITH_2OP:
                self._readable(regs, a[1], op, report, arith=True)
                self._drop_check(regs[a[0][1]], op, report)
                regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "b":
                break

            if nm == "br":
                # computed jump: the target is known only at run-time, so
                # the static proof stops here; the VM takes over
                self._readable(regs, a[0], op, report, arith=True)
                break

            if nm in COND_BRANCHES and nm.startswith("b."):
                break

            if nm in ("cbz", "cbnz"):
                self._readable(regs, a[0], op, report, arith=True)
                break

            if nm in ("bl", "blr", "tail"):
                if nm == "tail":
                    # the frame dissolves: NOTHING key-ish may survive in
                    # x4-x11, and lends must not cross a tail-call
                    for r in range(4, 12):
                        k = regs[r]
                        if k is not None and k[0] in ("key", "ambig_key"):
                            self._err("HA-E1003", "key dropped",
                                      f"x{r} holds {KeyEvent('', k[1], '', 0).label()} "
                                      f"but `tail` dissolves the frame; "
                                      f"only x0-x3 survive",
                                      op.line, op.col, report,
                                      hint="pass keys through x0-x3")
                        elif k is not None and k[0] in ("frozen", "borrow"):
                            self._err("HA-E1010", "lend crossed a tail-call",
                                      f"a lend/borrow in x{r} would be lost: "
                                      f"`tail` dissolves the frame",
                                      op.line, op.col, report,
                                      hint="take borrows back before tail-calling")
                        elif k is not None and k[0] != "maybe":
                            regs[r] = UN
                # argument slots are handed to the callee
                for r in isa.ARG_REGS:
                    k = regs[r]
                    if k is not None and k[0] == "key":
                        if report:
                            rep.events.append(KeyEvent(
                                rite.name, k[1], "passed to callee", op.line))
                        regs[r] = ("top",)
                    elif k is not None and k[0] in ("borrow", "frozen"):
                        self._err("HA-E1010", "lend crossed a call",
                                  f"a borrow/lend in x{r} may not cross `{nm}`",
                                  op.line, op.col, report,
                                  hint="take the borrow back first")
                    else:
                        regs[r] = ("top",)
                # x12 is a plain clobber
                k = regs[12]
                if k is not None and k[0] == "key":
                    self._err("HA-E1003", "key dropped",
                              f"x12 holds {KeyEvent('', k[1], '', 0).label()} "
                              f"but `{nm}` clobbers x12; the key would be lost",
                              op.line, op.col, report,
                              hint="keys travel only in x0-x3")
                elif k is not None and k[0] in ("frozen", "borrow"):
                    self._err("HA-E1010", "lend crossed a call",
                              f"a borrow/lend in x12 may not cross `{nm}`",
                              op.line, op.col, report)
                regs[12] = UN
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

            if nm == "carve":
                src, lo_r, hi_r = a[0][1], a[1][1], a[2][1]
                k = regs[src]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{src} is carved before any write", op.line, op.col, report)
                elif k[0] in DEAD_KEY_STATES:
                    self._dead_key(k, op, report, reg=src)
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=src)
                elif k[0] == "key":
                    kid = k[1]
                    size = self._key_size(rite, kid)
                    lo_kid = ("c", rite.name, op.index, "lo")
                    hi_kid = ("c", rite.name, op.index, "hi")
                    if size is not None:
                        half = size // 2
                        self.sizes[lo_kid] = half
                        self.sizes[hi_kid] = size - half
                    self._drop_check(regs[lo_r], op, report)
                    self._drop_check(regs[hi_r], op, report)
                    regs[src] = ("moved", kid)
                    regs[lo_r] = ("key", lo_kid, k[2])
                    regs[hi_r] = ("key", hi_kid, k[2])
                    if report:
                        rep.events.append(KeyEvent(
                            rite.name, kid, f"carved -> lo/hi", op.line))
                        rep.keys_tracked += 2
                else:  # top: dynamic
                    self._drop_check(regs[lo_r], op, report)
                    self._drop_check(regs[hi_r], op, report)
                    regs[lo_r] = ("top",)
                    regs[hi_r] = ("top",)
                i += 1
                continue

            if nm == "lend":
                src, dst = a[0][1], a[1][1]
                k = regs[src]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{src} is lent before any write", op.line, op.col, report)
                elif k[0] in DEAD_KEY_STATES:
                    self._dead_key(k, op, report, reg=src)
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=src)
                elif k[0] == "frozen":
                    self._err("HA-E1010", "double lend",
                              f"x{src} is already lent out", op.line, op.col, report,
                              hint="take the borrow back before lending again")
                elif k[0] == "borrow":
                    self._err("HA-E1010", "lending a borrow",
                              f"x{src} is itself a borrow; borrows cannot be re-lent",
                              op.line, op.col, report)
                elif k[0] == "key":
                    self._drop_check(regs[dst], op, report)
                    regs[src] = ("frozen", k[1])
                    regs[dst] = ("borrow", k[1], k[2])
                    if report:
                        rep.events.append(KeyEvent(rite.name, k[1], "lent", op.line))
                        rep.lends_tracked += 1
                else:  # top
                    self._drop_check(regs[dst], op, report)
                    regs[src] = ("top",)
                    regs[dst] = ("top",)
                i += 1
                continue

            if nm == "take":
                b_r, f_r = a[0][1], a[1][1]
                bk = regs[b_r]
                fk = regs[f_r]
                if bk is None or bk[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{b_r} is taken before any write", op.line, op.col, report)
                elif bk[0] in DEAD_KEY_STATES:
                    self._dead_key(bk, op, report, reg=b_r)
                elif bk[0] == "ambig_key":
                    self._ambig(op, report, reg=b_r)
                elif bk[0] == "borrow":
                    if fk is None or fk[0] == "maybe":
                        self._err("HA-E2003", "use of uninitialized register",
                                  f"x{f_r} is used as an owner before any write",
                                  op.line, op.col, report)
                    elif fk[0] in DEAD_KEY_STATES:
                        self._dead_key(fk, op, report, reg=f_r)
                    elif fk[0] == "ambig_key":
                        self._ambig(op, report, reg=f_r)
                    elif fk[0] != "frozen":
                        self._err("HA-E1010", "take needs the frozen owner",
                                  f"x{f_r} does not hold the frozen original "
                                  f"of this borrow", op.line, op.col, report,
                                  hint="`lend xk, xb` freezes the owner in xk")
                    elif fk[1] != bk[1]:
                        self._err("HA-E1010", "mismatched take",
                                  "the borrow and the frozen original belong "
                                  "to different keys", op.line, op.col, report)
                    else:
                        regs[f_r] = ("key", bk[1], bk[2])
                        regs[b_r] = ("freed", bk[1])
                        if report:
                            rep.events.append(KeyEvent(
                                rite.name, bk[1], "taken back", op.line))
                elif bk[0] == "top":
                    regs[f_r] = ("top",)
                    regs[b_r] = ("top",)
                else:  # plain int as the borrow slot
                    self._err("HA-E1010", "take without a borrow",
                              f"x{b_r} holds no borrow", op.line, op.col, report,
                              hint="`take xb, xk` returns a lend to its owner")
                i += 1
                continue

            if nm == "seal":
                k = regs[a[0][1]]
                if k is None or k[0] == "maybe":
                    self._err("HA-E2003", "use of uninitialized register",
                              f"x{a[0][1]} is sealed before any write", op.line, op.col, report)
                elif k[0] in DEAD_KEY_STATES:
                    self._dead_key(k, op, report, reg=a[0][1])
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=a[0][1])
                elif k[0] in ("frozen", "borrow"):
                    self._err("HA-E1010", "seal of a lend",
                              f"x{a[0][1]} holds a lend/borrow; seal applies "
                              f"to keys", op.line, op.col, report,
                              hint="take the borrow back, seal, then lend again")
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
                elif k[0] in DEAD_KEY_STATES:
                    self._dead_key(k, op, report, reg=a[0][1])
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=a[0][1])
                elif k[0] in ("frozen", "borrow"):
                    self._err("HA-E1010", "free of a lend",
                              f"x{a[0][1]} holds a lend/borrow; "
                              f"{'take the borrow back first' if k[0] == 'frozen' else 'borrows are taken back, never freed'}",
                              op.line, op.col, report)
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
                elif k[0] in DEAD_KEY_STATES:
                    self._dead_key(k, op, report, reg=base)
                elif k[0] == "ambig_key":
                    self._ambig(op, report, reg=base)
                elif k[0] == "frozen":
                    self._err("HA-E1010", "access through a lent key",
                              f"x{base} is frozen (lent out); access it "
                              f"through the borrow instead", op.line, op.col, report,
                              hint="use the register holding the borrow")
                elif k[0] == "top":
                    pass  # argument key -- the VM re-checks at run-time
                elif k[0] == "borrow":
                    ro_store = k[2] == "ro" and nm in ("str", "strb")
                    if ro_store and report:
                        self._err("HA-E2002", "write to a read-only borrow",
                                  f"the borrow in x{base} is read-only; "
                                  f"`{nm}` is refused", op.line, op.col,
                                  hint="lend with rw if the callee must write")
                    elif not ro_store and report:
                        if nm in ("ldr", "ldrb"):
                            rep.loads_proven += 1
                        else:
                            rep.stores_proven += 1
                    size = self._key_size(rite, k[1])
                    if off[0] == "imm" and report:
                        self._static_bound(nm, off, acc, size,
                                           KeyEvent('', k[1], '', 0).label(),
                                           op.line, op.col)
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
                        self._static_bound(nm, off, acc, size,
                                           KeyEvent('', k[1], '', 0).label(),
                                           op.line, op.col)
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

            if nm == "push":
                self._readable(regs, a[0], op, report, arith=True)
                i += 1
                continue

            if nm in ("pop", "hear", "mrs"):
                self._drop_check(regs[a[0][1]], op, report)
                regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "msr":
                self._readable(regs, a[1], op, report, arith=True)
                i += 1
                continue

            if nm == "ioin":
                base = a[1][1]
                self._readable(regs, ("reg", base), op, report, arith=True)
                off = a[1][2]
                if off[0] == "reg":
                    self._readable(regs, off, op, report, arith=True)
                self._drop_check(regs[a[0][1]], op, report)
                regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "ioout":
                base = a[0][1]
                self._readable(regs, ("reg", base), op, report, arith=True)
                off = a[0][2]
                if off[0] == "reg":
                    self._readable(regs, off, op, report, arith=True)
                self._readable(regs, a[1], op, report, arith=True)
                i += 1
                continue

            if nm == "embed":
                dst = a[0][1]
                kid = ("e", rite.name, op.index)
                self._drop_check(regs[dst], op, report)
                regs[dst] = ("key", kid, "ro")
                if report:
                    blob = self.prog.embeds[a[1][1]] if a[1][1] < len(self.prog.embeds) else b""
                    rep.events.append(KeyEvent(
                        rite.name, kid, f"embed {len(blob)}B ro", op.line))
                    rep.keys_tracked += 1
                i += 1
                continue

            if nm == "get":
                self._drop_check(regs[a[0][1]], op, report)
                regs[a[0][1]] = INT
                i += 1
                continue

            if nm == "set":
                self._readable(regs, a[0], op, report, arith=True)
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

            if nm in ("revert", "panic"):
                # L6: rollback IS the cleanup -- nothing can leak through
                # a revert or a panic, so no leak proof is needed here.
                break

            if nm == "ret":
                self._leak_check(regs, op.line, "ret", report)
                break

            i += 1

        return regs, False

    # ------------------------------------------------------------------
    def _static_bound(self, nm, off, acc, size, label, line, col):
        if off[1] < 0:
            self._err("HA-E2001", "negative offset",
                      f"offset {off[1]} pokes below the key's bounds", line, col)
        elif size is not None and off[1] + acc > size:
            self._err("HA-E2001", "static out-of-bounds access",
                      f"bytes {off[1]}..{off[1] + acc - 1} exceed "
                      f"{label} size {size}B", line, col,
                      hint=f"alloc at least #{off[1] + acc} bytes")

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
        elif k[0] in DEAD_KEY_STATES:
            self._dead_key(k, op, report, reg=r)
        elif k[0] == "key" and arith:
            if report:
                self._err("HA-E1001", f"keys cannot enter `{op.name}`",
                          f"x{r} holds a key; keys are capabilities, not numbers",
                          op.line, op.col,
                          hint="read/write THROUGH the key: `ldr x0, [x" + str(r) + "]`")
        elif k[0] in ("frozen", "borrow") and arith:
            if report:
                self._err("HA-E1010", f"lends cannot enter `{op.name}`",
                          f"x{r} holds {'a frozen owner' if k[0] == 'frozen' else 'a borrow'}; "
                          f"it is a capability, not a number", op.line, op.col,
                          hint="read/write THROUGH the key or borrow")
        elif k[0] == "ambig_key":
            self._ambig(op, report, reg=r)

    def _drop_check(self, old, op, report):
        if old is None:
            return
        if old[0] == "key":
            if report:
                self._err("HA-E1003", "key overwritten without free",
                          f"{KeyEvent('', old[1], '', 0).label()} is discarded by "
                          f"`{op.name}` without `free`", op.line, op.col,
                          hint="`free` it first, or move it to another register")
        elif old[0] == "borrow":
            if report:
                self._err("HA-E1010", "borrow discarded without take",
                          f"`{op.name}` would drop the borrow in "
                          f"x{op.args[0][1] if op.args else 0}",
                          op.line, op.col,
                          hint="`take xb, xk` returns the lend to its owner")
        elif old[0] == "frozen":
            if report:
                self._err("HA-E1010", "lent key discarded",
                          f"`{op.name}` would drop a frozen owner "
                          f"(its borrow would leak)", op.line, op.col,
                          hint="take the borrow back first")
        elif old[0] == "ambig_key":
            if report:
                self._err("HA-E1005", "ambiguous key state",
                          "x" + str(op.args[0][1]) + " may hold a live key here",
                          op.line, op.col)

    def _dead_key(self, k, op, report, reg=None):
        if not report:
            return
        what = {"moved": "moved away", "freed": "freed or taken"}[k[0]]
        self._err("HA-E1002", f"use of a {what} value",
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
            if k is None:
                continue
            state = k[0]
            if state == "key":
                if where in ("ret", "rite end") and r in isa.ARG_REGS:
                    continue  # argument keys may be returned in their slots
                self._err("HA-E1004", "leaked key",
                          f"{KeyEvent('', k[1], '', 0).label()} is still alive at {where} "
                          f"(x{r})", line, None,
                          hint="add `free x" + str(r) + "` first")
            elif state == "ambig_key":
                self._err("HA-E1004", "possibly leaked key",
                          f"a key in x{r} is alive on at least one path reaching {where}",
                          line, None,
                          hint="free the key on every path before leaving the rite")
            elif state == "frozen":
                self._err("HA-E1010", "outstanding lend at exit",
                          f"the key in x{r} is still lent out at {where}",
                          line, None,
                          hint="take the borrow back, then free the key")
            elif state == "borrow":
                self._err("HA-E1010", "borrow outstanding at exit",
                          f"the borrow in x{r} was never taken back ({where})",
                          line, None,
                          hint="`take xb, xk` returns the lend to its owner")
