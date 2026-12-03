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
        self.assertEqual(__version__, "0.3.0")


# ==========================================================================
# v0.2 "Vesper" -- arithmetic, branches, stack, relics, carve, lend/take,
# tail calls, panic, hear, loader, stdlib, emitters, black box.
# ==========================================================================

def refused_codes(src):
    try:
        rep = Witness(parse(src)).analyze()
        return {e.code for e in rep.errors}
    except HolyError as e:
        return {e.code}


class TestArithV02(unittest.TestCase):
    def test_div_mod(self):
        vm, out = run_out("""
rite main:
    mov x1, #17
    div x2, x1, #5
    emit x2, dec
    mod x3, x1, #5
    emit x3, dec
    mov x4, #20
    div x5, x4, #4
    emit x5, dec
    halt
""")
        self.assertEqual(out.split(), ["3", "2", "5"])

    def test_div_by_zero_faults_and_rolls_back(self):
        prog = parse("""
rite main:
    alloc x0, #8
    mov x1, #7
    str x1, [x0]
    mov x2, #0
    div x3, x1, x2
""")
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.fault.code, "HA-F3010")
        self.assertEqual(set(vm.rolled_back), {"main"})

    def test_mod_by_zero_faults(self):
        prog = parse("rite main:\n mov x1, #5\n mod x2, x1, #0\n")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3010")

    def test_not_neg(self):
        vm, out = run_out("""
.32
rite main:
    mov x1, #0
    not x2, x1
    emit x2, hex
    mov x3, #5
    neg x4, x3
    emit x4, dec
    neg x5, x4
    emit x5, dec
    halt
""")
        self.assertEqual(out.split(), ["0xffffffff", "-5", "5"])


class TestBranchesV02(unittest.TestCase):
    def test_unsigned_branches(self):
        vm, out = run_out("""
.32
rite main:
    mov x1, #-1              ; 0xFFFFFFFF -- huge unsigned
    cmp x1, #1
    b.hs big                 ; unsigned >= : taken
    emit.s "wrong\\n"
    halt
big:
    emit.s "hs\\n"
    cmp x1, #1
    b.hi big2                ; unsigned > : taken
    emit.s "wrong\\n"
    halt
big2:
    emit.s "hi\\n"
    mov x2, #1
    cmp x2, #1
    b.ls small               ; unsigned <= : taken
    emit.s "wrong\\n"
    halt
small:
    emit.s "ls\\n"
    cmp x2, #1
    b.lo never               ; unsigned < : not taken
    emit.s "end\\n"
    halt
never:
    emit.s "wrong\\n"
    halt
""")
        self.assertEqual(out.split(), ["hs", "hi", "ls", "end"])

    def test_carry_flag_survives_calls(self):
        vm, out = run_out("""
rite main:
    mov x1, #10
    cmp x1, #3
    bl guest                 ; flags must be restored after the call
    b.hs after
    emit.s "lost\\n"
    halt
after:
    emit.s "kept\\n"
    halt
rite guest:
    mov x4, #99
    cmp x4, #99              ; clobbers flags inside the callee
    ret
""")
        self.assertEqual(out.strip(), "kept")


class TestStack(unittest.TestCase):
    def test_lifo(self):
        vm, out = run_out("""
rite main:
    mov x1, #11
    mov x2, #22
    mov x3, #33
    push x1
    push x2
    push x3
    pop x1
    pop x2
    pop x3
    emit x1, dec
    emit x2, dec
    emit x3, dec
    halt
""")
        self.assertEqual(out.split(), ["33", "22", "11"])

    def test_stack_survives_call(self):
        vm, out = run_out("""
rite main:
    mov x1, #7
    push x1
    bl guest
    pop x1
    emit x1, dec
    halt
rite guest:
    mov x1, #0
    ret
""")
        self.assertEqual(out.strip(), "7")

    def test_underflow_faults(self):
        prog = parse("rite main:\n pop x1\n")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3014")

    def test_overflow_faults(self):
        src = "rite main:\n mov x1, #1\n" + "push x1\n" * 5000 + " halt\n"
        prog = parse(src)
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3013")

    def test_keys_refused_on_stack(self):
        codes = refused_codes(
            "rite main:\n alloc x0, #8\n push x0\n free x0\n halt\n")
        self.assertIn("HA-E1001", codes)

    def test_rollback_restores_stack(self):
        vm, out = run_out("""
rite main:
    mov x1, #5
    push x1
    bl ghost
    pop x1
    emit x1, dec
    halt
rite ghost:
    mov x1, #9
    push x1
    revert
""")
        self.assertEqual(out.strip(), "5")


