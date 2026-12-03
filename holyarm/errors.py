"""Holy Arm diagnostics.

Every error the toolchain can produce is a structured HolyError with a
stable code, a plain-English explanation, a source excerpt with a caret
and a concrete hint.  The Witness (static prover) and the VM (runtime)
share this reporting layer.

Code ranges
-----------
  HA-E000x  syntax / linking
  HA-E100x  key (linear capability) discipline   [static]
  HA-E200x  memory & value safety                [static]
  HA-F300x  runtime faults                       [dynamic, VM]
  HA-W900x  warnings
"""

from __future__ import annotations


class Color:
    """Tiny ANSI helper. Disabled automatically when not a TTY."""

    def __init__(self, enabled: bool = True) -> None:
        self.on = enabled

    def _c(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def bold(self, t: str) -> str:
        return self._c("1", t)

    def red(self, t: str) -> str:
        return self._c("31", t)

    def green(self, t: str) -> str:
        return self._c("32", t)

    def yellow(self, t: str) -> str:
        return self._c("33", t)

    def blue(self, t: str) -> str:
        return self._c("34", t)

    def magenta(self, t: str) -> str:
        return self._c("35", t)

    def cyan(self, t: str) -> str:
        return self._c("36", t)

    def gray(self, t: str) -> str:
        return self._c("90", t)


class HolyError(Exception):
    """A structured diagnostic. `fault=True` marks a runtime fault."""

    def __init__(
        self,
        code: str,
        title: str,
        message: str,
        line: int | None = None,
        col: int | None = None,
        hint: str | None = None,
        fault: bool = False,
    ) -> None:
        super().__init__(f"{code}: {title}")
        self.code = code
        self.title = title
        self.message = message
        self.line = line
        self.col = col
        self.hint = hint
        self.fault = fault

    def render(self, src_lines: list[str], color: Color | None = None) -> str:
        c = color or Color(enabled=False)
        kind = "runtime fault" if self.fault else "error"
        out = [
            c.bold(c.red(f"{self.code} [{kind}]: {self.title}")),
        ]
        if self.line is not None:
            where = f"  --> line {self.line}"
            if self.col is not None:
                where += f", col {self.col}"
            out.append(c.gray(where))
            if 1 <= self.line <= len(src_lines):
                src = src_lines[self.line - 1]
                caret_col = (self.col - 1) if self.col is not None else 0
                out.append(c.gray("   |"))
                out.append(f"{c.gray(f'{self.line:>3} |')} {src}")
                pad = " " * max(0, caret_col)
                out.append(f"{c.gray('   |')} {c.red(c.bold(pad + '^'))}")
        out.append(c.white if False else self.message)
        if self.hint:
            out.append(f"{c.cyan('hint:')} {self.hint}")
        return "\n".join(out)


def syntax_error(msg: str, line: int, col: int | None = None, hint: str | None = None) -> HolyError:
    return HolyError("HA-E0001", "syntax error", msg, line, col, hint)


def unknown_mnemonic(name: str, line: int, col: int) -> HolyError:
    return HolyError(
        "HA-E0002",
        f"unknown mnemonic `{name}`",
        f"`{name}` is not part of the Holy Arm v0.1 instruction set.",
        line,
        col,
        hint="run `ha isa` to list every available instruction",
    )


def bad_operands(msg: str, line: int, col: int | None = None, hint: str | None = None) -> HolyError:
    return HolyError("HA-E0003", "invalid operands", msg, line, col, hint)


def unknown_symbol(msg: str, line: int, col: int | None = None,
                   hint: str | None = None) -> HolyError:
    return HolyError("HA-E0004", "unknown symbol", msg, line, col,
                     hint=hint or "labels are rite-local; `bl` targets rites defined in this file")
