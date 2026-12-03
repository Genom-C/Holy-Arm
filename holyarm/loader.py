"""Holy Arm stdlib loader.

The directive

    .use math

splices the shipped stdlib module `stdlib/math.ha` into the source text
before parsing.  Modules are plain Holy Arm files, width-polymorphic
(they never carry a `.32`/`.64` directive and inherit the host's width).
Modules may `.use` other modules; every module is spliced at most once
(`.use` is idempotent), so mutual includes are safe.
"""

from __future__ import annotations

import os
import re

from .errors import HolyError

_USE_RE = re.compile(r"^\s*\.use\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:[;]|//).*$|^\s*\.use\s+([A-Za-z_][A-Za-z0-9_]*)\s*$")

STDLIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stdlib")


def available_modules():
    if not os.path.isdir(STDLIB_DIR):
        return []
    return sorted(
        f[:-3] for f in os.listdir(STDLIB_DIR)
        if f.endswith(".ha") and not f.startswith("_")
    )


def _read_module(name: str) -> str:
    path = os.path.join(STDLIB_DIR, name + ".ha")
    if not os.path.isfile(path):
        raise HolyError(
            "HA-E0005", "unknown stdlib module",
            f"`.use {name}` -- no module named `{name}` in the Holy Arm stdlib",
            hint="available modules: " + ", ".join(available_modules()),
        )
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def preprocess(src: str) -> str:
    """Expand `.use` directives; returns the merged source text."""
    resolved: set[str] = set()

    def expand(text: str) -> str:
        out: list[str] = []
        for line in text.splitlines(keepends=True):
            m = _USE_RE.match(line.rstrip("\r\n"))
            if not m:
                out.append(line)
                continue
            name = m.group(1) or m.group(2)
            if name in resolved:
                continue          # idempotent: second .use is a no-op
            resolved.add(name)
            out.append(expand(_read_module(name)))
        return "".join(out)

    return expand(src)
