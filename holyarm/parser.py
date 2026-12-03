"""Holy Arm parser.

Groups the token stream into rite statements and validates each line
against the ISA table.  Produces a Program:

    Program(mode, rites[ordered], relics[ordered], strings, src_lines)

Operands are normalised tuples:
    ('reg', n) ('imm', v) ('perm', p) ('fmt', f) ('str', i) ('name', s)
    ('label', name) ('rite', name) ('mem', key_reg, ('imm', v)|('reg', n))
"""

from __future__ import annotations

import os

from . import isa
from . import loader
from .errors import (
    HolyError,
    bad_operands,
    syntax_error,
    unknown_mnemonic,
    unknown_symbol,
)
from .lexer import tokenize
from .isa import OP_CODES


class Op:
    __slots__ = ("name", "args", "line", "col", "index", "code", "tgt")

    def __init__(self, name, args, line, col, index):
        self.name = name
        self.args = args
        self.line = line
        self.col = col
        self.index = index
        self.code = OP_CODES[name]   # filled by the resolve pass
        self.tgt = -1                # resolved branch target (branches only)

    def __repr__(self):  # pragma: no cover
        return f"<{self.name} {self.args} @ {self.line}>"


class Rite:
    __slots__ = ("name", "ops", "line", "labels")

    def __init__(self, name, line):
        self.name = name
        self.ops = []
        self.line = line
        self.labels = {}

    def label_index(self, name):
        return self.labels.get(name)


class Program:
    __slots__ = ("mode", "rites", "order", "relics", "relic_order",
                 "strings", "src_lines", "src", "raw", "consts", "embeds",
                 "embed_paths", "path")

    def __init__(self, src):
        self.mode = ".64"
        self.raw = False                 # .raw: the guard is switched off
        self.consts = {}                 # .const NAME -> int value
        self.embeds = []                 # bytes blobs for `embed`
        self.embed_paths = []            # original file paths (for .incbin)
        self.path = None                 # source file path (for embed lookup)
        self.rites = {}
        self.order = []
        self.relics = {}              # name -> ("word"|"byte", init)
        self.relic_order = []
        self.strings = []
        self.src_lines = src.splitlines()
        self.src = src

    def rite(self, name):
        return self.rites.get(name)

    @property
    def main(self):
        return self.rites.get("main")


def _parse_mem(toks, pos, line):
    """Parse `[xk]`, `[xk, #off]`, `[xk, #NAME]` or `[xk, xr]` from pos."""
    col = toks[pos][3]
    if pos >= len(toks) or toks[pos][0] != "lbrack":
        raise bad_operands("memory operand must start with '['", line, col)
    pos += 1
    if pos >= len(toks) or toks[pos][0] != "reg":
        raise bad_operands("memory operand base must be a register holding a key", line, col)
    base = toks[pos][1]
    pos += 1
    off = ("imm", 0)
    if pos < len(toks) and toks[pos][0] == "comma":
        pos += 1
        if pos >= len(toks):
            raise bad_operands("dangling ',' in memory operand", line, col)
        t = toks[pos]
        if t[0] == "imm":
            off = ("imm", t[1])
        elif t[0] == "reg":
            off = ("reg", t[1])
        elif t[0] == "cst":
            off = ("cst", t[1])
        else:
            raise bad_operands("offset must be #imm, #NAME or a register", line, t[3])
        pos += 1
    if pos >= len(toks) or toks[pos][0] != "rbrack":
        raise bad_operands("memory operand must end with ']'", line, col)
    return ("mem", base, off), pos + 1


def _check_reserved(reg, line, col):
    if reg in isa.RESERVED:
        role = isa.RESERVED[reg]
        raise bad_operands(
            f"register x{reg} is reserved ({role})", line, col,
            hint=f"x13 sp / x14 lr / x15 scratch are managed by the machine",
        )


