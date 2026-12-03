"""Holy Arm command line interface.

    ha run     simulate a .ha program on the HA-VM
    ha prove   ask the Witness to prove (or refuse) a program
    ha build   emit real ARM32/ARM64 assembly
    ha isa     print the instruction set
    ha stdlib  list the shipped standard library
    ha test    run the built-in test suite
"""

from __future__ import annotations

import argparse
import os
import sys
import unittest

from . import __version__
from .errors import Color, HolyError
from .loader import available_modules
from .parser import parse
from .vm import VM
from .witness import Witness

BANNER = r"""
      .  *  .          H O L Y   A R M   v{v}
   *  _______  *       the blessed assembly for ARM 32/64
    /  _____  \        linear keys . atomic rites . built-in Witness
   |  | halo |  |      lend/take . relics . tail calls . stdlib
    \  \_____/  /
      \_______/         https://github.com/Genom-C/Holy-Arm
"""


def _root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _color(args):
    return Color(enabled=sys.stdout.isatty() and not getattr(args, "no_color", False))


def _load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _print_errors(errors, prog, c):
    seen = set()
    for e in errors:
        key = (e.code, e.title, e.line)
        if key in seen:
            continue
        seen.add(key)
        print(e.render(prog.src_lines, c))
        print()
        if e.fault:
            break


def _print_blackbox(vm, c):
    lines = vm.blackbox_lines()
    if not lines:
        return
    print(c.bold("black box (last instructions before the crash)"))
    for line in lines:
        print(c.gray(line))
    print()


def cmd_run(args) -> int:
    c = _color(args)
    prog = parse(_load(args.file))
    rep = Witness(prog).analyze()
    if not rep.ok:
        _print_errors(rep.errors, prog, c)
        print(c.red(rep.render_summary(c)))
        return 1
    for w in rep.warnings:
        print(c.yellow(f"{w.code} [warning]: {w.title} @ line {w.line}"))
    vm = VM(prog, trace=args.trace).run()
    if vm.fault is not None:
        _print_errors([vm.fault], prog, c)
        chain = ", ".join(vm.rolled_back) or "main"
        print(c.magenta(
            f"rollback: rites [{chain}] were atomically undone -- "
            f"no partial state survived"))
        if not args.trace:
            _print_blackbox(vm, c)
        return 1
    if not args.trace:
        print(c.gray(
            f"halted: exit={vm.exit_code} steps={vm.steps} "
            f"rites committed={vm.committed} reverted={vm.reverted}"))
    return vm.exit_code


def cmd_prove(args) -> int:
    c = _color(args)
    prog = parse(_load(args.file))
    rep = Witness(prog).analyze()
    if rep.errors:
        _print_errors(rep.errors, prog, c)
    # key lifecycle timeline
    if rep.events:
        print(c.bold("key lifecycle"))
        lines = {}
        order = []
        for ev in rep.events:
            k = ev.label()
            if k not in lines:
                lines[k] = []
                order.append(k)
            lines[k].append(f"{ev.event}@{ev.line}")
        for k in order:
            print(f"  {k:<10} " + c.gray(" -> ".join(lines[k])))
        print()
    print(rep.render_summary(c))
    if getattr(args, "cert", None):
        with open(args.cert, "w", encoding="utf-8") as fh:
            fh.write(f"Holy Arm Witness Certificate\n")
            fh.write(f"version: {__version__}\n")
            fh.write(f"result:  {'PROVEN SAFE' if rep.ok else 'REFUSED'}\n")
            fh.write(f"ops analyzed: {rep.ops_analyzed}\n")
            fh.write(f"rites analyzed: {rep.rites_analyzed}\n")
            fh.write(f"loads proven: {rep.loads_proven}\n")
            fh.write(f"stores proven: {rep.stores_proven}\n")
            fh.write(f"keys tracked: {rep.keys_tracked}\n")
            fh.write(f"lends checked: {rep.lends_tracked}\n")
            if rep.events:
                fh.write("\nkey lifecycle\n")
                lines = {}
                order = []
                for ev in rep.events:
                    k = ev.label()
                    if k not in lines:
                        lines[k] = []
                        order.append(k)
                    lines[k].append(f"{ev.event}@{ev.line}")
                for k in order:
                    fh.write(f"  {k:<10} " + " -> ".join(lines[k]) + "\n")
            if rep.errors:
                fh.write("\nerrors\n")
                for e in rep.errors:
                    fh.write(f"  {e.code} [{e.title}] line {e.line}: {e.message}\n")
        print(c.gray(f"certificate written to {args.cert}"))
    return 0 if rep.ok else 1