class TestRelics(unittest.TestCase):
    def test_get_set_word_and_byte(self):
        vm, out = run_out("""
relic counter: word #100
relic tag: byte #65
rite main:
    get x1, counter
    emit x1, dec
    mov x2, #7
    set x2, counter
    get x3, counter
    emit x3, dec
    get x4, tag
    emit x4, char
    emit.s "\\n"
    halt
""")
        self.assertEqual(out.split(), ["100", "7", "A"])

    def test_relics_persist_across_rites(self):
        vm, out = run_out("""
relic hits: word #0
rite main:
    mov x0, #1
    bl bump
    bl bump
    bl bump
    get x1, hits
    emit x1, dec
    halt
rite bump:
    get x2, hits
    add x2, x2, #1
    set x2, hits
    ret
""")
        self.assertEqual(out.strip(), "3")

    def test_relics_rollback_on_revert(self):
        vm, out = run_out("""
relic state: word #1
rite main:
    bl gambler
    get x1, state
    emit x1, dec
    halt
rite gambler:
    mov x2, #9
    set x2, state
    get x3, state
    emit x3, dec
    revert
""")
        self.assertEqual(out.split(), ["9", "1"])
        self.assertEqual(vm.reverted, 1)

    def test_relics_rollback_on_fault(self):
        prog = parse("""
relic c: word #5
rite main:
    mov x0, #6
    set x0, c
    bl boom
rite boom:
    div x1, x0, #0
""")
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        self.assertEqual(vm.relics["c"], ["word", 5])

    def test_relic_masking_in_32(self):
        vm, out = run_out("""
.32
relic big: word #0x123456789
rite main:
    get x1, big
    emit x1, hex
    halt
""")
        self.assertEqual(out.strip(), hex(0x123456789 & 0xFFFFFFFF))

    def test_unknown_relic_refused(self):
        codes = refused_codes("rite main:\n get x1, ghost\n halt\n")
        self.assertIn("HA-E0004", codes)

    def test_rite_names_may_not_start_with_relic_(self):
        codes = refused_codes("rite relic_x:\n ret\n")
        self.assertIn("HA-E0001", codes)


class TestCarve(unittest.TestCase):
    def test_carve_halves(self):
        vm, out = run_out("""
rite main:
    alloc x0, #16, rw
    mov x1, #65
    strb x1, [x0]
    mov x1, #66
    strb x1, [x0, #8]
    carve x0, x5, x6
    ldrb x2, [x5]
    emit x2, char
    ldrb x3, [x6]
    emit x3, char
    emit.s "\\n"
    free x5
    free x6
    halt
""")
        self.assertEqual(out.strip(), "AB")

    def test_carve_bounds_are_static(self):
        codes = refused_codes("""
rite main:
    alloc x0, #16
    carve x0, x4, x5
    mov x1, #1
    str x1, [x4, #8]
    free x4
    free x5
    halt
""")
        self.assertIn("HA-E2001", codes)

    def test_carve_use_after_split_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0, #8\n carve x0, x1, x2\n"
            " str x0, [x1]\n free x1\n free x2\n halt\n")
        self.assertTrue({"HA-E1002", "HA-E1001", "HA-E1006"} & codes)

    def test_carve_needs_distinct_registers(self):
        codes = refused_codes(
            "rite main:\n alloc x0, #8\n carve x0, x0, x1\n"
            " free x0\n free x1\n halt\n")
        self.assertIn("HA-E0003", codes)

    def test_carve_oob_dynamic(self):
        prog = parse("""
.32
rite main:
    alloc x0, #4
    carve x0, x4, x5
    mov x1, #1
    ldr x2, [x4, #4]
""")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3001")

    def test_carve_in_32(self):
        vm, out = run_out("""
.32
rite main:
    alloc x0, #8, rw
    mov x1, #300
    str x1, [x0]
    carve x0, x4, x5
    ldr x2, [x4]
    emit x2, dec
    free x4
    free x5
    halt
""")
        self.assertEqual(out.strip(), "300")


