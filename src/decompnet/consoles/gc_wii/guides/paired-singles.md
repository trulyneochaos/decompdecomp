# Paired singles (GameCube, Wii): psq_l, psq_st and ps_* instructions

The Gekko and Broadway hold two floats in each float register and work on both at once (`ps_add`,
`ps_madd`, `ps_muls0`, `ps_merge10`, ...); `psq_l` and `psq_st` load and store such a pair. First decide which
of two kinds the target has: they need opposite answers.

## 1. Register saves: write plain C

`psq_st fN, X(r1), 0, 0` right after `stfd fN, Y(r1)` in the prologue, and `psq_l fN, X(r1), 0, 0` before
`lfd fN, Y(r1)` in the epilogue, are CodeWarrior saving and restoring a callee-saved float register (f14-f31):
`stfd` keeps only one half, so it saves both. Nothing in the source writes them. They appear when your C keeps
a float in a callee-saved register across a call; their number follows how many float values live across calls.
Write the function in ordinary C and ignore them. Don't search for intrinsics or `asm` for these.

## 2. Paired-single math: write it as CodeWarrior assembly

Any other `ps_*` instruction, and any `psq_l`/`psq_st` through a pointer (not `r1`), was written by hand in
assembly: no C, no compiler flag and no intrinsic makes CodeWarrior emit them (it has none for paired singles).
Hundreds of C attempts at such a function never match; stop trying and write it the way the original was:

**A whole function** (no frame, no calls: vector and matrix math of the SDK, NW4R, EGG, JSystem):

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

- `nofralloc`: you write every instruction, `blr` included, exactly as the target has them, and nothing is
  added. Without it CodeWarrior adds the frame and the return itself (the Twilight Princess decomp writes its
  vector math that way); use `nofralloc` when the target has no frame and you copy it whole.
- Parameters marked `register` are named in the assembly (`0(a)`), or use the registers they arrive in (r3,
  r4, ... and f1, f2, ...). Copy the target's registers exactly.
- Globals by name: `lfs f2, lbl_8055DDF0(r2)` for small data (r2 or r13), `lis`/`addi` with `@ha`/`@l` for
  others. Declare them in C first (`extern const f32 lbl_8055DDF0;`). objdiff shows small data as
  `lbl_8055DDF0@sda21`: write `lbl_8055DDF0(r2)` instead (`@sda21` doesn't compile; `(r2)` gives the same
  relocation). Struct fields can be offsets (`8(a)`) or
  `Vec.z(a)`. Labels are plain names (`loop:` and `bdnz loop`); a call is `bl fn_80123456`, declared in C first.
- Checked with this project's compiler: such a function written from the target's assembly matched byte for byte
  (52 of 52 bytes) where 1,000 attempts in C had not.

**A helper inside a C function** (a function with a frame and calls that does paired-single math in the
middle): the original inlined an assembly helper. Write that helper as an `inline` function with an `asm { }`
block and `register` locals, and call it from plain C, as the JSystem decomp's `JMath.h` does:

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

The compiler picks the registers for `register` locals, so the surrounding C still decides the allocation;
look in the project's headers for such helpers before writing one.

## Always keep a C version (ports)

Every `asm` function and every `asm { }` block goes inside `#ifdef __MWERKS__`, with the same math in plain C
under `#else`, as above. CodeWarrior builds the byte-for-byte game from the assembly; a port to another platform
builds the C. Without the `#else` the file can't be ported. The C is plain two-float arithmetic:
`ps_madd d, a, c, b` is `d0 = a0*c0 + b0; d1 = a1*c1 + b1`, `ps_muls0` multiplies both halves by c's first
half, `ps_merge10` swaps halves, `ps_sum0` adds across. A `psq_l` with W=1 loads one float (the second half is
1.0); a nonzero I field names a GQR that converts packed integers (u8, s16 ...) to floats with a scale, used for
compressed vertex data: the C reads the integer and multiplies by that scale.

## Not a fake match

Assembly that is the original's instructions, for code the original wrote in assembly, is how the SDK and
middleware were written; the community decomps match them the same way. What stays a fake match: an empty
`asm`, or `asm` used to nudge registers or ordering in code that was C. Write in assembly only the paired-single
parts (and the few other instructions C can't express, like `mtspr` to a GQR); everything else stays C.
