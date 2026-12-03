# The Holy Arm Standard Library

Six modules ship with the toolchain, written **in Holy Arm itself**
(`holyarm/stdlib/*.ha`), width-polymorphic (they carry no `.32`/`.64`
directive and inherit your program's width), and proven by the same
Witness as your code.

Pull a module in with one line at the top of your program:

```
.64
.use math
.use io
rite main:
    mov x0, #48
    mov x1, #18
    bl math_gcd
    bl io_print_ln        ; 6
    halt
```

`.use` is idempotent and modules may depend on each other (`io` pulls
in `str`). Inspect everything with:

```
$ ha stdlib
6 module(s) shipped in the Holy Arm stdlib:

  .use assert    assert_eq, assert_ne, assert_zero, assert_true
  .use io        io_print_i64, io_eol, io_print_ln
  .use math      math_abs, math_min, math_max, math_pow, math_gcd, math_sqrt
  .use mem       mem_set, mem_zero, mem_copy, mem_eq
  .use random    random_seed, random_next, random_below
                 relics: rng_state
  .use str       str_len, str_eq, emit_str, str_chr, itoa, atoi
```

## The key passing convention

Rites that take keys keep every key in its argument slot and return
integer results in the first argument slot that is *not* a key
(`x1`, or `x3` when both `x0` and `x1` carry keys). Keys parked across
calls live in callee-saved registers (`x4`-`x11`) and round-trip
through `x0`:

```
mov x0, x4        ; hand the key to the call
bl  mem_set       ; the key comes back in slot x0
mov x4, x0        ; park it again
```

## math -- integer arithmetic

| rite | in | out |
|---|---|---|
| `math_abs`  | x0 = n | x0 = \|n\| |
| `math_min`  | x0 = a, x1 = b | x0 = smaller (signed) |
| `math_max`  | x0 = a, x1 = b | x0 = larger (signed) |
| `math_pow`  | x0 = base, x1 = e (>= 0) | x0 = base^e (wraps) |
| `math_gcd`  | x0 = a, x1 = b | x0 = gcd(a, b) |
| `math_sqrt` | x0 = n (>= 0) | x0 = floor(sqrt(n)), Newton's method |

## mem -- block operations (keys travel in their slots)

| rite | in | effect |
|---|---|---|
| `mem_set`   | x0 = key (rw), x1 = byte, x2 = count | fill `count` bytes |
| `mem_zero`  | x0 = key (rw), x1 = count | fill with zeros |
| `mem_copy`  | x0 = dst (rw), x1 = src, x2 = count | byte-wise copy |
| `mem_eq`    | x0 = a, x1 = b, x2 = count | **x3** = 1 if the first `count` bytes are equal, else 0 |

Counts are unsigned. An access outside a key's bounds is a rollback
fault, so a count must fit inside both keys.

## str -- NUL-terminated byte strings

| rite | in | out |
|---|---|---|
| `str_len`   | x0 = key | x0 = key, **x1** = length |
| `str_eq`    | x0 = a, x1 = b | keys kept, **x3** = 1 / 0 |
| `emit_str`  | x0 = key | prints until NUL |
| `str_chr`   | x0 = key, x1 = char | x0 = key, **x1** = index or #-1 |
| `itoa`      | x0 = buf (rw, >= 22 bytes), x1 = value | x0 = buf, **x1** = length; optional leading `-` |
| `atoi`      | x0 = key | x0 = key, **x1** = value (stops at NUL or non-digit) |

## io -- console helpers

| rite | in | effect |
|---|---|---|
| `io_print_i64` | x0 = value | prints signed decimal (allocates and frees its own buffer) |
| `io_eol`       | | prints `\n` |
| `io_print_ln`  | x0 = value | prints signed decimal + `\n` |

## random -- deterministic entropy

A Lehmer/LCG stream whose state lives in the `rng_state` relic, so it
persists across rites **and still rolls back** with every transaction.

| rite | in | out |
|---|---|---|
| `random_seed`  | x0 = seed | restart the stream |
| `random_next`  | | x0 = new value |
| `random_below` | x0 = n (> 0) | x0 = value in [0, n) |

Same seed + same width = same sequence, forever. Reproducible
simulations by construction.

## assert -- checked expectations

Broken assumptions become a `panic`: the whole call chain rolls back
atomically, so asserts are leak-proof by construction.

| rite | in | contract |
|---|---|---|
| `assert_eq`    | x0 = a, x1 = b | panics unless a == b |
| `assert_ne`    | x0 = a, x1 = b | panics unless a != b |
| `assert_zero`  | x0 = v | panics unless v == 0 |
| `assert_true`  | x0 = v | panics unless v != 0 |
