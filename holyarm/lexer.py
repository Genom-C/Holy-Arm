"""Holy Arm lexer.

Turns source text into a flat token stream.  Line-oriented assembly
syntax; the parser re-groups tokens into statements per line.

Token tuple: (kind, value, line, col) -- line/col are 1-based.
Kinds: mode nl colon comma lbrack rbrack reg imm str ident
"""

from __future__ import annotations

from .errors import syntax_error

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\"}


def tokenize(src: str):
    toks = []
    i, line, col = 0, 1, 1
    n = len(src)

    def advance(k: int) -> None:
        nonlocal i, col
        i += k
        col += k

    while i < n:
        ch = src[i]
        if ch == "\n":
            toks.append(("nl", None, line, col))
            i += 1
            line += 1
            col = 1
            continue
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if src.startswith("//", i) or ch == ";":
            while i < n and src[i] != "\n":
                i += 1
                col += 1
            continue
        if ch == ".":
            if src[i:i + 3] in (".32", ".64"):
                toks.append(("mode", src[i:i + 3], line, col))
                advance(3)
                continue
            j = i + 1
            while j < n and (src[j].isalpha() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in (".raw", ".const"):
                toks.append(("directive", word, line, col))
                advance(j - i)
                continue
            raise syntax_error(
                f"unknown directive '{word}'", line, col,
                hint="known: .32 .64 .raw .const")
        if ch == ":":
            toks.append(("colon", ch, line, col))
            advance(1)
            continue
        if ch == ",":
            toks.append(("comma", ch, line, col))
            advance(1)
            continue
        if ch == "[":
            toks.append(("lbrack", ch, line, col))
            advance(1)
            continue
        if ch == "]":
            toks.append(("rbrack", ch, line, col))
            advance(1)
            continue
        if ch == "#":
            j = i + 1
            if j < n and (src[j].isalpha() or src[j] == "_"):
                k = j
                while k < n and (src[k].isalnum() or src[k] in "_."):
                    k += 1
                toks.append(("cst", src[j:k], line, col))
                advance(k - i)
                continue
            sign = 1
            if j < n and src[j] in "+-":
                if src[j] == "-":
                    sign = -1
                j += 1
            if j < n and src[j] == "0" and j + 1 < n and src[j + 1] in "xX":
                j += 2
                start = j
                while j < n and src[j] in "0123456789abcdefABCDEF":
                    j += 1
                if start == j:
                    raise syntax_error("malformed hex immediate", line, col + 1)
                val = int(src[start:j], 16) * sign
            elif j < n and src[j].isdigit():
                start = j
                while j < n and src[j].isdigit():
                    j += 1
                val = int(src[start:j]) * sign
            elif j < n and src[j] == "'":
                if j + 2 < n and src[j + 2] == "'":
                    val = ord(src[j + 1]) * sign
                    j += 3
                else:
                    raise syntax_error("malformed char literal", line, col + 1)
            else:
                raise syntax_error("immediate must be a number or char after '#'", line, col)
            toks.append(("imm", val, line, col))
            advance(j - i)
            continue
        if ch == '"':
            j = i + 1
            buf = []
            while j < n and src[j] != '"':
                c = src[j]
                if c == "\\" and j + 1 < n:
                    nxt = src[j + 1]
                    if nxt not in _ESCAPES:
                        raise syntax_error(f"unknown escape '\\{nxt}'", line, col + (j - i))
                    buf.append(_ESCAPES[nxt])
                    j += 2
                elif c == "\n":
                    raise syntax_error("unterminated string literal", line, col)
                else:
                    buf.append(c)
                    j += 1
            if j >= n:
                raise syntax_error("unterminated string literal", line, col)
            toks.append(("str", "".join(buf), line, col))
            advance(j + 1 - i)
            continue
        if ch == "x" and i + 1 < n and src[i + 1].isdigit():
            j = i + 1
            while j < n and src[j].isdigit():
                j += 1
            num = int(src[i + 1:j])
            if not (0 <= num <= 15):
                raise syntax_error(
                    f"register x{num} out of range (x0..x15)", line, col,
                    hint="x0-x3 args/scratch, x4-x11 callee-saved, x12 caller-saved, "
                         "x13 sp (reserved), x14 lr (reserved), x15 emitter scratch",
                )
            toks.append(("reg", num, line, col))
            advance(j - i)
            continue
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_."):
                j += 1
            toks.append(("ident", src[i:j], line, col))
            advance(j - i)
            continue
        raise syntax_error(f"unexpected character '{ch}'", line, col)

    toks.append(("nl", None, line, col))
    return toks
