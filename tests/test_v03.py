"""Holy Arm v0.3 "Solo" feature battery.

Covers everything the guard-off world adds: raw engine parity, the new
instructions, MMIO devices, named constants, embedding, the native ELF
pipeline (built in pure Python, executed on the subset simulators) and
the CLI surface.
"""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from holyarm import __version__                      # noqa: E402
from holyarm.cli import main as cli_main             # noqa: E402
from holyarm.mach import build_elf                   # noqa: E402
from holyarm.parser import parse                     # noqa: E402
from holyarm.rawvm import FastVM                     # noqa: E402
from holyarm.rt import runtime_text                  # noqa: E402
from holyarm.sim import CPU32, CPU64                 # noqa: E402
from holyarm.vm import VM                            # noqa: E402
from holyarm.witness import Witness                  # noqa: E402


def run_proven(src):
    prog = parse(src)
    rep = Witness(prog).analyze()
    if not rep.ok:
        raise AssertionError(rep.errors[0].render(prog.src_lines))
    vm = VM(prog)
    buf = io.StringIO()
    with redirect_stdout(buf):
        vm.run()
    return vm, buf.getvalue()


def run_raw(src, budget=20_000_000):
    prog = parse(src)
    vm = FastVM(prog, step_budget=budget)
    buf = io.StringIO()
    with redirect_stdout(buf):
        vm.run()
    return vm, buf.getvalue()


class TestRawEngine(unittest.TestCase):
    FIB = """
rite fib:
    cmp x0, #2
    b.ge rec
    ret
rec:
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
    mov x0, #20
    bl fib
    emit x0, dec
    halt
"""

    def test_raw_matches_proven(self):
        _, a = run_proven(self.FIB)
        _, b = run_raw(".raw\n" + self.FIB)
        self.assertEqual(a, b)

    def test_raw_revert_is_exit_one(self):
        vm, _ = run_raw(".raw\n.64\nrite main:\n revert\n")
        self.assertEqual(vm.exit_code, 1)

    def test_raw_alloc_is_plain_address(self):
        vm, _ = run_raw(".raw\n.64\nrite main:\n alloc x0, #32\n emit x0, hex\n halt\n")
        self.assertIn("0x", _)

    def test_raw_carve_needs_guard(self):
        vm, _ = run_raw(".raw\n.64\nrite main:\n alloc x0, #16\n carve x0, x1, x2\n halt\n")
        self.assertIsNotNone(vm.fault)

    def test_raw_out_of_ram_faults(self):
        vm, _ = run_raw(".raw\n.64\nrite main:\n mov x0, #4000000\n ldr x1, [x0]\n halt\n")
        self.assertIsNotNone(vm.fault)


class TestNewOps(unittest.TestCase):
    def test_sdiv_smod_truncate_toward_zero(self):
        vm, out = run_proven("""
.64
rite main:
    mov x0, #-7
    mov x1, #2
    sdiv x2, x0, x1
    emit x2, dec
    smod x3, x0, x1
    emit x3, dec
    halt
""")
        self.assertEqual(out.splitlines(), ["-3", "-1"])

    def test_mulh_high_half(self):
        vm, out = run_proven("""
.64
rite main:
    mov x0, #1
    lsl x0, x0, #32
    mulh x1, x0, x0
    emit x1, dec
    halt
""")
        self.assertEqual(out.strip(), "1")

    def test_br_computed_jump(self):
        vm, out = run_proven("""
.64
rite main:
    mov x0, #4
    br x0
    emit.s "never\\n"
    halt
lbl2:
    emit.s "two\\n"
    mov x1, #1
    blr x1
    halt
rite second:
    emit.s "three\\n"
    ret
""")
        self.assertEqual(out, "two\nthree\n")

    def test_mrs_msr_sp(self):
        vm, out = run_proven("""
.64
rite main:
    mov x5, #7
    push x5
    mrs x0, sp
    pop x5
    mrs x1, sp
    sub x2, x1, x0
    emit x2, dec
    halt
""")
        self.assertEqual(out.strip(), "16")


class TestMMIO(unittest.TestCase):
    def test_console_write_and_halt_device(self):
        prog = parse("""
.64
.const UART, #0x20000000
.const HALT, #0x2000000c
rite main:
    mov x0, #UART
    mov x1, #'O'
    ioout [x0], x1
    mov x1, #'K'
    ioout [x0], x1
    mov x3, #7
    ioout [x0, #12], x3
""")
        vm = VM(prog)
        buf = io.StringIO()
        with redirect_stdout(buf):
            vm.run()
        self.assertTrue(buf.getvalue().startswith("OK"))
        self.assertEqual(vm.exit_code, 7)

    def test_timer_and_memsize_devices(self):
        vm, out = run_proven("""
.64
.const TIMER, #0x20000004
.const MEMSZ, #0x20000010
rite main:
    mov x0, #TIMER
    ioin x1, [x0]
    emit x1, dec
    mov x0, #MEMSZ
    ioin x1, [x0]
    emit x1, dec
    halt
""")
        lines = out.splitlines()
        self.assertEqual(lines[1], str(1 << 20))

    def test_device_outside_window_faults(self):
        vm, _ = run_proven("""
.64
rite main:
    mov x0, #0x30000000
    ioin x1, [x0]
    halt
""")
        self.assertIsNotNone(vm.fault)

    def test_rng_deterministic(self):
        src = """
.64
.const RNG, #0x20000008
rite main:
    mov x0, #RNG
    ioin x1, [x0]
    emit x1, dec
    ioin x1, [x0]
    emit x1, dec
    halt
"""
        _, a = run_proven(src)
        _, b = run_proven(src)
        self.assertEqual(a, b)


