"""PowerPC (GameCube, Wii): what decompdecomp knows about the processor itself, whatever the console.

- the relocations a match ignores the bits of, and how capstone reads its code;
- code no compiler makes (asm_reason): its first instructions, up to the first branch, read r0, r11 or r12 before
  setting them. Compiled code receives its arguments in r3-r10 and f1-f8 and never reads a scratch register it
  hasn't set; CodeWarrior's runtime helpers take theirs there: __ptmf_scall and its kin the pointer-to-member in
  r12, __save_gpr the save area in r11 (Mario Party 6's minigame modules each link their own copies).

Not a sign: instructions only assembly has (mtmsr, mtspr of a GQR...). C functions get them too, inlined from the
SDK's headers (OSInitFastCast's asm block, in HuSysInit), and an agent matches those by calling the same helpers.
"""

from __future__ import annotations

import re

import capstone

RELOC_MASKS = {  # relocation type -> (byte offset from r_offset, length, big-endian bitmask to clear)
    4: (0, 2, 0xFFFF),  # R_PPC_ADDR16_LO
    5: (0, 2, 0xFFFF),  # R_PPC_ADDR16_HI
    6: (0, 2, 0xFFFF),  # R_PPC_ADDR16_HA
    10: (0, 4, 0x03FFFFFC),  # R_PPC_REL24
    109: (0, 4, 0x001FFFFF),  # R_PPC_EMB_SDA21
}
CAPSTONE = {True: (capstone.CS_ARCH_PPC, capstone.CS_MODE_32 | capstone.CS_MODE_BIG_ENDIAN)}

_SCRATCH = (0, 11, 12)  # never an argument, never read by compiled code before it's set

# What instructions do with general registers, for the first block: opcode 31's extended opcodes by form
_X_LOAD = {23, 55, 87, 119, 279, 311, 343, 375, 534, 790, 20}  # lwzx..lhaux, lwbrx, lhbrx, lwarx: rD <- (rA|0 + rB)
_X_FLOAD = {535, 567, 599, 631}  # lfsx..lfdux: an FPR <- (rA|0 + rB)
_X_STORE = {151, 183, 215, 247, 407, 439, 662, 918, 150}  # stwx..sthux, stwbrx, sthbrx, stwcx.: rS -> (rA|0 + rB)
_X_FSTORE = {663, 695, 727, 759, 983}  # stfsx..stfdux, stfiwx: an FPR -> (rA|0 + rB)
_X_UPDATE = {55, 119, 311, 375, 567, 631, 183, 247, 439, 695, 759}  # the ...ux forms: rA is read and written
_XO_ARITH = {266, 10, 138, 234, 202, 40, 8, 136, 232, 200, 104, 235, 75, 11, 491, 459}  # rD <- rA (op rB)
_XO_ONE = {234, 202, 232, 200, 104}  # addme, addze, subfme, subfze, neg: rA only
_X_LOGIC = {28, 60, 444, 124, 316, 284, 412, 476, 24, 536, 792}  # and..sraw: rA <- rS op rB
_X_LOGIC1 = {824, 26, 922, 954}  # srawi, cntlzw, extsh, extsb: rA <- rS
_X_CACHE = {86, 54, 470, 278, 246, 1014, 982}  # dcbf, dcbst, dcbi, dcbt, dcbtst, dcbz, icbi: (rA|0 + rB)
_X_NEUTRAL = {598, 854, 512, 19}  # sync, eieio, mcrxr, mfcr (writes a GPR: see below)


def _words(code: bytes):
    for at in range(0, len(code) - 3, 4):
        yield int.from_bytes(code[at:at + 4], "big")