class TestLendTake(unittest.TestCase):
    def test_full_lifecycle(self):
        vm, out = run_out("""
rite main:
    alloc x0, #8, rw
    lend x0, x1
    mov x2, #77
    str x2, [x1]
    ldr x3, [x1]
    emit x3, dec
    take x1, x0
    ldr x4, [x0]
    emit x4, dec
    free x0
    halt
""")
        self.assertEqual(out.split(), ["77", "77"])

    def test_access_through_frozen_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n mov x2,#1\n"
            " str x2,[x0]\n take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_free_of_borrow_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n free x1\n"
            " take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_free_of_frozen_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n free x0\n"
            " take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_double_lend_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n lend x0,x2\n"
            " take x2,x0\n take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_lend_of_borrow_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n lend x1,x2\n"
            " take x2,x1\n take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_seal_of_borrow_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n seal x1, ro\n"
            " take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_borrow_at_halt_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_frozen_at_ret_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n bl guest\n"
            " take x1,x0\n free x0\n halt\n"
            "rite guest:\n ret\n")
        self.assertIn("HA-E1010", codes)

    def test_mismatched_take_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n alloc x2,#8\n lend x0,x1\n"
            " take x1,x2\n take x1,x0\n free x0\n free x2\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_move_of_frozen_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x0,#8\n lend x0,x1\n mov x2, x0\n"
            " take x1,x0\n free x0\n halt\n")
        self.assertIn("HA-E1010", codes)

    def test_borrow_is_moveable(self):
        vm, out = run_out("""
rite main:
    alloc x0, #8, rw
    lend x0, x1
    mov x2, x1               ; the borrow moves; x1 dies
    mov x3, #31
    str x3, [x2]
    ldr x4, [x2]
    emit x4, dec
    take x2, x0
    free x0
    halt
""")
        self.assertEqual(out.strip(), "31")

    def test_dynamic_borrow_guard_via_args(self):
        prog = parse("""
rite main:
    alloc x0, #8, rw
    mov x1, #3
    bl bad_guest
    free x0
    halt
rite bad_guest:
    lend x0, x2
    free x2
    ret
""")
        rep = Witness(prog).analyze()
        self.assertTrue(rep.ok)          # args are top: static passes
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3012")


class TestTail(unittest.TestCase):
    def test_tail_loop_constant_depth(self):
        src = (".64\nrite main:\n mov x0, #5000\n bl countdown\n halt\n"
               "rite countdown:\n cbz x0, done\n sub x0, x0, #1\n"
               " tail countdown\n done:\n ret\n")
        prog = parse(src)
        vm = VM(prog).run()
        self.assertIsNone(vm.fault)
        self.assertEqual(vm.exit_code, 0)
        self.assertEqual(len(vm.rite_stack), 0)

    def test_revert_through_tail_chain(self):
        vm, out = run_out("""
rite main:
    alloc x0, #16
    mov x1, #7
    str x1, [x0]
    bl worker
    ldr x2, [x0]
    emit x2, dec
    free x0
    halt
rite worker:
    mov x4, #9
    str x4, [x0]             ; pending write of the chain
    tail deeper
rite deeper:
    mov x5, #77
    str x5, [x0]
    revert                   ; undoes the WHOLE chain, one frame
""")
        # the tail-chain made worker+deeper part of MAIN's transaction;
        # the revert therefore aborts the whole thing, down to halt
        self.assertEqual(out.strip(), "")
        self.assertTrue(vm.halted)
        self.assertEqual(vm.exit_code, 1)
        self.assertEqual(vm.reverted, 1)
        self.assertIsNone(vm.fault)

    def test_tail_chain_commits_once(self):
        src = (".64\nrite main:\n alloc x0, #8\n bl filler\n"
               " ldr x1, [x0]\n emit x1, dec\n free x0\n halt\n"
               "rite filler:\n mov x4, #5\n str x4, [x0]\n tail finisher\n"
               "rite finisher:\n ret\n")
        vm, out = run_out(src)
        self.assertEqual(out.strip(), "5")
        self.assertEqual(vm.committed, 1)   # the tail-chain is one transaction

    def test_tail_dropping_key_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x4,#8\n mov x0,#1\n tail f\n"
            "rite f:\n ret\n")
        self.assertIn("HA-E1003", codes)

    def test_tail_dropping_borrow_refused(self):
        codes = refused_codes(
            "rite main:\n alloc x4,#8\n lend x4,x5\n tail f\n"
            "rite f:\n ret\n")
        self.assertIn("HA-E1010", codes)

    def test_keys_survive_tail_through_args(self):
        vm, out = run_out("""
rite main:
    alloc x0, #8
    bl filler
    ldr x1, [x0]
    emit x1, dec
    free x0
    halt
rite filler:
    mov x4, #5
    str x4, [x0]
    tail finisher
rite finisher:
    ret
""")
        self.assertEqual(out.strip(), "5")

    def test_vm_rejects_key_in_scratch_at_tail(self):
        prog = parse("""
.64
rite main:
    alloc x4, #8
    tail f
rite f:
    ret
""")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3005")


