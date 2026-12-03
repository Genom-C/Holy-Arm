"""Holy Arm instruction set table (v0.2 "Vesper").

Single source of truth for every mnemonic: operand signature, plain
description and classification tags used by the parser, the Witness and
the emitters.

Operand kinds used in signatures:
  r  register (x0..x12)
  i  immediate      #42 / #-1 / #0xFF / #'A'
  ri register or immediate
  m  memory operand [xk] / [xk, #off] / [xk, xr]
  L  local label
  R  rite name (call target)
  p  permission set (rw | ro)
  f  emit format (dec | hex | char)
  s  string literal
  N  relic name (declared with `relic <name>: word|byte <init>`)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OpInfo:
    sig: tuple              # accepted operand-kind tuples
    desc: str
    tags: tuple = ()        # 'mem', 'key', 'flow', 'io', 'stk', 'relic'


OPS: dict[str, OpInfo] = {
    # ---- data movement -------------------------------------------------
    "mov":  OpInfo((("r", "ri"),), "move value; keys and borrows MOVE (source dies)", ("key",)),
    # ---- arithmetic / logic -------------------------------------------
    "add":  OpInfo((("r", "r", "ri"),), "add", ()),
    "sub":  OpInfo((("r", "r", "ri"),), "subtract", ()),
    "mul":  OpInfo((("r", "r", "ri"),), "multiply (wraps)", ()),
    "div":  OpInfo((("r", "r", "ri"),), "unsigned divide; a #0 divisor is a rollback fault", ()),
    "mod":  OpInfo((("r", "r", "ri"),), "unsigned remainder; a #0 divisor is a rollback fault", ()),
    "and":  OpInfo((("r", "r", "ri"),), "bitwise and", ()),
    "orr":  OpInfo((("r", "r", "ri"),), "bitwise or", ()),
    "eor":  OpInfo((("r", "r", "ri"),), "bitwise exclusive-or", ()),
    "not":  OpInfo((("r", "r"),), "bitwise complement", ()),
    "neg":  OpInfo((("r", "r"),), "two's-complement negate", ()),
    "lsl":  OpInfo((("r", "r", "ri"),), "logical shift left", ()),
    "lsr":  OpInfo((("r", "r", "ri"),), "logical shift right", ()),
    "asr":  OpInfo((("r", "r", "ri"),), "arithmetic shift right", ()),
    "cmp":  OpInfo((("r", "ri"),), "compare, set flags Z/N/C", ()),
    # ---- control flow ---------------------------------------------------
    "b":    OpInfo((("L",),), "branch always", ("flow",)),
    "b.eq": OpInfo((("L",),), "branch if Z=1 (equal)", ("flow",)),
    "b.ne": OpInfo((("L",),), "branch if Z=0 (not equal)", ("flow",)),
    "b.lt": OpInfo((("L",),), "branch if signed <", ("flow",)),
    "b.le": OpInfo((("L",),), "branch if signed <=", ("flow",)),
    "b.gt": OpInfo((("L",),), "branch if signed >", ("flow",)),
    "b.ge": OpInfo((("L",),), "branch if signed >=", ("flow",)),
    "b.hs": OpInfo((("L",),), "branch if unsigned >= (carry set)", ("flow",)),
    "b.lo": OpInfo((("L",),), "branch if unsigned <  (carry clear)", ("flow",)),
    "b.hi": OpInfo((("L",),), "branch if unsigned >  (carry set, Z clear)", ("flow",)),
    "b.ls": OpInfo((("L",),), "branch if unsigned <= (carry clear or Z set)", ("flow",)),
    "cbz":  OpInfo((("r", "L"),), "compare-and-branch if zero", ("flow",)),
    "cbnz": OpInfo((("r", "L"),), "compare-and-branch if non-zero", ("flow",)),
    "bl":   OpInfo((("R",),), "call another rite (x0-x3, x12 are caller-saved)", ("flow",)),
    "tail": OpInfo((("R",),), "tail-call: dissolve this frame; the callee inherits its effects", ("flow",)),
    "ret":  OpInfo(((),), "return to caller (lr = x14)", ("flow",)),
    # ---- the machine stack (x13) -----------------------------------------
    "push": OpInfo((("r",),), "push a register onto the machine stack (keys refused)", ("stk",)),
    "pop":  OpInfo((("r",),), "pop the machine stack into a register", ("stk",)),
    # ---- linear keys (the capability layer) -----------------------------
    "alloc": OpInfo((("r", "i"), ("r", "i", "p"),),
                    "create a NEW key: bounds + permissions become a first-class value",
                    ("key",)),
    "carve": OpInfo((("r", "r", "r"),),
                    "split a key into TWO live keys (low half, high half); the source dies",
                    ("key",)),
    "seal":  OpInfo((("r", "p"),), "downgrade a key permanently (e.g. rw -> ro)", ("key",)),
    "lend":  OpInfo((("r", "r"),),
                    "lend a key: the original freezes, a live borrow appears in the 2nd register",
                    ("key",)),
    "take":  OpInfo((("r", "r"),),
                    "take a borrow back: borrow dies, the frozen original revives",
                    ("key",)),
    "free":  OpInfo((("r",),), "consume a key; the memory it granted is retired", ("key",)),
    # ---- memory (only reachable THROUGH a key) --------------------------
    "ldr":  OpInfo((("r", "m"),), "load machine word (8 bytes in .64, 4 bytes in .32)", ("mem",)),
    "str":  OpInfo((("r", "m"),), "store machine word", ("mem",)),
    "ldrb": OpInfo((("r", "m"),), "load one byte (zero-extended)", ("mem",)),
    "strb": OpInfo((("r", "m"),), "store one byte", ("mem",)),
    # ---- the Reliquary (guarded named globals) ---------------------------
    "get": OpInfo((("r", "N"),), "read a relic into a register", ("relic",)),
    "set": OpInfo((("r", "N"),), "write a register into a relic", ("relic",)),
    # ---- console / system ------------------------------------------------
    "emit":  OpInfo((("r", "f"),), "print register (dec | hex | char)", ("io",)),
    "emit.s": OpInfo((("s",),), "print a string constant", ("io",)),
    "hear":  OpInfo((("r",),), "read one byte from stdin (all-ones at end of input)", ("io",)),
    "revert": OpInfo(((),), "roll back every effect of the current rite, atomically", ("io",)),
    "panic":  OpInfo((("s",),), "crash cleanly: roll back the WHOLE call chain, print a message", ("io",)),
    "halt":   OpInfo(((),), "stop the machine (exit code = x0)", ("flow",)),
    "nop":    OpInfo(((),), "no operation", ()),
}

MODES = (".32", ".64")
PERMS = ("rw", "ro")
FMTS = ("dec", "hex", "char")
CALLER_SAVED = (0, 1, 2, 3, 12)      # clobbered by bl
CALLEE_SAVED = (4, 5, 6, 7, 8, 9, 10, 11)
ARG_REGS = (0, 1, 2, 3)              # also callee-saved by hand for keys
RESERVED = {13: "sp", 14: "lr", 15: "scratch"}

# machine stack (push/pop live here; it never collides with the heap)
STACK_RESERVE = 1 << 16              # 64 KiB stack region at the top of RAM
STACK_STRIDE = 16                    # byte alignment of every stack slot

RELIC_KINDS = ("word", "byte")
MAX_RELICS = 256


def width_bits(mode: str) -> int:
    return 32 if mode == ".32" else 64


def width_bytes(mode: str) -> int:
    return 4 if mode == ".32" else 8


def mask_for(mode: str) -> int:
    return 0xFFFFFFFF if mode == ".32" else 0xFFFFFFFFFFFFFFFF