def parse(src: str, path: str | None = None) -> Program:
    src = loader.preprocess(src)
    toks = tokenize(src)
    prog = Program(src)
    prog.path = path

    # group into lines
    lines = []
    cur = []
    for t in toks:
        if t[0] == "nl":
            if cur:
                lines.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        lines.append(cur)

    current_rite = None
    mode_seen = False
    pending_label = None  # (name, line, col) awaiting ops in current rite

    def attach_label(name, line, col):
        nonlocal pending_label
        if current_rite is None:
            raise syntax_error(
                f"label `{name}:` is outside any rite", line, col,
                hint="open a rite first: `rite my_rite:`",
            )
        if name in current_rite.labels or any(l and l[0] == name for l in [pending_label]):
            raise syntax_error(f"duplicate label `{name}`", line, col)
        if name in ("main",) and current_rite.name != "main":
            raise syntax_error("label `main` may only exist inside rite main", line, col)
        pending_label = (name, line, col)

    for toks_l in lines:
        head_kind, head_val, line, col = toks_l[0]

        # mode directive
        if head_kind == "mode":
            if mode_seen or current_rite is not None or prog.order:
                raise syntax_error(
                    f"width directive {head_val} must appear before any rite", line, col)
            prog.mode = head_val
            mode_seen = True
            continue

        # .raw -- switch the guard off for this whole file
        if head_kind == "directive" and head_val == ".raw":
            if current_rite is not None:
                raise syntax_error(
                    ".raw must appear before any rite", line, col)
            if prog.raw:
                raise syntax_error("duplicate .raw directive", line, col)
            prog.raw = True
            continue

        # .const NAME, #value -- a named constant usable as #NAME anywhere
        if head_kind == "directive" and head_val == ".const":
            if current_rite is not None:
                raise syntax_error(
                    ".const must appear at top level, outside rites", line, col)
            if (len(toks_l) != 4 or toks_l[1][0] != "ident"
                    or toks_l[2][0] != "comma"
                    or toks_l[3][0] != "imm"):
                raise syntax_error(
                    ".const declaration is `.const <NAME>, #<value>`", line, col,
                    hint="example: .const UART, #0x20000000")
            cname = toks_l[1][1]
            if cname in prog.consts:
                raise syntax_error(f"duplicate const `{cname}`", line, toks_l[1][3])
            prog.consts[cname] = toks_l[3][1]
            continue

        if head_kind != "ident":
            raise syntax_error(f"unexpected {head_kind} token", line, col)

        # rite header:  rite <name>:
        if head_val == "rite":
            if len(toks_l) != 3 or toks_l[2][0] != "colon":
                raise syntax_error("rite header is `rite <name>:`", line, col)
            if toks_l[1][0] != "ident":
                raise syntax_error("rite name must be an identifier", line, toks_l[1][3])
            rname = toks_l[1][1]
            if rname in prog.rites:
                raise syntax_error(f"duplicate rite `{rname}`", line, toks_l[1][3])
            if rname.startswith("relic_"):
                raise syntax_error(
                    f"rite names may not start with `relic_`", line, toks_l[1][3],
                    hint="that prefix is reserved for relic symbols in hardware builds")
            current_rite = Rite(rname, line)
            prog.rites[rname] = current_rite
            prog.order.append(rname)
            pending_label = None
            continue

        # relic declaration -- a top-level declaration line, legal before,
        # between and after rites (stdlib modules append their relics late):
        #   relic <name>: word #<init>   |   relic <name>: byte #<init>
        if head_val == "relic":
            if (len(toks_l) != 5 or toks_l[1][0] != "ident"
                    or toks_l[2][0] != "colon"
                    or toks_l[3][0] != "ident"
                    or toks_l[4][0] != "imm"):
                raise syntax_error(
                    "relic declaration is `relic <name>: word|byte #<init>`", line, col)
            nname = toks_l[1][1]
            kind = toks_l[3][1]
            if kind not in isa.RELIC_KINDS:
                raise syntax_error(
                    f"relic kind must be word or byte (got `{kind}`)",
                    line, toks_l[3][3])
            if nname in prog.relics:
                raise syntax_error(f"duplicate relic `{nname}`", line, toks_l[1][3])
            if len(prog.relics) >= isa.MAX_RELICS:
                raise syntax_error(
                    f"too many relics (max {isa.MAX_RELICS})", line, col)
            prog.relics[nname] = (kind, toks_l[4][1])
            prog.relic_order.append(nname)
            continue

        # plain label:  <name>:
        if len(toks_l) >= 2 and toks_l[1][0] == "colon" and head_val not in isa.OPS:
            attach_label(head_val, line, col)
            toks_l = toks_l[2:]
            if not toks_l:
                continue
            head_kind, head_val, line, col = toks_l[0]
            if head_kind == "directive":
                raise syntax_error(
                    f"{head_val} must appear at top level, outside rites",
                    line, col)
            if head_kind != "ident":
                raise syntax_error("expected mnemonic after label", line, col)

        # statement must belong to a rite
        if current_rite is None:
            raise syntax_error(
                f"`{head_val}` is outside any rite", line, col,
                hint="Holy Arm code lives inside rites -- open one: `rite main:`",
            )

        # resolve pending label before this op
        if pending_label is not None:
            lname = pending_label[0]
            if lname in current_rite.labels:
                raise syntax_error(f"duplicate label `{lname}`", pending_label[1], pending_label[2])
            current_rite.labels[lname] = len(current_rite.ops)
            pending_label = None

        _parse_statement(prog, current_rite, toks_l, head_val, line, col)

    if pending_label is not None and current_rite is not None:
        # trailing label is legal; it points at rite end
        current_rite.labels[pending_label[0]] = len(current_rite.ops)

    # resolve labels / rite targets
    for rname in prog.order:
        rite = prog.rites[rname]
        for op in rite.ops:
            info = isa.OPS[op.name]
            kinds = [a[0] for a in op.args]
            for sig in info.sig:
                if len(sig) != len(op.args):
                    continue
                ok = True
                for want, got in zip(sig, kinds):
                    mapped = {"r": "reg", "i": "imm", "ri": None, "m": "mem",
                              "L": "label", "R": "rite", "p": "perm", "f": "fmt",
                              "s": "str", "N": "name", "S": "spec"}
                    if mapped.get(want, want) is None:
                        continue
                    if want == "ri":
                        if got not in ("reg", "imm"):
                            ok = False
                            break
                        continue
                    if got != mapped[want]:
                        ok = False
                        break
                if ok:
                    break
            else:
                continue  # operand shapes were checked at parse time
            if kinds and kinds[0] == "label":
                lname = op.args[0][1]
                if rite.label_index(lname) is None:
                    raise unknown_symbol(
                        f"label `{lname}` is not defined in rite `{rname}`", op.line, op.col)
            if kinds and kinds[0] == "rite":
                if op.args[0][1] not in prog.rites:
                    raise unknown_symbol(
                        f"rite `{op.args[0][1]}` is not defined", op.line, op.col)
            for ai, kind in enumerate(kinds):
                if kind == "name" and op.args[ai][1] not in prog.relics:
                    raise unknown_symbol(
                        f"relic `{op.args[ai][1]}` is not declared",
                        op.line, op.col,
                        hint="declare it at top level: `relic {0}: word #0`"
                             .format(op.args[ai][1]))

    # ---- resolve #NAME constants everywhere (forward refs allowed) ------
    def _resolve_arg(a):
        if a[0] == "cst":
            if a[1] not in prog.consts:
                raise unknown_symbol(
                    f"const `{a[1]}` is not defined",
                    op.line, op.col,
                    hint="declare it at top level: `.const {0}, #42`".format(a[1]))
            return ("imm", prog.consts[a[1]])
        if a[0] == "mem":
            base, off = a[1], a[2]
            if off[0] == "cst":
                if off[1] not in prog.consts:
                    raise unknown_symbol(
                        f"const `{off[1]}` is not defined", op.line, op.col)
                return ("mem", base, ("imm", prog.consts[off[1]]))
        return a

    for rname in prog.order:
        rite = prog.rites[rname]
        for op in rite.ops:
            op.args = tuple(_resolve_arg(a) for a in op.args)

    # ---- precompute per-op machine data: opcode int + resolved targets --
    for rname in prog.order:
        rite = prog.rites[rname]
        for op in rite.ops:
            op.code = OP_CODES[op.name]
            if op.name == "b" or op.name.startswith("b."):
                op.tgt = rite.labels[op.args[0][1]]
            elif op.name in ("cbz", "cbnz"):
                op.tgt = rite.labels[op.args[1][1]]

    return prog