class TestPanic(unittest.TestCase):
    def test_panic_rolls_back_chain(self):
        prog = parse("""
rite main:
    alloc x0, #8, rw
    mov x1, #5
    str x1, [x0]
    bl bomber
rite bomber:
    panic "unholy"
""")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3015")
        self.assertIn("unholy", vm.fault.message)
        self.assertEqual(set(vm.rolled_back), {"main", "bomber"})

    def test_panic_needs_no_cleanup(self):
        # a live key at panic is FINE: rollback is the cleanup
        rep = Witness(parse(
            "rite main:\n alloc x0, #8\n panic \"done\"\n")).analyze()
        self.assertTrue(rep.ok, rep.errors)

    def test_panic_message_from_strings(self):
        prog = parse('rite main:\n panic "line one\\nline two"\n')
        vm = VM(prog).run()
        self.assertEqual(vm.fault.message, "line one\nline two")


class TestHear(unittest.TestCase):
    def _run_hear(self, data, width=".64"):
        src = width + """
rite main:
    hear x1
    emit x1, char
    hear x2
    emit x2, char
    hear x3
    cmp x3, #-1
    b.ne more
    emit.s "EOF"
    halt
more:
    emit.s "?"
    halt
"""
        prog = parse(src)
        rep = Witness(prog).analyze()
        assert rep.ok, rep.errors
        import io as _io
        old = sys.stdin
        sys.stdin = _io.TextIOWrapper(_io.BytesIO(data), encoding="utf-8")
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                vm = VM(prog).run()
            return vm, buf.getvalue()
        finally:
            sys.stdin = old

    def test_reads_bytes_then_eof(self):
        vm, out = self._run_hear(b"ok")
        self.assertEqual(out, "okEOF")

    def test_eof_sentinel_in_32(self):
        vm, out = self._run_hear(b"", ".32")
        self.assertTrue(out.endswith("EOF"))
        self.assertEqual(vm.regs[3], 0xFFFFFFFF)


class TestLoader(unittest.TestCase):
    def test_use_splices_module(self):
        prog = parse(".use math\nrite main:\n mov x0, #4\n bl math_abs\n halt\n")
        self.assertIn("math_abs", prog.rites)

    def test_use_is_idempotent(self):
        prog = parse(".use math\n.use math\nrite main:\n halt\n")
        self.assertEqual(prog.order.count("math_abs"), 1)

    def test_unknown_module_lists_available(self):
        with self.assertRaises(HolyError) as ctx:
            parse(".use nope\nrite main:\n halt\n")
        self.assertEqual(ctx.exception.code, "HA-E0005")
        self.assertIn("math", ctx.exception.hint)

    def test_module_relic_after_rites(self):
        prog = parse(".use random\nrite main:\n bl random_next\n halt\n")
        self.assertIn("rng_state", prog.relics)
        self.assertIn("random_next", prog.rites)

    def test_use_with_trailing_comment(self):
        prog = parse(".use assert ; the guard dogs\nrite main:\n halt\n")
        self.assertIn("assert_eq", prog.rites)

    def test_io_module_pulls_str(self):
        prog = parse(".use io\nrite main:\n bl io_eol\n halt\n")
        self.assertIn("itoa", prog.rites)