def _uses(w: int) -> tuple[list[int], list[int]] | None:
    """(general registers read, written) by one instruction of a function's first block; None at a branch (the
    block ends) or an instruction not known here (no verdict)."""
    op, d, a, b = w >> 26, (w >> 21) & 31, (w >> 16) & 31, (w >> 11) & 31
    base = [a] if a else []  # (rA|0): r0 there means the number 0
    if op in (14, 15):  # addi, addis (li, lis)
        return base, [d]
    if op in (7, 8, 12, 13):  # mulli, subfic, addic, addic.
        return [a], [d]
    if op in (10, 11, 3):  # cmpli, cmpi, twi
        return [a], []
    if op in (24, 25, 26, 27, 28, 29):  # ori..andis.: rA <- rS op imm
        if op == 24 and w & 0xFFFF == 0 and a == d:  # nop (ori r0,r0,0), and ori rX,rX,0
            return [], []
        return [d], [a]
    if op in (20, 21, 23):  # rlwimi (inserts into rA), rlwinm, rlwnm (shifts by rB)
        return [d] + ([a] if op == 20 else []) + ([b] if op == 23 else []), [a]
    if 32 <= op <= 47:  # integer loads and stores
        if op == 46:  # lmw rD..r31
            return base, list(range(d, 32))
        if op == 47:  # stmw rS..r31
            return list(range(d, 32)) + base, []
        update = bool(op & 1)
        addr = [a] if update else base
        if op in (36, 37, 38, 39, 44, 45):  # stores
            return [d] + addr, [a] if update else []
        return addr, [d] + ([a] if update else [])
    if 48 <= op <= 55 or op in (56, 57, 60, 61):  # float loads and stores, psq_l(u)/psq_st(u): rA only
        update = bool(op & 1)
        return ([a] if update else base), ([a] if update else [])
    if op == 4:  # paired singles; psq_lx/psq_stx(u) take rA and rB
        xo = (w >> 1) & 0x3F
        if xo in (6, 7, 38, 39):
            return ([a] if xo >= 32 else base) + [b], [a] if xo >= 32 else []
        return [], []
    if op in (59, 63):  # floating point arithmetic
        return [], []
    if op == 31:
        xo = (w >> 1) & 0x3FF
        if xo in _X_LOAD or xo in _X_FLOAD:
            upd = xo in _X_UPDATE
            return ([a] if upd else base) + [b], ([d] if xo in _X_LOAD else []) + ([a] if upd else [])
        if xo in _X_STORE or xo in _X_FSTORE:
            upd = xo in _X_UPDATE
            return ([d] if xo in _X_STORE else []) + ([a] if upd else base) + [b], [a] if upd else []
        if (w >> 1) & 0x1FF in _XO_ARITH:  # (also with OE set)
            return [a] + ([] if (w >> 1) & 0x1FF in _XO_ONE else [b]), [d]
        if xo in _X_LOGIC:
            if xo == 444 and d == b == a:  # mr rX,rX
                return [], []
            return [d, b], [a]
        if xo in _X_LOGIC1:
            return [d], [a]
        if xo in (0, 32, 4):  # cmp, cmpl, tw
            return [a, b], []
        if xo == 339:  # mfspr
            return [], [d]
        if xo in (467, 144):  # mtspr, mtcrf
            return [d], []
        if xo in _X_CACHE:
            return base + [b], []
        if xo in _X_NEUTRAL:
            return [], [d] if xo == 19 else []
        return None
    if op == 19:  # cr logic, mcrf and isync go on; bclr/bcctr and the rest end the block
        return ([], []) if (w >> 1) & 0x3FF in (0, 33, 129, 150, 193, 225, 257, 289, 417, 449) else None
    return None  # branches (b, bc), sc, a zero word, data...: the end of the block


_PS_SAVE = re.compile(r"^psq_(?:l|st)\s+f\d+,\s*-?(?:0x)?[0-9a-fA-F]+\(r1\)")
_PS_ZERO = re.compile(r"^psq_(?:l|st)\s+f\d+,\s*(?:0x)?0\(r(?:[02-9]|[12]\d|3[01])\)")
# what plain operators on CodeWarrior's __vec2x32float__ compile to (+, -, *, /; a float times a pair splats it)
_PS_FROM_C = {"ps_add", "ps_sub", "ps_mul", "ps_div", "ps_merge00", "psq_l", "psq_st", "psq_lx", "psq_stx"}


