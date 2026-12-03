"""Holy Arm command line interface.

    ha run        simulate a .ha program (Witness on, or --no-guard)
    ha prove      ask the Witness to prove (or refuse) a program
    ha build      emit real ARM32/ARM64 assembly (.s) or --elf binaries
    ha elfrun     run a Holy Arm-built ELF on the subset simulators
    ha bench      measure the guard vs the raw engine
    ha new        scaffold a Holy Arm project
    ha isa        print the instruction set
    ha stdlib     list the shipped standard library
    ha test       run the built-in test suite
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import time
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
    /  _____  \        guard on or guard off -- your rite
   |  | halo |  |      linear keys . atomic rites . lend/take
    \  \_____/  /       raw mode . mmio . self-hosted . zero deps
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
    prog = parse(_load(args.file), path=args.file)
    preembed = None
    if getattr(args, "embed", None):
        with open(args.embed, "rb") as fh:
            preembed = fh.read()
    guard_off = prog.raw or getattr(args, "no_guard", False)
    if not guard_off:
        rep = Witness(prog).analyze()
        if not rep.ok:
            _print_errors(rep.errors, prog, c)
            print(c.red(rep.render_summary(c)))
            return 1
        for w in rep.warnings:
            print(c.yellow(f"{w.code} [warning]: {w.title} @ line {w.line}"))
    else:
        print(c.gray("guard is off: running on the raw machine "
                     "(no Witness, no transactions)"))
    if guard_off:
        from .rawvm import FastVM
        vm = FastVM(prog, trace=args.trace, preembed=preembed)
    else:
        vm = VM(prog, trace=args.trace, preembed=preembed)
    try:
        vm.run()
    except HolyError as e:
        print(e.render(prog.src_lines, c))
        return 1
    if vm.fault is not None:
        _print_errors([vm.fault], prog, c)
        if not guard_off:
            chain = ", ".join(vm.rolled_back) or "main"
            print(c.magenta(
                f"rollback: rites [{chain}] were atomically undone -- "
                f"no partial state survived"))
        if not args.trace:
            _print_blackbox(vm, c)
        return 1
    if not args.trace:
        mode = "raw" if guard_off else "proven"
        tail = ("rites committed=%d reverted=%d" % (vm.committed, vm.reverted)
                if not guard_off else "guard=off")
        print(c.gray(
            f"halted: exit={vm.exit_code} steps={vm.steps} {tail} [{mode}]"))
    return vm.exit_code


def cmd_prove(args) -> int:
    c = _color(args)
    prog = parse(_load(args.file), path=args.file)
    if prog.raw:
        print(c.gray("guard is off (.raw): the Witness was not consulted; "
                     "nothing to prove"))
        return 0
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
    prog = parse(_load(args.file), path=args.file)
    if not (prog.raw or getattr(args, "no_guard", False)):
        rep = Witness(prog).analyze()
        if not rep.ok:
            _print_errors(rep.errors, prog, c)
            print(c.red("build refused: the Witness must prove a proven-mode "
                        "program before it may target real hardware; add "
                        "`.raw` or `--no-guard` to build without the guard"))
            return 1
    from .emit_arm import emit
    try:
        asm = emit(prog, args.emit)
    except HolyError as e:
        print(e.render(prog.src_lines, c))
        return 1
    if getattr(args, "elf", False):
        from .mach import build_elf
        dialect = "a64" if args.emit == "arm64" else "a32"
        if dialect == "a32":
            print(c.gray("note: arm32 --elf is experimental in v0.3; "
                         "arm32 --emit (pure-assembly .s) is the stable path"))
        basedir = os.path.dirname(os.path.abspath(args.file))
        try:
            blob = build_elf(asm, dialect, basedir)
        except HolyError as e:
            print(e.render(prog.src_lines, c))
            return 1
        out = args.o or (os.path.splitext(args.file)[0])
        with open(out, "wb") as fh:
            fh.write(blob)
        os.chmod(out, 0o755)
        print(c.green(f"built {out} (standalone {args.emit} ELF, "
                      f"{len(blob)} bytes, zero dependencies)"))
        print(c.gray("run on this host:   ha elfrun " + out))
        print(c.gray("run on ARM silicon: chmod +x " + out + " && ./" + out))
        return 0
    out = args.o or (os.path.splitext(args.file)[0] + ".s")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(asm)
    print(c.green(f"emitted {out} ({args.emit})"))
    print(c.gray("the runtime is embedded -- no C, no libs needed:"))
    print(c.gray(f"  as {out} -o out.o && ld out.o -o demo"))
    print(c.gray("or build a standalone binary straight away:"))
    print(c.gray(f"  ha build {args.file} --elf -o demo"))
    return 0


def cmd_elfrun(args) -> int:
    from .sim import CPU32, CPU64, SimFault
    c = _color(args)
    with open(args.file, "rb") as fh:
        elf = fh.read()
    if len(elf) < 20 or elf[:4] != b"\x7fELF":
        print(c.red("not an ELF file"))
        return 1
    if elf[4] == 2:
        cpu = CPU64(elf, stdin_bytes=(args.input or "").encode("utf-8"))
        tag = "a64"
    elif elf[4] == 1:
        cpu = CPU32(elf, stdin_bytes=(args.input or "").encode("utf-8"))
        tag = "a32"
    else:
        print(c.red("unsupported ELF class"))
        return 1
    try:
        cpu.run()
    except SimFault as e:
        sys.stdout.write(cpu.out.decode("utf-8", errors="replace"))
        print(c.red(f"native fault: {e}"))
        return 1
    sys.stdout.write(cpu.out.decode("utf-8", errors="replace"))
    print(c.gray(f"halted: exit={cpu.exit_code} native-steps={cpu.steps} "
                 f"[{tag} subset simulator]"))
    return cpu.exit_code


def cmd_bench(_args) -> int:
    from .rawvm import FastVM
    from io import StringIO
    c = _color(_args)
    fib_src = """