class TestStdlibUnits(unittest.TestCase):
    def test_math_family(self):
        vm, out = run_out("""
.use math
rite main:
    mov x0, #-9
    bl math_abs
    emit x0, dec
    mov x0, #3
    mov x1, #7
    bl math_min
    emit x0, dec
    mov x0, #3
    mov x1, #7
    bl math_max
    emit x0, dec
    mov x0, #2
    mov x1, #10
    bl math_pow
    emit x0, dec
    mov x0, #48
    mov x1, #18
    bl math_gcd
    emit x0, dec
    mov x0, #2025
    bl math_sqrt
    emit x0, dec
    halt
""")
        self.assertEqual(out.split(), ["9", "3", "7", "1024", "6", "45"])

    def test_str_family(self):
        vm, out = run_out("""
.use str
rite main:
    alloc x4, #32, rw
    mov x1, #'H'
    strb x1, [x4]
    mov x1, #'i'
    strb x1, [x4, #1]
    mov x1, #0
    strb x1, [x4, #2]
    mov x0, x4
    bl str_len
    emit x1, dec
    mov x4, x0
    alloc x5, #32, rw
    mov x1, #'H'
    strb x1, [x5]
    mov x1, #'i'
    strb x1, [x5, #1]
    mov x1, #0
    strb x1, [x5, #2]
    mov x0, x4
    mov x1, x5
    bl str_eq
    emit x3, dec
    mov x5, x1
    mov x4, x0
    mov x0, x4
    mov x1, #'i'
    bl str_chr
    emit x1, dec
    mov x4, x0
    mov x0, x4
    mov x1, #'z'
    bl str_chr
    emit x1, dec
    emit.s "\\n"
    bl emit_str
    emit.s "\\n"
    mov x4, x0
    mov x0, x4
    free x0
    mov x0, x5
    free x0
    halt
""")
        self.assertEqual(out, "2\n1\n1\n-1\n\nHi\n")

    def test_itoa_atoi_roundtrip_negative(self):
        vm, out = run_out("""
.use str
.use assert
rite main:
    alloc x4, #32, rw
    mov x0, x4
    mov x1, #-123
    bl itoa
    bl atoi                  ; value -> x1
    mov x2, x1
    free x0
    mov x0, x2
    mov x1, #-123
    bl assert_eq
    halt
""")
        self.assertEqual(vm.fault, None)

    def test_itoa_zero_and_len(self):
        vm, out = run_out("""
.use str
rite main:
    alloc x4, #32, rw
    mov x0, x4
    mov x1, #0
    bl itoa
    emit x1, dec
    mov x2, x1
    add x3, x2, #0
    emit x3, dec
    free x0
    halt
""")
        self.assertEqual(out.split(), ["1", "1"])

    def test_io_print_family(self):
        vm, out = run_out("""
.use io
rite main:
    mov x0, #-404
    bl io_print_ln
    mov x0, #7
    bl io_print_i64
    bl io_eol
    halt
""")
        self.assertEqual(out, "-404\n7\n")

    def test_random_deterministic_and_seeded(self):
        src = (".64\n.use random\nrite main:\n mov x0, #42\n bl random_seed\n"
               " mov x0, #1000\n bl random_below\n emit x0, dec\n halt\n")
        vm1, o1 = run_out(src)
        vm2, o2 = run_out(src)
        self.assertEqual(o1, o2)
        n = int(o1.strip())
        self.assertTrue(0 <= n < 1000)

    def test_random_stream_rolls_back(self):
        vm, out = run_out("""
.use random
rite main:
    mov x0, #42
    bl random_seed
    bl random_next
    get x1, rng_state
    emit x1, dec
    bl gambler
    get x2, rng_state
    emit x2, dec
    halt
rite gambler:
    bl random_next
    revert
""")
        lines = out.split()
        self.assertEqual(lines[0], lines[1])   # state restored

    def test_assert_family(self):
        vm, out = run_out("""
.use assert
rite main:
    mov x0, #5
    mov x1, #5
    bl assert_eq
    mov x0, #5
    mov x1, #6
    bl assert_ne
    mov x0, #0
    bl assert_zero
    mov x0, #1
    bl assert_true
    emit.s "all holds\\n"
    halt
""")
        self.assertIn("all holds", out)
        self.assertIsNone(vm.fault)

    def test_assert_zero_panics(self):
        prog = parse(".use assert\nrite main:\n mov x0, #3\n bl assert_zero\n")
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3015")
        self.assertIn("assert_zero", vm.fault.message)