def asm_note(asm: list[str]) -> str | None:
    """What the brief says about a function's paired-single instructions (its target assembly, one instruction a
    line), or None when it has none. Three kinds, checked with CodeWarrior Wii 1.0 (guide "paired-singles"):
    psq_l/psq_st at r1 are its own saves of f14-f31 (plain C); ps_add/sub/mul/div and loads at a nonzero offset or
    indexed come from C on its __vec2x32float__ type; anything else (ps_madd, ps_muls0, ps_sum0, ps_merge10, a
    psq_l at offset 0 ...) was written in assembly. A Wii game's agents had spent thousands of attempts in C on the
    last kind."""
    saves = from_c = by_hand = 0
    for line in asm:
        text = re.sub(r"^\s*(?:[0-9a-fA-F]+:\s*)?", "", line).strip()
        op = text.split(None, 1)[0] if text else ""
        if not op.startswith(("ps_", "psq_")):
            continue
        if _PS_SAVE.match(text):
            saves += 1
        elif op in _PS_FROM_C and not _PS_ZERO.match(text):
            from_c += 1
        else:
            by_hand += 1
    if by_hand:
        return ("Paired singles: this function has paired-single instructions no C makes (only assembly writes "
                "ps_madd, ps_muls0, ps_sum0, ps_merge10, psq_l at offset 0 ...). If it's a frameless leaf, write it "
                "as a CodeWarrior asm function (nofralloc, the target's instructions); if the compiler built it "
                "(a frame, calls), write C with an inline asm { } helper for the paired-single part. Either way "
                "inside #ifdef __MWERKS__ with the same math in plain C under #else: guide(\"paired-singles\").")
    if from_c:
        return ("Paired singles: these come from C on CodeWarrior's pair type (typedef __vec2x32float__ f32x2; "
                "+ - * / on it give ps_add/ps_sub/ps_mul/ps_div; offset 0 loads as psq_lx): write C, with a "
                "two-float #else for ports. guide(\"paired-singles\").")
    if saves:
        return ("Paired singles: the psq_st/psq_l at r1 are CodeWarrior's own saves of callee-saved float registers. "
                "Write plain C; they follow how many floats live across calls.")
    return None


def asm_reason(code: bytes, big_endian: bool = True, **_facts) -> str | None:
    """Why this PowerPC function (its big-endian code, from the entry) can't come from a compiler, or None. (No
    console fact changes it.)"""
    written: set[int] = set()
    for w in _words(code):
        uses = _uses(w)
        if uses is None:
            return None
        reads, writes = uses
        for r in reads:
            if r in _SCRATCH and r not in written:
                return f"reads r{r} before setting it: compiled code receives nothing there"
        written.update(writes)
    return None


# m2c's line that starts a function: `void *fn_80012345(void *arg0, s32 arg1) {`
_M2C_SIGNATURE = r"^(?P<ret>[^\n]*?)\b{key}\((?P<params>[^()\n]*)\) \{{$"
_CPP_NAME = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*")


def method_draft(draft: str, key: str, cls: str, name: str, role: str, why: str) -> str | None:
    """m2c's draft of a function known as a method of `cls` (`role`: "virtual function 3", found from `why`), shown as
    C++: `cls::name(...)` with `this`. CodeWarrior hands a method `this` in r3, its first argument, which m2c calls
    arg0 (a pointer). None when that can't be done: no signature found, a first argument that isn't a pointer, or a
    class name that isn't a plain C++ name (a template's)."""
    found = re.search(_M2C_SIGNATURE.format(key=re.escape(key)), draft, re.M)
    if not found or not _CPP_NAME.fullmatch(cls):
        return None
    params = [p.strip() for p in found.group("params").split(",") if p.strip() not in ("", "void")]
    if not params or "*" not in params[0]:
        return None
    this = re.search(r"(\w+)\s*$", params.pop(0)).group(1)
    body = re.sub(rf"\b{re.escape(this)}\b", "this", draft[found.end():])
    note = (f"/* C++: {name} is {role} of class {cls}, found from {why}.\n"
            f"   A method gets `this` in r3: m2c called it {this}; get_class has the class. */")
    return f"{draft[:found.start()]}{note}\n{found.group('ret')}{cls}::{name}({', '.join(params)}) {{{body}"