def _parse_statement(prog, rite, toks, mnem, line, col):
    if mnem not in isa.OPS:
        raise unknown_mnemonic(mnem, line, col)
    info = isa.OPS[mnem]

    # split operand tokens by commas (respect memory brackets)
    operands = []
    buf = []
    depth = 0
    for t in toks[1:]:
        if t[0] == "lbrack":
            depth += 1
        elif t[0] == "rbrack":
            depth -= 1
        if t[0] == "comma" and depth == 0:
            operands.append(buf)
            buf = []
        else:
            buf.append(t)
    if buf:
        operands.append(buf)

    sigs = info.sig
    matched = None
    for sig in sigs:
        if len(sig) == len(operands):
            matched = sig
            break
    if matched is None:
        want = " or ".join(", ".join(s) for s in sigs)
        got = ", ".join(
            "mem" if t and t[0] == "lbrack" else
            ("imm" if t and t[0] == "imm" else
             ("reg" if t and t[0] == "reg" else
              ("str" if t and t[0] == "str" else "ident")))
            for t in operands
        ) if operands else "(none)"
        raise bad_operands(
            f"`{mnem}` expects {want}; got {got}", line, col,
            hint=f"{mnem}: {info.desc}",
        )

    args = []
    for idx, sig_kind in enumerate(matched):
        toks_o = operands[idx]
        k0, v0, l0, c0 = toks_o[0]
        if sig_kind != "m" and len(toks_o) > 1:
            raise bad_operands(
                "unexpected extra tokens after operand", l0, c0,
                hint="one operand per position, comma-separated")
        if sig_kind == "r":
            if k0 != "reg":
                raise bad_operands("expected a register", l0, c0)
            _check_reserved(v0, l0, c0)
            args.append(("reg", v0))
        elif sig_kind == "i" or sig_kind == "ri":
            if sig_kind == "ri" and k0 == "reg":
                _check_reserved(v0, l0, c0)
                args.append(("reg", v0))
                continue
            if sig_kind == "ri" and k0 == "cst":
                args.append(("cst", v0))
                continue
            if k0 == "cst":
                args.append(("cst", v0))
                continue
            if k0 != "imm":
                raise bad_operands("expected an immediate (#n or #NAME)", l0, c0)
            args.append(("imm", v0))
        elif sig_kind == "m":
            mem, _ = _parse_mem(toks_o, 0, l0)
            _check_reserved(mem[1], l0, c0)
            if mem[2][0] == "reg":
                _check_reserved(mem[2][1], l0, c0)
            args.append(mem)
        elif sig_kind == "L":
            if k0 != "ident":
                raise bad_operands("expected a label name", l0, c0)
            args.append(("label", v0))
        elif sig_kind == "R":
            if k0 != "ident":
                raise bad_operands("expected a rite name", l0, c0)
            args.append(("rite", v0))
        elif sig_kind == "p":
            if k0 != "ident" or v0 not in isa.PERMS:
                raise bad_operands(
                    f"expected a permission set ({' | '.join(isa.PERMS)})", l0, c0)
            args.append(("perm", v0))
        elif sig_kind == "f":
            if k0 != "ident" or v0 not in isa.FMTS:
                raise bad_operands(
                    f"expected a format ({' | '.join(isa.FMTS)})", l0, c0)
            args.append(("fmt", v0))
        elif sig_kind == "s":
            if k0 != "str":
                raise bad_operands("expected a string literal", l0, c0)
            if mnem == "embed":
                # the string is a file path, loaded NOW into the program
                path = v0
                search = []
                if prog.path:
                    search.append(os.path.dirname(os.path.abspath(prog.path)))
                search.append(os.getcwd())
                blob = None
                for d in search:
                    p = os.path.join(d, path)
                    if os.path.isfile(p):
                        with open(p, "rb") as fh:
                            blob = fh.read()
                        break
                if blob is None:
                    raise bad_operands(
                        f"embed: file `{path}` not found", l0, c0,
                        hint="the path is resolved next to the program file")
                if len(blob) > (1 << 20):
                    raise bad_operands(
                        f"embed: `{path}` is larger than 1 MiB", l0, c0)
                prog.embeds.append(blob)
                prog.embed_paths.append(path)
                args.append(("embed", len(prog.embeds) - 1))
                continue
            if v0 not in prog.strings:
                prog.strings.append(v0)
            args.append(("str", prog.strings.index(v0)))
        elif sig_kind == "S":
            if k0 != "ident" or v0 not in isa.SPECIALS:
                raise bad_operands(
                    f"expected a special register ({' | '.join(isa.SPECIALS)})",
                    l0, c0)
            args.append(("spec", v0))
        elif sig_kind == "N":
            if k0 != "ident":
                raise bad_operands("expected a relic name", l0, c0)
            args.append(("name", v0))

    # per-op immediate sanity
    if mnem in ("lsl", "lsr", "asr") and args[2][0] == "imm":
        w = isa.width_bits(prog.mode)
        if not (0 <= args[2][1] < w):
            raise bad_operands(
                f"shift amount must be 0..{w - 1} in {prog.mode}", line, col)
    if mnem == "alloc":
        size = args[1][1]
        if not (1 <= size <= (1 << 24)):
            raise bad_operands("alloc size must be 1..16777216 bytes", line, col)
    if mnem == "carve":
        regs_c = {args[0][1], args[1][1], args[2][1]}
        if len(regs_c) != 3:
            raise bad_operands(
                "carve needs three DISTINCT registers (source, low, high)",
                line, col,
                hint="the source dies; the two halves must land elsewhere")
    if args and args[0][0] == "imm":
        raise bad_operands("destination operand cannot be an immediate", line, col)

    op = Op(mnem, tuple(args), line, col, len(rite.ops))
    rite.ops.append(op)
