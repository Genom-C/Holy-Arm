"""Holy Arm test suite -- lexer, parser, Witness, VM, emitters, CLI.

Run with:  python3 ha test     (or: python3 -m unittest discover tests)
"""

from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from holyarm import __version__                      # noqa: E402
from holyarm.emit_arm import emit                     # noqa: E402
from holyarm.errors import HolyError                  # noqa: E402
from holyarm.lexer import tokenize                    # noqa: E402
from holyarm.parser import parse                      # noqa: E402
from holyarm.vm import VM                             # noqa: E402
from holyarm.witness import Witness                   # noqa: E402


def run_vm(src):
    prog = parse(src)
    rep = Witness(prog).analyze()
    assert rep.ok, f"witness refused: {[str(e) for e in rep.errors]}"
    vm = VM(prog).run()
    return vm


def run_out(src):
    buf = io.StringIO()
    with redirect_stdout(buf):
        vm = run_vm(src)
    return vm, buf.getvalue()


def errors_of(src):
    rep = Witness(parse(src)).analyze()
    return rep.errors


def ex(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as fh:
        return fh.read()


class TestLexer(unittest.TestCase):
    def test_tokens(self):
        toks = tokenize(".64\nmov x3, #0x10  ; c\n")
        kinds = [t[0] for t in toks]
        self.assertIn("mode", kinds)
        self.assertIn("reg", kinds)
        self.assertIn("imm", kinds)
        imm = [t for t in toks if t[0] == "imm"]
        self.assertEqual(imm[0][1], 16)

    def test_char_imm(self):
        imm = [t for t in tokenize("#'A'") if t[0] == "imm"]
        self.assertEqual(imm[0][1], 65)

    def test_b_dot_mnemonics(self):
        toks = tokenize("b.lt loop")
        idents = [t[1] for t in toks if t[0] == "ident"]
        self.assertIn("b.lt", idents)

    def test_error_position(self):
        with self.assertRaises(HolyError) as ctx:
            tokenize("mov x99, #1")
        self.assertEqual(ctx.exception.line, 1)


class TestParser(unittest.TestCase):
    def test_parse_roundtrip(self):
        prog = parse(".32\nrite main:\n  add x0, x1, #2\n  halt\n")
        self.assertEqual(prog.mode, ".32")
        self.assertEqual(prog.main.ops[0].name, "add")

    def test_unknown_mnemonic(self):
        with self.assertRaises(HolyError) as ctx:
            parse("rite main:\n  frobnicate x0\n")
        self.assertEqual(ctx.exception.code, "HA-E0002")

    def test_unknown_label(self):
        with self.assertRaises(HolyError) as ctx:
            parse("rite main:\n  b nowhere\n")
        self.assertEqual(ctx.exception.code, "HA-E0004")

    def test_unknown_rite(self):
        with self.assertRaises(HolyError) as ctx:
            parse("rite main:\n  bl ghost\n")
        self.assertEqual(ctx.exception.code, "HA-E0004")

    def test_reserved_register(self):
        with self.assertRaises(HolyError) as ctx:
            parse("rite main:\n  mov x14, #1\n")
        self.assertEqual(ctx.exception.code, "HA-E0003")

    def test_mem_operand(self):
        prog = parse("rite main:\n  alloc x0, #8\n  ldr x1, [x0, x2]\n  free x0\n")
        op = prog.main.ops[1]
        self.assertEqual(op.args[1], ("mem", 0, ("reg", 2)))

    def test_bad_operand_shape(self):
        with self.assertRaises(HolyError) as ctx:
            parse("rite main:\n  alloc x0\n")
        self.assertEqual(ctx.exception.code, "HA-E0003")

    def test_string_interning(self):
        prog = parse('rite main:\n  emit.s "hi"\n  emit.s "hi"\n')
        self.assertEqual(len(prog.strings), 1)


class TestWitness(unittest.TestCase):
    def test_clean_program(self):
        errs = errors_of("""
.64
rite main:
    alloc x0, #16
    mov x1, #1
    str x1, [x0]
    ldr x2, [x0]
    emit x2, dec
    free x0
    halt
""")
        self.assertEqual(errs, [])

    def test_arith_on_key(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n add x1, x0, #1\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1001", codes)

    def test_use_after_move(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n mov x4, x0\n free x0\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1002", codes)

    def test_overwrite_live_key(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n mov x0, #5\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1003", codes)

    def test_leak(self):
        errs = errors_of("rite main:\n alloc x0, #8\n halt\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1004", codes)

    def test_leak_in_one_branch(self):
        errs = errors_of("""
rite main:
    alloc x0, #8
    mov x1, #1
    cmp x1, #1
    b.eq skip
    free x0
skip:
    halt
""")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1004", codes)

    def test_static_out_of_bounds(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n mov x1, #1\n str x1, [x0, #16]\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E2001", codes)

    def test_write_after_seal(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n seal x0, ro\n mov x1, #1\n "
            "str x1, [x0]\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E2002", codes)

    def test_uninitialized_read(self):
        errs = errors_of("rite main:\n emit x7, dec\n halt\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E2003", codes)

    def test_store_a_key_into_memory(self):
        errs = errors_of(
            "rite main:\n alloc x0, #8\n alloc x1, #8\n str x1, [x0]\n "
            "free x1\n free x0\n")
        codes = {e.code for e in errs}
        self.assertIn("HA-E1001", codes)

    def test_balanced_loop_is_clean(self):
        errs = errors_of("""
rite main:
    mov x1, #0
loop:
    alloc x0, #8
    mov x2, #7
    str x2, [x0]
    ldr x3, [x0]
    add x1, x1, x3
    free x0
    add x1, x1, #1
    cmp x1, #5
    b.lt loop
    emit x1, dec
    halt
""")
        self.assertEqual(errs, [])

    def test_key_returns_through_arg_slot(self):
        errs = errors_of("""
rite main:
    alloc x0, #16
    bl helper
    ldr x1, [x0]
    emit x1, dec
    free x0
    halt
rite helper:
    mov x4, #9
    str x4, [x0]
    ret
""")
        self.assertEqual(errs, [])

    def test_prove_report_counts(self):
        rep = Witness(parse(
            "rite main:\n alloc x0, #8\n mov x1, #2\n str x1, [x0]\n "
            "ldr x2, [x0]\n free x0\n halt\n")).analyze()
        self.assertEqual(rep.loads_proven, 1)
        self.assertEqual(rep.stores_proven, 1)
        self.assertEqual(rep.keys_tracked, 1)


class TestVM(unittest.TestCase):
    def test_sum_100(self):
        vm, out = run_out("""
.64
rite main:
    mov x1, #0
    mov x2, #1
loop:
    add x1, x1, x2
    add x2, x2, #1
    cmp x2, #100
    b.le loop
    emit x1, dec
    halt
""")
        self.assertEqual(out.strip(), "5050")
        self.assertEqual(vm.exit_code, 0)

    def test_hello_example(self):
        vm, out = run_out(ex("hello.ha"))
        self.assertIn("Holy Arm, armored in safety.", out)
        self.assertIn("A", out)

    def test_sum100_example(self):
        vm, out = run_out(ex("sum100.ha"))
        self.assertEqual(out.splitlines()[0], "5050")

    def test_keys_buffer_example(self):
        vm, out = run_out(ex("keys_buffer.ha"))
        self.assertEqual(out.splitlines()[0], "285")

    def test_fib_example(self):
        vm, out = run_out(ex("fib.ha"))
        self.assertEqual(out.splitlines()[0], "55")
        self.assertEqual(vm.committed, 2)

    def test_atomic_rites_example(self):
        vm, out = run_out(ex("atomic_rites.ha"))
        self.assertEqual(out.splitlines()[0], "111")
        self.assertEqual(vm.reverted, 1)

    def test_revert_restores_memory(self):
        vm, out = run_out("""
.64
rite main:
    alloc x0, #16
    mov x1, #11
    str x1, [x0]
    bl guest
    ldr x2, [x0]
    emit x2, dec
    free x0
    halt
rite guest:
    mov x4, #99
    str x4, [x0]
    revert
""")
        self.assertEqual(out.strip(), "11")

    def test_oob_fault_and_rollback(self):
        prog = parse("""
.64
rite main:
    alloc x0, #16
    mov x1, #1
    mov x2, #99
    str x1, [x0, #0]
    str x1, [x0, x2]
""")
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.fault.code, "HA-F3001")
        self.assertEqual(vm.rolled_back, ["main"])

    def test_double_free_is_blocked(self):
        # linearity at run-time: after the first free there is no key left
        prog = parse("rite main:\n alloc x0, #16\n free x0\n free x0\n halt\n")
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        self.assertIn(vm.fault.code, ("HA-F3003", "HA-F3006"))

    def test_runtime_writes_to_sealed_key(self):
        prog = parse("""
.64
rite main:
    alloc x0, #16
    mov x5, #32
    bl sealer
    ldr x6, [x0]
    emit x6, dec
    halt
rite sealer:
    seal x0, ro
    mov x1, #1
    str x1, [x0]
    ret
""")
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.fault.code, "HA-F3002")

    def test_call_depth_guard(self):
        prog = parse("""
.64
rite main:
    bl spin
rite spin:
    bl spin
""")
        vm = VM(prog, step_budget=100000).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.fault.code, "HA-F3004")

    def test_infinite_loop_budget(self):
        prog = parse("""
.64
rite main:
loop:
    add x1, x1, #1
    b loop
""")
        vm = VM(prog, step_budget=50000).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.fault.code, "HA-F3009")

    def test_32bit_wraparound(self):
        vm, out = run_out("""
.32
rite main:
    mov x0, #-1
    add x0, x0, #1
    emit x0, dec
    halt
""")
        self.assertEqual(out.strip(), "0")

    def test_32bit_top_half(self):
        vm, out = run_out("""
.32
rite main:
    mov x0, #0x12345678
    lsl x1, x0, #8
    emit x1, hex
    halt
""")
        self.assertEqual(out.strip(), "0x34567800")

    def test_64bit_width(self):
        vm, out = run_out("""
.64
rite main:
    mov x0, #0x100000000
    emit x0, hex
    halt
""")
        self.assertEqual(out.strip(), "0x100000000")

    def test_logic_and_shifts(self):
        vm, out = run_out("""
rite main:
    mov x0, #10
    and x1, x0, #6
    emit x1, dec
    orr x2, x0, #5
    emit x2, dec
    eor x3, x0, #14
    emit x3, dec
    asr x4, x0, #2
    emit x4, dec
    halt
""")
        vals = out.split()
        self.assertEqual(vals, ["2", "15", "4", "2"])

    def test_missing_main(self):
        with self.assertRaises(HolyError):
            VM(parse(".64\nrite other:\n  halt\n"))

    def test_exit_code(self):
        vm, out = run_out("rite main:\n mov x0, #7\n halt\n")
        self.assertEqual(vm.exit_code, 7)

    def test_emit_formats(self):
        vm, out = run_out(
            'rite main:\n    mov x0, #255\n    emit x0, dec\n    emit x0, hex\n'
            '    emit x0, char\n    emit.s "!\\n"\n    halt\n')
        self.assertEqual(out, "255\n0xff\n\xff!\n")

    def test_no_partial_writes_on_late_fault(self):
        # two rites write two different buffers; the fault in the second
        # must not just "stop" -- everything is rolled back atomically
        prog = parse("""
.64
rite main:
    alloc x0, #16
    mov x1, #5
    str x1, [x0]
    bl later
rite later:
    alloc x4, #16
    mov x5, #6
    str x5, [x4]
    mov x6, #500
    str x6, [x4, x6]
""")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3001")
        self.assertEqual(set(vm.rolled_back), {"main", "later"})
        self.assertEqual(vm.regs[0], 0)          # x0 back to initial
        self.assertEqual(vm.kinds[0], None)      # key rolled back too


class TestEmitters(unittest.TestCase):
    def _prog(self):
        return parse(ex("fib.ha"))

    def test_arm64_structure(self):
        asm = emit(parse(ex("hello.ha")), "arm64")
        self.assertIn(".arch armv8-a", asm)
        self.assertIn("ha_main:", asm)
        self.assertIn("adrp\tx0, .LC0", asm)
        self.assertIn('.asciz "Holy Arm, armored in safety.\\n"', asm)

    def test_arm64_fib_saves_callee_regs(self):
        asm = emit(self._prog(), "arm64")
        self.assertIn("stp\tx20, x21, [sp, -16]!", asm)   # fib writes x4-x8
        self.assertIn("ldp\tx22, x23, [sp], 16", asm)     # reverse order pop
        self.assertIn("bl\tha_fib", asm)
        self.assertIn("b.ge\t.L_", asm)

    def test_arm32_structure(self):
        src = "rite main:\n mov x4, #1\n alloc x0, #8\n free x0\n ret\n"
        asm = emit(parse(src), "arm32")
        self.assertIn(".syntax unified", asm)
        self.assertIn("push\t{r4, lr}", asm)
        self.assertIn("pop\t{r4, pc}", asm)

    def test_arm32_cbz_lowering(self):
        src = """
rite main:
    mov x1, #1
    cbz x1, skip
    mov x1, #2
skip:
    halt
"""
        asm = emit(parse(src), "arm32")
        self.assertIn("cmp\tr1, #0", asm)
        self.assertIn("beq\t.L_skip", asm)

    def test_revert_rejected_for_hardware(self):
        with self.assertRaises(HolyError):
            emit(parse("rite main:\n alloc x0, #8\n revert\n"), "arm64")

    def test_big_immediates_on_a64(self):
        src = "rite main:\n mov x4, #0x1122334455\n halt\n"
        asm = emit(parse(src), "arm64")
        self.assertIn("movz\tx19, #0x4455", asm)
        self.assertIn("movk\tx19, #0x2233, lsl #16", asm)
        self.assertIn("movk\tx19, #0x11, lsl #32", asm)
        self.assertNotIn("lsl #48", asm)            # zero lanes are skipped


class TestShippedExamples(unittest.TestCase):
    """Every example must behave exactly as documented."""

    def test_proven_examples_pass_witness(self):
        for name in ("hello.ha", "sum100.ha", "keys_buffer.ha",
                     "fib.ha", "atomic_rites.ha"):
            rep = Witness(parse(ex(name))).analyze()
            self.assertTrue(rep.ok, f"{name}: {rep.errors}")

    def test_negative_examples_are_refused(self):
        rep = Witness(parse(ex("refused_copy.ha"))).analyze()
        self.assertFalse(rep.ok)

    def test_safe_crash_faults_at_runtime(self):
        prog = parse(ex("safe_crash.ha"))
        rep = Witness(prog).analyze()
        self.assertTrue(rep.ok)          # passes proof: dynamic offset
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3001")


class TestVersion(unittest.TestCase):
    def test_version(self):
        self.assertEqual(__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