def cmd_build(args) -> int:
    c = _color(args)
    prog = parse(_load(args.file))
    rep = Witness(prog).analyze()
    if not rep.ok:
        _print_errors(rep.errors, prog, c)
        print(c.red("build refused: the Witness must prove a program "
                    "before it may target real hardware"))
        return 1
    from .emit_arm import emit
    try:
        asm = emit(prog, args.emit)
    except HolyError as e:
        print(e.render(prog.src_lines, c))
        return 1
    out = args.o or (os.path.splitext(args.file)[0] + ".s")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(asm)
    rt = os.path.join(_root(), "runtime", "ha_rt.c")
    print(c.green(f"emitted {out} ({args.emit})"))
    print(c.gray("build on device:  "
                 f"cc {rt} {out} -o demo   # Termux: pkg install clang"))
    return 0


def cmd_isa(_args) -> int:
    from .isa import OPS
    c = _color(_args)
    print(c.bold(f"{'mnemonic':<10} {'operands':<22} description"))
    print(c.gray("-" * 78))
    for name, info in OPS.items():
        sigs = [" ".join(s) if s else "(none)" for s in info.sig]
        print(f"{c.cyan(name):<16} {c.gray(' | '.join(sigs)):<46} {info.desc}")
    return 0


def cmd_stdlib(_args) -> int:
    c = _color(_args)
    mods = available_modules()
    if not mods:
        print("stdlib not found (installed package without stdlib data?)")
        return 1
    print(c.bold(f"{len(mods)} module(s) shipped in the Holy Arm stdlib:"))
    print()
    for name in mods:
        from .loader import _read_module
        try:
            prog = parse(_read_module(name))
        except HolyError as e:
            print(f"  {c.cyan(name):<10} {c.red('internal error: ' + str(e))}")
            continue
        rites = ", ".join(prog.order)
        relics = (f"  relics: {', '.join(prog.relic_order)}"
                  if prog.relic_order else "")
        print(f"  {c.cyan('.use ' + name):<14} {rites}")
        if relics:
            print(f"  {'':<14} {c.gray(relics.strip())}")
    print()
    print(c.gray("usage: put `.use <module>` at the top of your .ha file"))
    return 0


def cmd_test(_args) -> int:
    tests_dir = os.path.join(_root(), "tests")
    if not os.path.isdir(tests_dir):
        print("tests/ directory not found next to the package")
        return 1
    suite = unittest.defaultTestLoader.discover(tests_dir)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1


def build_parser():
    p = argparse.ArgumentParser(
        prog="ha",
        description="Holy Arm -- the blessed assembly language for ARM 32/64",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd")

    pr = sub.add_parser("run", help="simulate a .ha program on the HA-VM")
    pr.add_argument("file")
    pr.add_argument("--trace", action="store_true", help="step-by-step trace")
    pr.add_argument("--no-color", action="store_true")
    pr.set_defaults(fn=cmd_run)

    pp = sub.add_parser("prove", help="ask the Witness to prove a program")
    pp.add_argument("file")
    pp.add_argument("--cert", metavar="FILE", default=None,
                    help="write a proof certificate to FILE")
    pp.add_argument("--no-color", action="store_true")
    pp.set_defaults(fn=cmd_prove)

    pb = sub.add_parser("build", help="emit real ARM assembly (A64/A32)")
    pb.add_argument("file")
    pb.add_argument("--emit", choices=["arm64", "arm32"], default="arm64")
    pb.add_argument("-o", help="output .s path")
    pb.add_argument("--no-color", action="store_true")
    pb.set_defaults(fn=cmd_build)

    pi = sub.add_parser("isa", help="print the instruction set")
    pi.add_argument("--no-color", action="store_true")
    pi.set_defaults(fn=cmd_isa)

    ps = sub.add_parser("stdlib", help="list the shipped standard library")
    ps.add_argument("--no-color", action="store_true")
    ps.set_defaults(fn=cmd_stdlib)

    pt = sub.add_parser("test", help="run the built-in test suite")
    pt.set_defaults(fn=cmd_test)

    return p


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (["--version"], ["-V"]):
        print(f"holy arm {__version__}")
        return 0
    if not argv:
        print(BANNER.format(v=__version__))
        build_parser().print_help()
        return 0
    args = build_parser().parse_args(argv)
    if not getattr(args, "cmd", None):
        build_parser().print_help()
        return 0
    try:
        return args.fn(args)
    except HolyError as e:
        c = _color(args)
        src = _load(args.file).splitlines() if getattr(args, "file", None) else []
        print(e.render(src, c))
        return 1
    except FileNotFoundError as e:
        print(f"ha: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