class TestEmittersV02(unittest.TestCase):
    def test_a64_div_mod(self):
        src = "rite main:\n mov x4, #17\n div x5, x4, #5\n mod x6, x4, x5\n halt\n"
        asm = emit(parse(src), "arm64")
        self.assertIn("udiv\tx20, x19, x17", asm)
        self.assertIn("msub\tx21, x17, x20, x19", asm)

    def test_a64_not_neg(self):
        src = "rite main:\n not x4, x5\n neg x6, x4\n halt\n"
        asm = emit(parse(src), "arm64")
        self.assertIn("orn\tx19, xzr, x20", asm)
        self.assertIn("neg\tx21, x19", asm)

    def test_a64_stack(self):
        src = "rite main:\n mov x4, #1\n push x4\n pop x5\n halt\n"
        asm = emit(parse(src), "arm64")
        self.assertIn("str\tx19, [sp, #-16]!", asm)
        self.assertIn("ldr\tx20, [sp], #16", asm)

    def test_a64_branches_unsigned(self):
        src = ("rite main:\n cmp x4, #5\n b.hs ok\n b.lo ok\n b.hi ok\n"
               " b.ls ok\nok:\n halt\n")
        asm = emit(parse(src), "arm64")
        self.assertIn("b.hs\t.L_ok", asm)
        self.assertIn("b.lo\t.L_ok", asm)
        self.assertIn("b.hi\t.L_ok", asm)
        self.assertIn("b.ls\t.L_ok", asm)

    def test_a64_relics_become_data(self):
        src = ("relic lives: word #3\nrite main:\n get x4, lives\n"
               " mov x5, #9\n set x5, lives\n halt\n")
        asm = emit(parse(src), "arm64")
        self.assertIn("adrp\tx19, ha_relic_lives", asm)
        self.assertIn(".data", asm)
        self.assertIn("ha_relic_lives: .xword 3", asm)

    def test_a64_tail_lowring(self):
        asm = emit(parse(ex("tail_spin.ha")), "arm64")
        self.assertIn("b\tha_countdown", asm)
        self.assertLess(asm.index("add\tsp, sp, #"), asm.index("b\tha_countdown"))

    def test_a64_panic_and_hear(self):
        src = ('rite main:\n panic "boom"\n')
        asm = emit(parse(src), "arm64")
        self.assertIn("bl\tha_rt_panic", asm)
        src2 = "rite main:\n hear x4\n halt\n"
        asm2 = emit(parse(src2), "arm64")
        self.assertIn("bl\tha_rt_hear", asm2)

    def test_a64_no_direct_mul_imm(self):
        asm = emit(parse(
            "rite main:\n mov x4, #3\n mul x5, x4, #100000\n halt\n"), "arm64")
        self.assertNotIn("mul\tx20, x19, #", asm)
        self.assertIn("mul\tx20, x19, x17", asm)

    def test_a32_div_mod_use_eabi_helper(self):
        # v0.3: division goes through the embedded soft-division runtime
        # (zero C, zero libgcc); the EABI helper is gone.
        src = """.64
rite main:
    mov x0, #17
    mov x1, #5
    div x2, x0, x1
    halt
"""
        asm = emit(parse(src), "arm32")
        self.assertIn("bl\tha_rt_udivmod", asm)
        self.assertNotIn("__aeabi", asm)
        self.assertIn("ha_rt_udivmod:", asm)

    def _old_eabi_check_removed(self):
        src = "rite main:\n mov x4, #17\n div x5, x4, #5\n mod x6, x4, x5\n halt\n"
        asm = emit(parse(src), "arm32")
        self.assertIn("bl\t__aeabi_uidivmod", asm)
        self.assertIn("mov\tr5, r0", asm)      # quotient
        self.assertIn("mov\tr6, r1", asm)      # remainder

    def test_a32_not_neg_push_pop(self):
        src = ("rite main:\n mov x4, #1\n not x5, x4\n neg x6, x5\n"
               " push x4\n pop x4\n halt\n")
        asm = emit(parse(src), "arm32")
        self.assertIn("mvn\tr5, r4", asm)
        self.assertIn("rsb\tr6, r5, #0", asm)
        self.assertIn("push\t{r4}", asm)
        self.assertIn("pop\t{r4}", asm)

    def test_a32_relics(self):
        src = ("relic n: byte #7\nrite main:\n get x4, n\n mov x5, #8\n"
               " set x5, n\n halt\n")
        asm = emit(parse(src), "arm32")
        self.assertIn("ldr\tr4, =ha_relic_n", asm)
        self.assertIn("ha_relic_n: .word 7", asm)

    def test_sim_only_ops_rejected_for_hardware(self):
        for name, body in (("carve", "alloc x0, #8\n carve x0, x1, x2\n"
                            " free x1\n free x2\n"),
                           ("revert", " revert\n")):
            src = "rite main:\n " + body
            with self.assertRaises(HolyError):
                emit(parse(src), "arm64")

    def test_lend_take_lower_to_moves(self):
        src = ("rite main:\n alloc x0, #8\n lend x0, x1\n take x1, x0\n"
               " free x0\n halt\n")
        asm = emit(parse(src), "arm64")
        self.assertIn("mov\tx1, x0", asm)      # lend is a proof-time concept


