# Paired singles (GameCube, Wii): psq_l, psq_st and ps_* instructions

The Gekko and Broadway hold two floats in each float register and work on both at once (`ps_add`,
`ps_madd`, `ps_muls0`, `ps_merge10`, ...); `psq_l` and `psq_st` load and store such a pair. Three kinds of code
have them, and each needs its own answer. (Checked with CodeWarrior Wii 1.0; other versions behave alike.)

## 1. Register saves: plain C

`psq_st fN, X(r1), 0, qr0` right after `stfd fN, Y(r1)` in the prologue, and `psq_l fN, X(r1)` before
`lfd fN, Y(r1)` in the epilogue, are CodeWarrior saving and restoring a callee-saved float register (f14-f31):
`stfd` keeps only one half, so it saves both. Nothing in the source writes them; they follow how many floats
live across calls. Write ordinary C.

## 2. Compiled from C: CodeWarrior's `__vec2x32float__`

CodeWarrior has a built-in pair type, and plain operators on it compile to paired singles:

```c
typedef __vec2x32float__ f32x2;
void add(f32x2* a, f32x2* b, f32x2* c) { c[1] = a[1] + b[1]; }   // psq_l f1, 8(r3) ... ps_add ... psq_st
```

What it can make, and what it can't:
- `+`, `-`, `*` give `ps_add`, `ps_sub`, `ps_mul`; times a `float` gives `ps_merge00` then `ps_mul`.
- At a nonzero offset (`a[1]`, a field at +8) it loads with `psq_l fN, 8(rA)`; at offset 0 (`*a`, `a[0]`) with
  the indexed `psq_lx fN, r0, rA` (that indexed form at r0 is the sign the original was this kind of C).
- It never makes `ps_madd` (`a*b+c` is `ps_mul` then `ps_add`), `ps_muls0`, `ps_sum0`, `ps_merge10`/`01`/`11`,
  `ps_madds0`, `ps_nmsub`, `psq_lu`/`psq_stu`, or `psq_l f, 0(rA)`; negating one crashes the compiler.

Intrinsics that exist (they emit the one instruction): `__fsel(a, b, c)`, `__frsqrte(x)`, `__fres(x)`,
`__fabs(x)`, `__fnabs(x)`. Ones that don't: `__psq_l`, `__psq_st`, `__ps_add`, `__ps_madd`... C compiles them
as calls to an undeclared function (a `bl` appears): never use them. `__frsqrte` on a float adds an `frsp`; a
target with `frsqrte` and no `frsp` used an inline assembly helper (below).

## 3. Written in assembly: CodeWarrior `asm`

Anything section 2 can't make was written by hand: the SDK's, NW4R's, EGG's and JSystem's vector and matrix
math. Hundreds of C attempts at such a function never match. Write it the way it was written, in one of two
forms, and pick by the shape of the target:

**A whole function in assembly**, only when the target looks hand-written: no frame the compiler builds
(no `stwu r1`/`mflr` prologue with its saves), no calls, registers used in a hand-picked order:

```c
#ifdef __MWERKS__
asm void PSVECAdd(const register Vec* a, const register Vec* b, register Vec* ab) {
    nofralloc
    psq_l   f2, 0(a), 0, 0
    psq_l   f4, 0(b), 0, 0
    ps_add  f6, f2, f4
    psq_st  f6, 0(ab), 0, 0
    psq_l   f3, 8(a), 1, 0
    psq_l   f5, 8(b), 1, 0
    ps_add  f7, f3, f5
    psq_st  f7, 8(ab), 1, 0
    blr
}
#else
void PSVECAdd(const Vec* a, const Vec* b, Vec* ab) {
    ab->x = a->x + b->x;
    ab->y = a->y + b->y;
    ab->z = a->z + b->z;
}
#endif
```

- `nofralloc`: you write every instruction, `blr` included, exactly as the target has them. Without it
  CodeWarrior adds the frame and the return itself (the Twilight Princess decomp writes its vector math so).
- Parameters marked `register` are named in the assembly (`0(a)`), or use the registers they arrive in (r3, r4,
  ... and f1, f2, ...). Copy the target's registers exactly.
- Globals by name, declared in C first (`extern const f32 lbl_8055DDF0;`): `lfs f2, lbl_8055DDF0(r2)` for small
  data (r2 or r13), `lis`/`addi` with `@ha`/`@l` for others. objdiff shows small data as `lbl_8055DDF0@sda21`:
  write `lbl_8055DDF0(r2)` instead (`@sda21` doesn't compile; `(r2)` gives the same relocation). Struct fields
  can be offsets (`8(a)`) or `Vec.z(a)`. Labels are plain names (`loop:`, `bdnz loop`); a call is `bl fn_...`,
  declared in C first.
- Checked: such a function written from the target's assembly matched byte for byte (52 of 52 bytes) where
  1,000 attempts in C had not.

**An inline helper inside a C function**, when the target is a normal compiled function (a frame, calls, the
compiler's saves) with paired-single math in the middle: the original called an `inline` helper whose body is
`asm { }`, with `register` locals the compiler allocates. Write the function in C and the helper with `asm`, as
the Twilight Princess decomp's `JMath.h` does; look in the project's headers for such helpers first:

```c
inline f32 JMAFastSqrt(register f32 input) {
#ifdef __MWERKS__
    if (input > 0.0f) {
        register f32 out;
        asm { frsqrte out, input }
        return out * input;
    }
    return input;
#else
    return input > 0.0f ? sqrtf(input) : input;
#endif
}
```

Never copy a compiled function's whole assembly into an `asm` function: code the compiler generated must come
from C (decomp projects reject it as a fake match, as they reject an empty `asm` or `asm` that nudges registers).
Only the parts that were assembly in the original are written in assembly.

## Always keep a C version (ports)

Every `asm` function and `asm { }` block goes inside `#ifdef __MWERKS__`, with the same math in plain C under
`#else`, as above (the F-Zero GX decomp keeps its paired-single headers this way). CodeWarrior builds the
byte-for-byte game from the assembly; a port to another platform builds the C. `__vec2x32float__` is
CodeWarrior's too: give such code an `#else` with two floats. The C is plain two-float arithmetic:
`ps_madd d, a, c, b` is `d0 = a0*c0 + b0; d1 = a1*c1 + b1`, `ps_muls0` multiplies both halves by c's first half,
`ps_merge10` swaps halves, `ps_sum0` adds across. A `psq_l` with W=1 loads one float (the second half is 1.0);
a nonzero I field names a GQR that converts packed integers (u8, s16 ...) to floats with a scale, used for
compressed vertex data: the C reads the integer and multiplies by that scale.