class TestConstsAndEmbed(unittest.TestCase):
    def test_named_constants(self):
        vm, out = run_proven("""
.64
.const ANSWER, #42
.const BASE,  #16
rite main:
    mov x0, #ANSWER
    add x0, x0, #BASE
    emit x0, dec
    halt
""")
        self.assertEqual(out.strip(), "58")

    def test_unknown_const_refused(self):
        from holyarm.errors import HolyError
        with self.assertRaises(HolyError):
            parse(".64\nrite main:\n mov x0, #NOPE\n halt\n")


class TestNativeElf(unittest.TestCase):
    HELLO = None

    def test_runtime_text_has_no_c(self):
        for target in ("arm64", "arm32"):
            t = runtime_text(target, ".64")
            self.assertNotIn(".c", t.split("// embedded")[0][:50])

    def test_a64_elf_runs_on_simulator(self):
        prog = parse(open(os.path.join(ROOT, "examples", "hello.ha")).read())
        from holyarm.emit_arm import emit
        asm = emit(prog, "arm64")
        blob = build_elf(asm, "a64", os.path.join(ROOT, "examples"))
        self.assertEqual(blob[:4], b"\x7fELF")
        self.assertEqual(blob[4], 2)
        cpu = CPU64(blob)
        cpu.run()
        self.assertIn("Holy Arm", cpu.out.decode())

    def test_a32_elf_headers(self):
        prog = parse(open(os.path.join(ROOT, "examples", "hello.ha")).read())
        from holyarm.emit_arm import emit
        asm = emit(prog, "arm32")
        blob = build_elf(asm, "a32", os.path.join(ROOT, "examples"))
        self.assertEqual(blob[:5], b"\x7fELF\x01")
        machine = int.from_bytes(blob[18:20], "little")
        self.assertEqual(machine, 40)          # EM_ARM

    def test_a64_machine_code_is_capstone_clean(self):
        try:
            import capstone
        except ImportError:
            self.skipTest("capstone not installed")
        prog = parse("rite main:\n mov x0, #1\n halt\n")
        from holyarm.emit_arm import emit
        asm = emit(prog, "arm64")
        blob = build_elf(asm, "a64", ".")
        rx = blob[176:]
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_LITTLE_ENDIAN)
        count = 0
        for _ in md.disasm(rx[:256], 0x400000 + 176):
            count += 1
        self.assertGreater(count, 3)


class TestCli(unittest.TestCase):
    def _cli(self, argv):
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            code = cli_main(argv)
        finally:
            sys.stdout = old
        return code, buf.getvalue()

    def test_no_guard_flag_runs_raw(self):
        path = os.path.join(ROOT, "examples", "fib.ha")
        code, out = self._cli(["run", path, "--no-guard"])
        self.assertEqual(code, 0)
        self.assertIn("guard is off", out)

    def test_prove_refuses_nothing_for_raw(self):
        with tempfile.NamedTemporaryFile("w", suffix=".ha", delete=False) as fh:
            fh.write(".raw\n.64\nrite main:\n halt\n")
            path = fh.name
        try:
            code, out = self._cli(["prove", path])
            self.assertEqual(code, 0)
            self.assertIn("guard is off", out)
        finally:
            os.unlink(path)

    def test_build_elf_writes_executable(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "t.ha")
            with open(src, "w") as fh:
                fh.write("rite main:\n emit.s \"ok\\n\"\n mov x0, #0\n halt\n")
            out = os.path.join(d, "t")
            code, _ = self._cli(["build", src, "--elf", "-o", out])
            self.assertEqual(code, 0)
            self.assertTrue(os.path.exists(out))
            code, out2 = self._cli(["elfrun", out])
            self.assertEqual(code, 0)
            self.assertIn("ok", out2)

    def test_bench_reports(self):
        code, out = self._cli(["bench"])
        self.assertEqual(code, 0)
        self.assertIn("raw machine is", out)

    def test_version_is_030(self):
        self.assertEqual(__version__, "0.3.0")


class TestInstallScript(unittest.TestCase):
    def test_install_script_parses(self):
        path = os.path.join(ROOT, "install.sh")
        with open(path) as fh:
            script = fh.read()
        self.assertIn("pacman", script)     # Arch support
        self.assertIn("brew", script)       # macOS support
        self.assertIn("apt-get", script)    # Debian support
        self.assertIn("pkg", script)        # Termux support


if __name__ == "__main__":
    unittest.main()
