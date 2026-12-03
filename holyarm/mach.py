"""Holy Arm native backend (v0.3 "Solo").

Turns the toolchain's own assembly output into real ARM machine code
and links it into a standalone ELF executable -- in PURE PYTHON.
No assembler, no linker, no C compiler, no libc, no external tools:

    ha build --elf prog.ha -o prog      # a runnable ARM binary

The pipeline is:

    .ha source -> emit_arm text (.s) -> assemble() -> ELF image

The emitter's text is the single source of truth, so `--emit` and
`--elf` can never drift apart, and the machine code is validated by
the built-in A64/A32 subset simulators (`ha elfrun`) plus capstone
disassembly in the test suite.
"""

from __future__ import annotations

import os
import re
import struct

from .errors import HolyError
from .rt import ARENA_SIZE

# ---------------------------------------------------------------------------
# tiny tokenizer for GNU-as style lines
# ---------------------------------------------------------------------------

_A64_COND = {"eq": 0, "ne": 1, "lt": 10, "le": 11, "gt": 12, "ge": 13,
             "hs": 2, "cs": 2, "lo": 3, "cc": 3, "mi": 4, "pl": 5,
             "vs": 6, "vc": 7, "hi": 8, "ls": 9}
_A32_COND = {"eq": 0, "ne": 1, "hs": 2, "cs": 2, "lo": 3, "cc": 3, "mi": 4,
             "pl": 5, "vs": 6, "vc": 7, "hi": 8, "ls": 9, "ge": 10,
             "lt": 11, "gt": 12, "le": 13, "al": 14}

_A32_OP = {"and": 0, "eor": 1, "sub": 2, "rsb": 3, "add": 4, "adc": 5,
           "bic": 14, "orr": 12, "mov": 13, "mvn": 15, "cmp": 10, "cmn": 11}


class AsmError(HolyError):
    pass


def _split_ops(s):
    """Split an operand string on top-level commas (brackets and braces)."""
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _imm(s):
    s = s.strip().lstrip("#")
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    v = int(s, 0)
    return -v if neg else v


class Image:
    """An assembled section: words, data bytes, labels, relocations."""

    def __init__(self):
        self.items = []            # ("w", word) | ("data", bytes) | relocs
        self.labels = {}           # name -> item index
        self.num_labels = {}       # digit -> [item indexes]
        self.relocs = []           # (item_index, kind, arg...)
        self.sym_refs = set()

    def pc_items(self):
        return len(self.items)

    def label(self, name):
        self.labels[name] = len(self.items)

    def word(self, w):
        self.items.append(("w", w & 0xFFFFFFFF))

    def data(self, b):
        self.items.append(("data", bytes(b)))


# ---------------------------------------------------------------------------
# the assembler
# ---------------------------------------------------------------------------

_TEXT_DIRECTIVES = {".text", ".data", ".rodata", ".section", ".global",
                    ".arch", ".syntax", ".arm", ".balign", ".type", ".size",
                    ".local"}


def assemble(text: str, dialect: str, basedir: str = ".") -> Image:
    """Assemble the subset of GNU-as source the Holy Arm emitter produces.
    dialect: "a64" or "a32"."""
    img = Image()
    numeric_labels = {}          # local numeric labels -> item index
    # first pass over lines: strip comments, handle directives
    raw_lines = []
    for lineno, line in enumerate(text.splitlines(), 1):
        s = line
        # strip comments
        for marker in ("//", "@", ";"):
            if marker in s:
                pos = s.index(marker)
                # keep :lo12: (contains no comment markers) -- only strip
                # when the marker starts a comment (not inside a symbol)
                if marker != ";":
                    s = s[:pos]
                else:
                    s = s[:pos]
        s = s.strip()
        if not s:
            continue
        raw_lines.append((lineno, s))

    i = 0
    n = len(raw_lines)
    pending_labels = []

    def apply_labels():
        while pending_labels:
            nm = pending_labels.pop()
            if nm.isdigit():
                img.num_labels.setdefault(nm, []).append(img.pc_items())
            else:
                img.label(nm)

    while i < n:
        lineno, s = raw_lines[i]
        i += 1

        # label(s) -- named and numeric (1:, 2: ...)
        while True:
            m = re.match(r"^([A-Za-z_.$][\w.$]*|\d+):", s)
            if not m:
                break
            pending_labels.append(m.group(1))
            s = s[m.end():].strip()
        if not s:
            continue

        # directives
        if s.startswith("."):
            apply_labels()
            parts = s.split(None, 1)
            d = parts[0]
            rest = parts[1] if len(parts) > 1 else ""
            if d in (".text", ".data", ".rodata", ".section"):
                name = rest.strip() if d == ".section" else d[1:]
                img.items.append(("sec", name))
                continue
            if d == ".ltorg":
                img.items.append(("ltorg", None))
                continue
            if d in _TEXT_DIRECTIVES:
                continue
            if d == ".incbin":
                path = rest.strip().strip('"')
                p = os.path.join(basedir, path)
                if not os.path.isfile(p):
                    raise AsmError("HA-E0003", "incbin failed",
                                   f'.incbin "{path}": file not found')
                with open(p, "rb") as fh:
                    img.data(fh.read())
                continue
            if d == ".byte":
                for v in _split_ops(rest):
                    img.data([_imm(v) & 0xFF])
                continue
            if d == ".balign":
                img.items.append(("balign", _imm(rest)))
                continue
            if d == ".skip":
                img.items.append(("zdata", _imm(rest)))
                continue
            if d in (".xword", ".word", ".long"):
                width = 8 if (d == ".xword") else 4
                for v in _split_ops(rest):
                    val = _imm(v)
                    img.data(val.to_bytes(width, "little"))
                continue
            if d == ".asciz":
                m2 = re.match(r'"((?:[^"\\]|\\.)*)"', rest)
                if not m2:
                    raise AsmError("HA-E0003", "bad .asciz", rest)
                body = m2.group(1)
                body = body.replace("\\n", "\n").replace("\\t", "\t") \
                           .replace('\\\"', '"').replace("\\\\", "\\")
                img.data(body.encode("utf-8") + b"\x00")
                continue
            # unknown directive: ignore
            continue

        # instruction
        toks = s.split(None, 1)
        mnem = toks[0]
        ops = _split_ops(toks[1]) if len(toks) > 1 else []
        apply_labels()
        _asm_insn(img, dialect, mnem, ops, s, lineno, numeric_labels)

    apply_labels()
    return img