class TestBlackBox(unittest.TestCase):
    def test_blackbox_records_tail_of_execution(self):
        prog = parse(ex("panic_button.ha"))
        vm = VM(prog).run()
        self.assertIsNotNone(vm.fault)
        lines = vm.blackbox_lines()
        self.assertTrue(any("panic" in l for l in lines))
        self.assertTrue(any("str x4" in l for l in lines))


class TestShippedExamplesV02(unittest.TestCase):
    def test_borrowed_pen(self):
        vm, out = run_out(ex("borrowed_pen.ha"))
        self.assertEqual(out.split(), ["2121", "2121"])

    def test_tail_spin(self):
        vm, out = run_out(ex("tail_spin.ha"))
        self.assertEqual(out.split(), [str(n) for n in range(10, 0, -1)])
        self.assertIsNone(vm.fault)

    def test_carve_me(self):
        vm, out = run_out(ex("carve_me.ha"))
        self.assertEqual(out.strip(), "LH")

    def test_holy_dice_is_deterministic(self):
        vm1, o1 = run_out(ex("holy_dice.ha"))
        vm2, o2 = run_out(ex("holy_dice.ha"))
        self.assertEqual(o1, o2)
        self.assertEqual(len(o1.split()), 3)

    def test_stdlib_demo(self):
        vm, out = run_out(ex("stdlib_demo.ha"))
        self.assertEqual(out.split(), ["6", "45", "404"])

    def test_panic_button_crashes_cleanly(self):
        prog = parse(ex("panic_button.ha"))
        rep = Witness(prog).analyze()
        self.assertTrue(rep.ok)                 # panic needs no proof of cleanup
        vm = VM(prog).run()
        self.assertEqual(vm.fault.code, "HA-F3015")
        self.assertEqual(set(vm.rolled_back), {"main", "doomed"})

    def test_every_example_proves(self):
        for name in os.listdir(os.path.join(ROOT, "examples")):
            if not name.endswith(".ha"):
                continue
            prog = parse(ex(name))
            rep = Witness(prog).analyze()
            if name == "refused_copy.ha":
                self.assertFalse(rep.ok)
            else:
                self.assertTrue(rep.ok, f"{name}: {rep.errors}")


class TestCliV02(unittest.TestCase):
    def test_stdlib_command(self):
        from holyarm.cli import cmd_stdlib
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_stdlib(type("A", (), {"no_color": True})())
        self.assertEqual(rc, 0)
        self.assertIn(".use math", buf.getvalue())

    def test_prove_writes_certificate(self):
        import tempfile
        from holyarm.cli import cmd_prove
        path = os.path.join(ROOT, "examples", "fib.ha")
        with tempfile.TemporaryDirectory() as td:
            cert = os.path.join(td, "cert.txt")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cmd_prove(type("A", (), {
                    "file": path, "cert": cert, "no_color": True})())
            self.assertEqual(rc, 0)
            text = open(cert, encoding="utf-8").read()
            self.assertIn("PROVEN SAFE", text)
            self.assertIn("keys tracked", text)

    def test_version_flag(self):
        from holyarm.cli import main
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("0.3.0", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