_SAVED = range(14, 32)  # r14-r31 (and f14-f31): a function saves them before it uses them, never reads them first
_GPR_SAVES = (36, 37, 38, 39, 44, 45, 47)  # stw(u), stb(u), sth(u), stmw: with r1 as the base, saving the caller's
_LR = 8  # mtspr/mfspr's number of the link register


def piece(code: bytes, big_endian: bool = True, **_facts) -> str | None:
    """Why code an analysis took for a function of its own is the rest of the function before it, or None: its first
    block, up to the first branch, uses what only that function's code set. Compiled code never does that at its
    entry: it reads r14-r31 only after setting them (a save of them, `stw r31, 0x1c(r1)`, through r1 or the copy of it
    an aligned frame's prologue saves through, `mr r12, r1`, isn't a read; nor is stmw, which only ever saves them),
    restores them and the link register only from a frame it made (stwu r1, or stwux r1 for an aligned one), frees
    only that frame, and branches on the condition register or the count register only after setting them. Measured
    on a Wii game's program whose decomp names its 18,229 functions: an earlier rule took 18 of them for pieces (an
    aligned frame's saves, the OS's context save and load); this one takes none. (Hand-written code that breaks
    these rules is asm_reason's: ask it first.)"""
    written: set[int] = set()
    frame = {1}  # r1, and the registers that hold what r1 held at entry (mr r12, r1)
    from_frame: set[int] = set()  # registers loaded from a frame the code didn't make
    framed = linked = False
    for k, w in enumerate(_words(code)):
        op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        xo, spr = (w >> 1) & 0x3FF, ((w >> 11) & 31) << 5 | (w >> 16) & 31
        conditional = (d & 0x14) != 0x14  # BO: tests a condition or decrements the count register
        if k == 0 and (op == 16 or op == 19 and xo in (16, 528)) and conditional:
            return "it starts with a conditional branch on a condition the code before it set"
        if op == 31 and xo == 339 and spr == _LR:  # mflr
            linked = True
        if op == 31 and xo == 467 and spr == _LR and not linked and d in from_frame:  # mtlr of a saved one
            return "it gives back the link register (mtlr) it never saved: an epilogue"
        if (op == 37 or op == 31 and xo == 183) and d == 1 and a == 1:  # stwu r1 / stwux r1: its own frame
            framed = True
        if op == 14 and d == 1 and a == 1 and not framed and (w & 0xFFFF) < 0x8000 and w & 0xFFFF:
            return "it frees a stack frame (addi r1, r1) it never made"
        if a == 1 and not framed and (op == 32 and d in _SAVED or op == 46 and d in _SAVED or op == 50 and d in _SAVED):
            return f"it restores {'f' if op == 50 else 'r'}{d} from a stack frame it never made"
        uses = _uses(w)
        if uses is None:
            return None
        reads, writes = uses
        if op == 47 or op in _GPR_SAVES and a in frame:
            reads = [a]  # a save of the caller's registers: not a use of them
        for r in reads:
            if r in _SAVED and r not in written:
                return f"it reads r{r} before setting it: the code before it set it"
        for r in writes:
            if r != 1:
                frame.discard(r)
            from_frame.discard(r)
        written.update(writes)
        if op == 32 and a == 1 and not framed:
            from_frame.add(d)
        elif op == 31 and xo == 444 and d == (w >> 11) & 31 and d in frame:  # mr rA, r1
            frame.add(a)
    return None


def is_padding(code: bytes, big_endian: bool) -> bool:
    """PowerPC padding is nop = ori r0,r0,0 (0x60000000) or a zero-filled gap (0x00000000): an all-padding,
    word-aligned block is padding. The PS3 splitter treats zero words between functions as padding too."""
    if not code or len(code) % 4:
        return False
    order = "big" if big_endian else "little"
    return all(int.from_bytes(code[i:i + 4], order) in (0x60000000, 0x00000000) for i in range(0, len(code), 4))