.64
rite fib:
    cmp x0, #2
    b.ge fib_rec
    ret
fib_rec:
    push x0
    sub x0, x0, #1
    bl fib
    mov x4, x0
    pop x0
    sub x0, x0, #2
    bl fib
    add x0, x0, x4
    ret
rite main:
    mov x0, #24
    bl fib
    emit x0, dec
    halt
"""
    results = []
    for name, cls, src in (
            ("guarded (Witness + rites)", VM, fib_src),
            ("raw machine (.raw)", FastVM, ".raw\n" + fib_src)):
        prog = parse(src)
        vm = cls(prog)
        buf = StringIO()
        old = sys.stdout
        sys.stdout = buf
        t0 = time.perf_counter()
        vm.run()
        t1 = time.perf_counter()
        sys.stdout = old
        rate = vm.steps / max(t1 - t0, 1e-9) / 1e6
        results.append((name, vm.steps, t1 - t0, rate))
        print(f"  {name:<28} {vm.steps:>10,} steps  "
              f"{t1 - t0:>6.2f}s  {rate:>7.2f}M steps/s")
    if results[0][3]:
        print(c.green(f"\nraw machine is {results[1][3] / results[0][3]:.1f}x "
                      "faster than the guarded engine"))
    print(c.gray("and `ha build --elf` leaves the simulator behind "
                 "entirely: native ARM silicon."))
    return 0


def cmd_new(args) -> int:
    c = _color(args)
    name = args.name
    if os.path.exists(name):
        print(c.red(f"{name} already exists"))
        return 1
    os.makedirs(name, exist_ok=True)
    with open(os.path.join(name, name + ".ha"), "w", encoding="utf-8") as fh:
        fh.write(""".64
.use io
rite main:
    emit.s "greetings from "
    emit.s "%s\\n"
    mov x0, #0
    halt
""" % name)
    with open(os.path.join(name, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("# %s\n\nA Holy Arm project.\n\n" % name +
                 "```\nha run %s.ha\nha prove %s.ha\nha build %s.ha --elf -o %s\n```\n"
                 % (name, name, name, name))
    with open(os.path.join(name, ".gitignore"), "w", encoding="utf-8") as fh:
        fh.write("__pycache__/\n")
    print(c.green(f"scaffolded {name}/ -- {name}/{name}.ha, README, .gitignore"))
    print(c.gray(f"try it: ha run {name}/{name}.ha"))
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
    pr.add_argument("--no-guard", action="store_true",
                    help="drop the guard: raw machine, no Witness")
    pr.add_argument("--embed", metavar="FILE", default=None,
                    help="embed a file as a read-only key in x0")
    pr.add_argument("--no-color", action="store_true")
    pr.set_defaults(fn=cmd_run)

    pp = sub.add_parser("prove", help="ask the Witness to prove a program")
    pp.add_argument("file")
    pp.add_argument("--cert", metavar="FILE", default=None,
                    help="write a proof certificate to FILE")
    pp.add_argument("--no-color", action="store_true")
    pp.set_defaults(fn=cmd_prove)

    pb = sub.add_parser("build", help="emit real ARM code (A64/A32)")
    pb.add_argument("file")
    pb.add_argument("--emit", choices=["arm64", "arm32"], default="arm64")
    pb.add_argument("--elf", action="store_true",
                    help="link a standalone ELF executable (no external tools)")
    pb.add_argument("--no-guard", action="store_true",
                    help="skip the Witness for raw programs")
    pb.add_argument("-o", help="output path (.s file or ELF binary)")
    pb.add_argument("--no-color", action="store_true")
    pb.set_defaults(fn=cmd_build)

    pi = sub.add_parser("isa", help="print the instruction set")
    pi.add_argument("--no-color", action="store_true")
    pi.set_defaults(fn=cmd_isa)

    ps = sub.add_parser("stdlib", help="list the shipped standard library")
    ps.add_argument("--no-color", action="store_true")
    ps.set_defaults(fn=cmd_stdlib)

    pe = sub.add_parser("elfrun", help="run a Holy Arm ELF in the subset simulator")
    pe.add_argument("file")
    pe.add_argument("--input", default=None, help="stdin bytes for the run")
    pe.add_argument("--no-color", action="store_true")
    pe.set_defaults(fn=cmd_elfrun)

    pn = sub.add_parser("new", help="scaffold a Holy Arm project")
    pn.add_argument("name")
    pn.set_defaults(fn=cmd_new)

    pbench = sub.add_parser("bench", help="measure guarded vs raw speed")
    pbench.add_argument("--no-color", action="store_true")
    pbench.set_defaults(fn=cmd_bench)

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