def _asm_insn(img, dialect, mnem, ops, raw, lineno, numeric_labels):
    def err(msg):
        raise AsmError("HA-E0003", "cannot assemble",
                       f"`{raw}` ({msg})")

    def reg(s):
        s = s.strip()
        if s in ("sp", "xzr", "r13", "wsp"):
            return 31 if dialect == "a64" or s in ("sp", "r13") else 13
        if s == "wzr":
            return 31
        if s == "lr":
            return 30 if dialect == "a64" else 14
        if s == "fp":
            return 11
        if dialect != "a64" and s == "pc":
            return 15
        m = re.match(r"^[wx](\d+)$", s) if dialect == "a64" \
            else re.match(r"^r(\d+)$", s)
        if not m:
            err("not a register: " + s)
        return int(m.group(1))

    def ref_label(name):
        # numeric local labels: 1b / 1f
        m = re.match(r"^(\d+)([bf])$", name)
        if m:
            return ("num", m.group(1), m.group(2))
        return ("name", name)

    def emit_b(kind, label_ref, extra=0):
        img.relocs.append((img.pc_items(), kind, label_ref, extra))
        img.word(0)

    # ------------------------------- A64 ---------------------------------
    if dialect == "a64":
        if mnem == "mov":
            if len(ops) != 2:
                err("mov operands")
            d = reg(ops[0])
            src_is_sp = ops[1].strip() == "sp"
            if ops[1].strip().startswith("#"):
                # mov Xd, #imm -> movz
                v = _imm(ops[1]) & 0xFFFF
                img.word(0xD2800000 | v << 5 | d)
            elif src_is_sp:
                # add Xd, sp, #0
                img.word(0x91000000 | 31 << 5 | d)
            elif d == 31:
                # add sp, Xs, #0
                img.word(0x91000000 | reg(ops[1]) << 5 | 31)
            else:
                img.word(0xAA0003E0 | reg(ops[1]) << 16 | d)
            return
        if mnem in ("movz", "movk", "movn"):
            d = reg(ops[0])
            m = re.match(r"#(\w+)(?:, lsl #(\d+))?", ops[1])
            if not m:
                err("wide-movie immediate")
            v = int(m.group(1), 0)
            sh = int(m.group(2)) if m.group(2) else 0
            if mnem == "movz":
                img.word(0xD2800000 | (sh // 16) << 21 | (v & 0xFFFF) << 5 | d)
            elif mnem == "movk":
                img.word(0xF2800000 | (sh // 16) << 21 | (v & 0xFFFF) << 5 | d)
            else:
                img.word(0x92800000 | (v & 0xFFFF) << 5 | d)
            return
        if mnem in ("add", "sub") and len(ops) == 3:
            d, x, y = reg(ops[0]), reg(ops[1]), ops[2]
            if y.startswith("#"):
                v = _imm(y)
                if v < 0:
                    # add with negative immediate -> sub with positive
                    base = 0xD1000000 if mnem == "add" else 0x91000000
                    img.word(base | (-v) << 10 | x << 5 | d)
                else:
                    base = 0x91000000 if mnem == "add" else 0xD1000000
                    img.word(base | v << 10 | x << 5 | d)
            elif ":lo12:" in y:
                sym = y.split(":lo12:")[1]
                img.relocs.append((img.pc_items(), "lo12", d, sym))
                img.word(0)
            else:
                base = 0x8B000000 if mnem == "add" else 0xCB000000
                img.word(base | reg(y) << 16 | x << 5 | d)
            return
        if mnem in ("udiv", "sdiv", "mul", "umulh", "and", "orr", "eor",
                    "lsl", "lsr", "asr") and len(ops) == 3:
            d, x, y = reg(ops[0]), reg(ops[1]), ops[2]
            if mnem in ("lsl", "lsr", "asr") and y.startswith("#"):
                sh = _imm(y)
                if mnem == "lsl":
                    img.word(0xD3400000 | ((-sh) % 64) << 16 | (63 - sh) << 10
                             | x << 5 | d)
                elif mnem == "lsr":
                    img.word(0xD3400000 | sh << 16 | 63 << 10 | x << 5 | d)
                else:
                    img.word(0x93400000 | sh << 16 | 63 << 10 | x << 5 | d)
                return
            if y.startswith("#"):                  # and/orr with small imm
                err("logical immediate (emitter spills these)")
            const = {
                "udiv": 0x9AC00800, "sdiv": 0x9AC00C00,
                "mul": 0x9B007C00, "umulh": 0x9BC00000,
                "and": 0x8A000000, "orr": 0xAA000000, "eor": 0xCA000000,
                "lsl": 0x9AC02000, "lsr": 0x9AC02400, "asr": 0x9AC02800,
            }[mnem]
            img.word(const | reg(y) << 16 | x << 5 | d)
            return
        if mnem == "msub" and len(ops) == 4:
            d, x, y, ra = (reg(o) for o in ops)
            img.word(0x9B008000 | y << 16 | ra << 10 | x << 5 | d)
            return
        if mnem == "orn" and len(ops) == 3:
            d, x, y = (reg(o) for o in ops)
            img.word(0xAA200000 | y << 16 | x << 5 | d)
            return
        if mnem == "neg" and len(ops) == 2:
            d, x = reg(ops[0]), reg(ops[1])
            img.word(0xCB000000 | x << 16 | 31 << 5 | d)   # sub d, xzr, x
            return
        if mnem == "cmp" and len(ops) == 2:
            x, y = reg(ops[0]), ops[1]
            if y.startswith("#"):
                v = _imm(y)
                if v < 0:
                    img.word(0xB130001F | (-v) << 10 | x << 5)   # cmn
                else:
                    img.word(0xF100001F | v << 10 | x << 5)
            else:
                img.word(0xEB00001F | reg(y) << 16 | x << 5)
            return
        if mnem == "cbz" or mnem == "cbnz":
            r = reg(ops[0])
            emit_b("cbz", ref_label(ops[1]), extra=(r, mnem == "cbz"))
            return
        if mnem == "b":
            emit_b("b", ref_label(ops[0]))
            return
        if mnem.startswith("b.") and len(ops) == 1:
            emit_b("bcond", ref_label(ops[0]), extra=_A64_COND[mnem[2:]])
            return
        if mnem == "bl":
            emit_b("bl", ref_label(ops[0]))
            return
        if mnem == "br":
            img.word(0xD61F0000 | reg(ops[0]) << 5)
            return
        if mnem == "blr":
            img.word(0xD63F0000 | reg(ops[0]) << 5)
            return
        if mnem == "ret":
            img.word(0xD65F03C0)
            return
        if mnem == "svc":
            img.word(0xD4000001)
            return
        if mnem == "nop":
            img.word(0xD503201F)
            return
        if mnem == "adrp":
            d = reg(ops[0])
            sym = ops[1]
            img.relocs.append((img.pc_items(), "adrp", d, sym))
            img.word(0)
            return
        if mnem in ("ldr", "str", "ldrb", "strb", "stur", "ldur",
                    "sturb", "ldurb"):
            rt = reg(ops[0])
            memtxt = ops[1].replace(" ", "").replace(",", ", ")
            m = re.match(r"\[([\w]+)(?:, (#?[\-+0-9xa-fA-F]+|[\wx]+))?\](!?)$",
                         memtxt)
            if not m:
                err("memory operand")
            rn = reg(m.group(1))
            off = m.group(2)
            pre = m.group(3) == "!"
            if off is None:
                img.word({"ldr": 0xF9400000, "str": 0xF9000000,
                          "ldrb": 0x38400000, "strb": 0x38000000}.get(
                              mnem, 0xF9400000) | rn << 5 | rt)
                return
            if off.startswith("#") or off.startswith("-") or off.isdigit() \
                    or off.startswith("0x"):
                v = _imm(off)
                if pre:
                    base = 0xF8000C00 if mnem == "str" else \
                        (0xF8400400 if mnem == "ldr" else err("pre-index"))
                    img.word(base | (v & 0x1FF) << 12 | rn << 5 | rt)
                    return
                if mnem in ("str", "ldr") and v < 0:
                    # unscaled (LDUR/STUR) form used for small negatives
                    opc = 0xF8200000 if mnem == "str" else 0xF8400000
                    img.word(opc | (v & 0x1FF) << 12 | rn << 5 | rt)
                    return
                if mnem in ("str", "ldr"):
                    base = 0xF9000000 if mnem == "str" else 0xF9400000
                    img.word(base | (v // 8) << 10 | rn << 5 | rt)
                else:
                    base = 0x38000000 if mnem == "strb" else 0x38400000
                    img.word(base | v << 10 | rn << 5 | rt)
                return
            # register offset
            rm = reg(off)
            base = {"ldr": 0xF8607800, "str": 0xF8207800,
                    "ldrb": 0x38606800, "strb": 0x38206800}[mnem]
            img.word(base | rm << 16 | rn << 5 | rt)
            return
        if mnem == "stp":
            a, b_, mem = ops[0], ops[1], ops[2]
            mem = mem.replace(" ", "")
            m = re.match(r"\[sp,(#[\-0-9]+|[\-0-9]+)\]!", mem)
            if not m:
                err("stp operand")
            imm = _imm(m.group(1))
            img.word(0xA9800000 | ((imm // 8) & 0x7F) << 15
                     | reg(b_) << 10 | 31 << 5 | reg(a))
            return
        if mnem == "ldp":
            a, b_, mem = ops[0], ops[1], ops[2]
            mem = mem.replace(" ", "")
            m = re.match(r"\[sp\],(#[\-0-9]+|[\-0-9]+)", mem)
            if not m:
                err("ldp operand")
            imm = _imm(m.group(1))
            img.word(0xA8C00000 | ((imm // 8) & 0x7F) << 15
                     | reg(b_) << 10 | 31 << 5 | reg(a))
            return
        err("unknown a64 mnemonic")

    # ------------------------------- A32 ---------------------------------
    cond = 0xE
    m = re.match(r"^([a-z]+)([a-z]{2})$", mnem)
    core = mnem
    if m and m.group(2) in _A32_COND and m.group(1) in (
            "mov", "add", "sub", "rsb", "bic", "orr", "eor", "mvn", "cmp",
            "cmn", "adc", "and", "str", "ldr", "strb", "ldrb", "mul", "b",
            "movw", "movt", "svc", "push", "pop", "bx", "blx", "umull"):
        core = m.group(1)
        cond = _A32_COND[m.group(2)]

    if core == "b" and len(ops) == 1 and cond != 0xE:
        emit_b("bcond32", ref_label(ops[0]), extra=cond)
        return
    if core == "b" and len(ops) == 1:
        emit_b("b32", ref_label(ops[0]))
        return
    if core == "bl" and len(ops) == 1:
        emit_b("bl32", ref_label(ops[0]))
        return
    if core == "bx" and len(ops) == 1:
        img.word(cond << 28 | 0x12FFF10 | reg(ops[0]))
        return
    if core == "blx" and len(ops) == 1:
        img.word(cond << 28 | 0x12FFF30 | reg(ops[0]))
        return
    if core == "svc":
        img.word(cond << 28 | 0x0F000000)
        return
    if core in ("push", "pop") and len(ops) == 1:
        regs = [reg(r) for r in re.findall(r"r\d+|lr|pc", ops[0])]
        mask = 0
        for r in regs:
            mask |= 1 << r
        if core == "push":
            img.word(cond << 28 | 0x092D0000 | mask)
        else:
            img.word(cond << 28 | 0x08BD0000 | mask)
        return
    if core == "movw" and len(ops) == 2:
        img.word(cond << 28 | 0x03000000 | ((_imm(ops[1]) >> 12) & 0xF) << 16
                 | reg(ops[0]) << 12 | (_imm(ops[1]) & 0xFFF))
        return
    if core == "movt" and len(ops) == 2:
        img.word(cond << 28 | 0x03400000 | ((_imm(ops[1]) >> 12) & 0xF) << 16
                 | reg(ops[0]) << 12 | (_imm(ops[1]) & 0xFFF))
        return
    if core in ("ldr", "ldrb", "str", "strb") and len(ops) == 2:
        rt = reg(ops[0])
        if ops[1].startswith("="):
            img.relocs.append((img.pc_items(), "ldr_lit", rt, ops[1][1:]))
            img.word(0)
            return
        m = re.match(r"\[(\w+)(?:, (#[\-0-9xa-fA-F]+|\w+))?\]$",
                     ops[1].replace(" ", ""))
        if not m:
            err("a32 memory operand")
        rn = reg(m.group(1))
        L = 1 if core.startswith("ldr") else 0
        B = 1 if core.endswith("b") else 0
        base = cond << 28 | 1 << 26 | 1 << 24 | L << 20 | B << 22 \
            | rn << 16 | rt << 12
        off = m.group(2)
        if off is None:
            img.word(base)
            return
        if off.startswith("#") or off.lstrip("#").lstrip("-").isdigit() \
                or off.startswith("#0x"):
            v = _imm(off)
            if v < 0:
                img.word(base | ((-v) & 0xFFF))
            else:
                img.word(base | 1 << 23 | (v & 0xFFF))
            return
        # register offset (no shift forms appear in emitted code)
        img.word(base | 1 << 25 | reg(off))
        return
    S = 1 if core in ("cmp", "cmn") else 0
    if core.endswith("s") and core[:-1] in _A32_OP and core not in _A32_OP \
            and core not in ("push",):
        core = core[:-1]
        S = 1

    def _op2(parts):
        """operand-2: ('#imm') | ('rx') | ('rx', 'lsl', n) -> (I, word_bits)"""
        if parts[0].startswith("#"):
            imm8, rot = _a32_imm8(_imm(parts[0]))
            return 1, rot << 8 | imm8
        rm = reg(parts[0])
        if len(parts) == 3:
            sh = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}[parts[1]]
            n = _imm(parts[2].lstrip("#"))
            return 0, rm | sh << 5 | n << 7
        return 0, rm

    if core in _A32_OP and 2 <= len(ops) <= 4:
        op = _A32_OP[core]
        if core in ("mov", "mvn") and len(ops) == 2:
            rd = reg(ops[0])
            I, bits = _op2(ops[1:])
            img.word(cond << 28 | I << 25 | op << 21 | S << 20 | rd << 12
                     | bits)
            return
        if core in ("cmp", "cmn", "tst", "teq") and len(ops) == 2:
            rn = reg(ops[0])
            I, bits = _op2(ops[1:])
            img.word(cond << 28 | I << 25 | op << 21 | S << 20 | rn << 16
                     | bits)
            return
        if len(ops) == 3:
            rd, rn = reg(ops[0]), reg(ops[1])
            parts = ops[2:]
            if core in ("mov", "mvn") and len(parts) == 1 \
                    and re.match(r"^(lsl|lsr|asr|ror) #\d+$", parts[0]):
                # mov rd, rn, shift #n
                sh, n = parts[0].split(" #")
                shn = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}[sh]
                img.word(cond << 28 | op << 21 | S << 20 | rd << 12
                         | rn | shn << 5 | int(n) << 7)
                return
            # merge "rX, lsl #n" split across ops
            if len(parts) == 2 and parts[1] in ("lsl", "lsr", "asr", "ror") \
                    and len(ops) == 4:
                parts = [parts[0], parts[1], ops[3]]
            if len(parts) == 3 and parts[1] in ("lsl", "lsr", "asr", "ror"):
                rm = reg(parts[0])
                sh = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}[parts[1]]
                n = _imm(parts[2].lstrip("#"))
                I, bits = 0, rm | sh << 5 | n << 7
            else:
                I, bits = _op2(parts)
            img.word(cond << 28 | I << 25 | op << 21 | S << 20 | rn << 16
                     | rd << 12 | bits)
            return
        if len(ops) == 5 and ops[3] in ("lsl", "lsr", "asr", "ror") \
                and core not in ("mov", "mvn"):
            # rd, rn, rm, shift, #n
            rd, rn, rm = reg(ops[0]), reg(ops[1]), reg(ops[2])
            sh = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}[ops[3]]
            n = _imm(ops[4].lstrip("#"))
            img.word(cond << 28 | op << 21 | S << 20 | rn << 16 | rd << 12
                     | rm | sh << 5 | n << 7)
            return
        if core in ("mov", "mvn") and len(ops) == 4:
            # mov rd, rm, shift #n
            rd, rm = reg(ops[0]), reg(ops[1])
            sh = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}[ops[2]]
            n = _imm(ops[3].lstrip("#"))
            img.word(cond << 28 | op << 21 | S << 20 | rd << 12
                     | rm | sh << 5 | n << 7)
            return
        if len(ops) == 4:
            rd, rn = reg(ops[0]), reg(ops[1])
            rm = reg(ops[2])
            sh = {"lsl": 0, "lsr": 1, "asr": 2, "ror": 3}.get(ops[3], 0)
            img.word(cond << 28 | op << 21 | S << 20 | rn << 16 | rd << 12
                     | rm | sh << 5)
            return
    if core == "umull" and len(ops) == 4:
        rdlo, rdhi, rn, rm = (reg(o) for o in ops)
        img.word(cond << 28 | 0x00800090 | rdhi << 16 | rdlo << 12 | rm << 8
                 | rn)
        return
    if core == "mul" and len(ops) == 3:
        rd, rm, rs = (reg(o) for o in ops)
        img.word(cond << 28 | 0x00000090 | rd << 16 | rs << 8 | rm)
        return
    err("unknown a32 mnemonic")


def _a32_imm8(v):
    """rotate-immediate encoder; raises if not representable."""
    v &= 0xFFFFFFFF
    if v == 0:
        return (0, 0)
    for rot in range(16):
        s = (rot * 2) % 32
        x = ((v >> s) | (v << (32 - s))) & 0xFFFFFFFF if s else v
        if x <= 0xFF:
            return (x, rot)
    raise AsmError("HA-E0003", "immediate not encodable",
                   f"{v} does not fit the ARM rotate-immediate form")


# ---------------------------------------------------------------------------
# linker: split into segments, place A32 literal pools, resolve relocs, ELF
# ---------------------------------------------------------------------------

def _runs(items):
    """Group items into (section, [indexes]) runs in stream order."""
    runs = []
    cur = ("text", [])
    for idx, it in enumerate(items):
        if it[0] == "sec":
            if cur[1]:
                runs.append(cur)
            name = it[1]
            if name.startswith("."):
                name = name[1:]          # ".rodata" style from .section
            cur = (name if name in ("text", "rodata", "data") else "text", [])
            continue
        if it[0] == "ltorg":
            cur[1].append(idx)           # marker kept for pool placement
            continue
        cur[1].append(idx)
    if cur[1]:
        runs.append(cur)
    return runs


def link(img: Image, dialect: str, base_rx: int, base_rw: int,
         hdr_size: int = 176) -> dict:
    """Assign addresses, place pools (a32), patch relocations.
    Returns {"rx": bytes, "rw_filesz": int, "rw_memsz": int, "entry": addr}."""
    items = img.items

    # ---- literal pools for a32 ldr_lit (before addressing) ---------------
    # pool words ATTACH to the .ltorg items themselves -- no index shifts
    if dialect == "a32":
        lit_relocs = [r for r in img.relocs if r[1] == "ldr_lit"]
        ltorg_idx = [i for i, it in enumerate(items) if it[0] == "ltorg"]
        for r in lit_relocs:
            use_pos, sym = r[0], r[3]
            placed = False
            for lpos in ltorg_idx:
                if lpos >= use_pos:
                    it = items[lpos]
                    syms = it[1] if it[1] else []
                    if sym not in syms:
                        syms.append(sym)
                    items[lpos] = ("ltorg", syms)
                    placed = True
                    break
            if not placed and ltorg_idx:
                lpos = ltorg_idx[-1]
                it = items[lpos]
                syms = it[1] if it[1] else []
                if sym not in syms:
                    syms.append(sym)
                items[lpos] = ("ltorg", syms)

    # ---- run addressing ---------------------------------------------------
    runs = _runs(items)
    rx_cursor = base_rx + hdr_size            # ehdr + phdrs
    rw_cursor = base_rw

    addr = {}                                 # item index -> address
    seg_of = {}                               # item index -> "rx"/"rw"
    pool_syms_final = {}                      # a32 literal words (rx)
    for name, idxs in runs:
        if name == "data":
            rw_cursor = (rw_cursor + 15) & ~15
            for i in idxs:
                addr[i] = rw_cursor
                seg_of[i] = "rw"
                it = items[i]
                if it[0] == "balign":
                    a2 = (rw_cursor + it[1] - 1) & ~(it[1] - 1)
                    rw_cursor = a2
                elif it[0] == "data":
                    rw_cursor += len(it[1])
                elif it[0] == "w":
                    rw_cursor += 4
                elif it[0] == "zdata":
                    rw_cursor += it[1]
        else:                                 # text / rodata live in RX
            rx_cursor = (rx_cursor + 3) & ~3  # words stay 4-aligned
            if name == "rodata":
                rx_cursor = (rx_cursor + 7) & ~7
            for i in idxs:
                it = items[i]
                if it[0] == "ltorg" and it[1]:
                    rx_cursor = (rx_cursor + 3) & ~3
                    for sym in it[1]:
                        pool_syms_final[sym] = rx_cursor
                        rx_cursor += 4
                    continue
                if it[0] == "balign":
                    a2 = (rx_cursor + it[1] - 1) & ~(it[1] - 1)
                    rx_cursor = a2
                    continue
                addr[i] = rx_cursor
                seg_of[i] = "rx"
                if it[0] == "w":
                    rx_cursor += 4
                elif it[0] == "data":
                    rx_cursor += len(it[1])
                # zdata / sec take no file space here


    # ---- labels ------------------------------------------------------------
    label_addr = {}
    for name, idx in img.labels.items():
        if idx not in addr:
            raise AsmError("HA-E0003", "label landed nowhere", name)
        label_addr[name] = addr[idx]
    img.label_addr = label_addr

    def sym_addr(sym, at_pos=None):
        if isinstance(sym, tuple) and sym and sym[0] == "name":
            sym = sym[1]
        if isinstance(sym, tuple) and sym and sym[0] == "num":
            _, digit, direction = sym
            positions = img.num_labels.get(digit, [])
            if direction == "b":
                cands = [p for p in positions if p <= at_pos]
                if not cands:
                    raise AsmError("HA-E0003", "numeric label not found",
                                   digit + "b")
                return addr[max(cands)]
            cands = [p for p in positions if p >= at_pos]
            if not cands:
                raise AsmError("HA-E0003", "numeric label not found",
                               digit + "f")
            return addr[min(cands)]
        if sym in img.label_addr:
            return img.label_addr[sym]
        if sym in pool_syms_final:
            return pool_syms_final[sym]
        raise AsmError("HA-E0003", "unknown symbol", str(sym))

    # ---- patch --------------------------------------------------------------
    def _target(ref, pos):
        if isinstance(ref, tuple) and ref and ref[0] == "name":
            return label_addr[ref[1]]
        return sym_addr(ref, at_pos=pos)

    for r in img.relocs:
        pos, kind = r[0], r[1]
        pc = addr[pos]
        if kind == "b":
            off = (_target(r[2], pos) >> 2) - (pc >> 2)
            items[pos] = ("w", 0x14000000 | (off & 0x3FFFFFF))
        elif kind == "bl":
            off = (_target(r[2], pos) >> 2) - (pc >> 2)
            items[pos] = ("w", 0x94000000 | (off & 0x3FFFFFF))
        elif kind == "bcond":
            off = (_target(r[2], pos) >> 2) - (pc >> 2)
            items[pos] = ("w", 0x54000000 | (off & 0x7FFFF) << 5 | r[3])
        elif kind == "cbz":
            rn, on = r[3]
            off = (_target(r[2], pos) >> 2) - (pc >> 2)
            base = 0xB4000000 if on else 0xB5000000
            items[pos] = ("w", base | (off & 0x7FFFF) << 5 | rn)
        elif kind == "adrp":
            rd, sym = r[2], r[3]
            target = _target(sym, pos)
            delta = (target >> 12) - (pc >> 12)
            imm = delta & 0x1FFFFF
            items[pos] = ("w", 0x90000000 | (imm & 3) << 29
                          | (imm >> 2) << 5 | rd)
        elif kind == "lo12":
            rd, sym = r[2], r[3]
            lo = _target(sym, pos) & 0xFFF
            items[pos] = ("w", 0x91000000 | lo << 10 | rd << 5 | rd)
        elif kind == "b32":
            off = (_target(r[2], pos) - (pc + 8)) >> 2
            items[pos] = ("w", 0xEA000000 | (off & 0xFFFFFF))
        elif kind == "bl32":
            off = (_target(r[2], pos) - (pc + 8)) >> 2
            items[pos] = ("w", 0xEB000000 | (off & 0xFFFFFF))
        elif kind == "bcond32":
            off = (_target(r[2], pos) - (pc + 8)) >> 2
            items[pos] = ("w", r[3] << 28 | 0x0A000000 | (off & 0xFFFFFF))
        elif kind == "ldr_lit":
            rt, sym = r[2], r[3]
            off = (pool_syms_final[sym] - (pc + 8)) & 0xFFF
            if off >= 0x1000:
                raise AsmError("HA-E0003", "literal pool too far",
                               f"`{sym}` out of PC-relative range")
            items[pos] = ("w", 0xE59F0000 | rt << 12 | off)
        else:
            raise AssertionError(kind)

    # ---- byte emission: replay runs with the same paddings ---------------
    rx_out = bytearray()
    rx_out += b"\x00" * 0                     # (headers are prepended later)
    emit_cursor = base_rx + hdr_size
    rw_out = bytearray()
    rw_emit = base_rw
    rw_filesz = 0
    rw_memsz = 0

    for name, idxs in runs:
        if name == "data":
            aligned = (rw_emit + 15) & ~15
            rw_out += b"\x00" * (aligned - rw_emit)
            rw_emit = aligned
            for i in idxs:
                it = items[i]
                if it[0] == "balign":
                    a2 = (rw_emit + it[1] - 1) & ~(it[1] - 1)
                    pad = b"\x00" * (a2 - rw_emit)
                    rw_out += pad
                    rw_filesz += len(pad)
                    rw_memsz += len(pad)
                    rw_emit = a2
                elif it[0] == "w":
                    rw_out += struct.pack("<I", it[1])
                    rw_emit += 4
                    rw_filesz += 4
                    rw_memsz += 4
                elif it[0] == "data":
                    rw_out += it[1]
                    rw_emit += len(it[1])
                    rw_filesz += len(it[1])
                    rw_memsz += len(it[1])
                elif it[0] == "zdata":
                    rw_emit += it[1]
                    rw_memsz += it[1]
        else:
            aligned = (emit_cursor + 3) & ~3
            rx_out += b"\x00" * (aligned - emit_cursor)
            emit_cursor = aligned
            if name == "rodata":
                aligned = (emit_cursor + 7) & ~7
                rx_out += b"\x00" * (aligned - emit_cursor)
                emit_cursor = aligned
            for i in idxs:
                it = items[i]
                if it[0] in ("sec", "zdata"):
                    continue
                if it[0] == "ltorg":
                    if it[1]:
                        epad = (emit_cursor + 3) & ~3
                        rx_out += b"\x00" * (epad - emit_cursor)
                        emit_cursor = epad
                        for sym in it[1]:
                            rx_out += struct.pack("<I",
                                                  sym_addr(sym) & 0xFFFFFFFF)
                            emit_cursor += 4
                    continue
                if it[0] == "balign":
                    a2 = (emit_cursor + it[1] - 1) & ~(it[1] - 1)
                    rx_out += b"\x00" * (a2 - emit_cursor)
                    emit_cursor = a2
                    continue
                if it[0] == "w":
                    rx_out += struct.pack("<I", it[1])
                    emit_cursor += 4
                elif it[0] == "data":
                    rx_out += it[1]
                    emit_cursor += len(it[1])

    # verify: the two walks must agree on every address
    if emit_cursor != rx_cursor:
        raise AsmError("HA-E0003", "layout mismatch",
                       f"emission ended at 0x{emit_cursor:x} but addressing "
                       f"expected 0x{rx_cursor:x}")

    image = rx_out
    return {
        "rx": bytes(image),
        "rw": bytes(rw_out),
        "rw_filesz": rw_filesz,
        "rw_memsz": rw_memsz,
        "entry": img.label_addr.get("_start", base_rx + hdr_size),
        "text_base": base_rx + hdr_size,
    }


def build_elf(text_asm: str, dialect: str, basedir: str = ".") -> bytes:
    if dialect == "a64":
        base_rx, base_rw, machine, ehsize = 0x400000, 0x600000, 183, 64
    else:
        base_rx, base_rw, machine, ehsize = 0x8000, 0x10000, 40, 52
    img = assemble(text_asm, dialect, basedir)
    hdr = 176 if dialect == "a64" else 116
    linked = link(img, dialect, base_rx, base_rw, hdr)

    rx = linked["rx"]
    rw = linked["rw"]
    if dialect == "a64":
        ehdr = bytearray(64)
        ehdr[0:4] = b"\x7fELF"
        ehdr[4], ehdr[5], ehdr[6] = 2, 1, 1
        struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16,
                         2, machine, 0, linked["entry"], 64, 0, 0,
                         64, 56, 2, 64, 0, 0)
        ph = struct.pack
        phdrs = (
            ph("<IIQQQQQQ", 1, 5, 0, base_rx, base_rx,
               len(rx), len(rx), 0x1000) +
            ph("<IIQQQQQQ", 1, 6, 0, base_rw, base_rw,
               linked["rw_filesz"], linked["rw_memsz"], 0x1000))
        blob = bytes(ehdr) + phdrs + rx
        rw_off = len(blob)
        rw_off = (rw_off + 0xFFF) & ~0xFFF
        blob += b"\x00" * (rw_off - len(blob))
        blob += rw
        return blob

    # ---- ELF32 (arm32) ---------------------------------------------------
    ehdr = bytearray(52)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4], ehdr[5], ehdr[6] = 1, 1, 1
    struct.pack_into("<HHIIIIIHHHHHH", ehdr, 16,
                     2, machine, 1, linked["entry"], 52, 0, 0,
                     52, 32, 2, 0, 0, 0)
    rx_off = 52 + 2 * 32
    phdrs = (
        struct.pack("<IIIIIIII", 1, rx_off, base_rx, base_rx,
                    rx_off + len(rx), rx_off + len(rx), 5, 0x1000) +
        struct.pack("<IIIIIIII", 1, rx_off + len(rx), base_rw, base_rw,
                    linked["rw_filesz"], linked["rw_memsz"], 6, 0x1000))
    blob = bytearray()
    blob += bytes(ehdr) + phdrs
    blob += rx
    rw_off = (len(blob) + 0xFFF) & ~0xFFF
    blob += b"\x00" * (rw_off - len(blob))
    blob += rw
    return bytes(blob)
