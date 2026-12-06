"""PowerPC (GameCube, Wii: CodeWarrior's code): what a function does with pointers, for the struct layouts of
structs.py and the fields and vtables of classes.py.

One pass in address order, as arch/mips_fields.py does: branches aren't followed, so what a register holds is known
until an instruction overwrites it or a call clobbers it (r0, r3-r12). A register holds a pointer (a structs term)
plus a constant (`addi r31, r3, 0x40` points 0x40 into r3's struct), or a number being built (`lis r4, 0x8030` then
`addi r0, r4, -0x1234`: a global's address). Where pointers come from:
- the arguments, r3 to r10 at entry ((ARGUMENT, 0) is r3: a method's `this` too);
- a word loaded from a pointer (the field: the struct it points to), a global's address (lis/addi or lis/ori, and the
  small data CodeWarrior reaches through r13 and r2: `lwz r3, -0x7FF0(r13)`), what a call returns in r3.
What it records: every load and store through such a pointer, with its width and kind (lha: signed, lhz: unsigned,
lfs: a float), indexed ones (lwzx) read as the element's first; the pointers in r3-r10 at each call (bl, and a b out of
the function: a tail call); what r3 holds at each blr; pointers stored into fields (a constructor's vtable is one: the
vtable is a global, stored at the object's vtable pointer, which CodeWarrior often doesn't put at offset 0); a pointer
kept in the frame and loaded back; walks (a pointer moved along inside a loop).

The code is read at its own address, so the addresses it builds are the program's: `relocs` (offset, type, address),
where a caller has them (an object's), only name what a call's target is when the code says nothing yet (0 in a
`bl` of an object).
"""

from __future__ import annotations

import struct
from collections.abc import Callable

from ..structs import ARGUMENT, CALL, FIELD, GLOBAL, RETURNED, Facts

ARGUMENTS = range(3, 11)  # r3-r10
CALLER_SAVED = (0, *range(3, 13))
SP, SDA2, SDA = 1, 2, 13
R_PPC_REL24 = 10
# loads and stores (opcode -> bytes, kind, updates rA); a store's kind "" says no sign
LOADS = {32: (4, "", False), 33: (4, "", True), 34: (1, "u8", False), 35: (1, "u8", True), 40: (2, "u16", False),
         41: (2, "u16", True), 42: (2, "s16", False), 43: (2, "s16", True), 48: (4, "f32", False),
         49: (4, "f32", True), 50: (8, "f64", False), 51: (8, "f64", True)}
STORES = {36: (4, "", False), 37: (4, "", True), 38: (1, "", False), 39: (1, "", True), 44: (2, "", False),
          45: (2, "", True), 52: (4, "f32", False), 53: (4, "f32", True), 54: (8, "f64", False), 55: (8, "f64", True)}
FLOAT_LOADS = range(48, 52)  # their rD is a float register
X_LOADS = {23: (4, ""), 87: (1, "u8"), 279: (2, "u16"), 343: (2, "s16"), 535: (4, "f32"), 599: (8, "f64")}
X_STORES = {151: (4, ""), 215: (1, ""), 407: (2, ""), 663: (4, "f32"), 727: (8, "f64")}
X_FLOAT = {535, 599, 663, 727}


def _signed(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _destination(w: int) -> int | None:
    """The general register an instruction writes that isn't handled on its own, if any (rD of most, rA of the
    logical and rotate forms)."""
    op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
    if op in (7, 8, 12, 13, 14, 15) or 32 <= op <= 47 and op in LOADS or op == 46:
        return d
    if op in (20, 21, 23, 24, 25, 26, 27, 28, 29):
        return a
    if op == 31:
        xo = (w >> 1) & 0x3FF
        if xo in (28, 60, 444, 124, 316, 284, 412, 476, 24, 536, 792, 824, 26, 922, 954):  # logic, shifts: rA
            return a
        if xo in X_FLOAT or xo in X_STORES or xo in (0, 32, 4, 467, 144, 86, 54, 470, 278, 246, 1014, 982, 598, 854):
            return None  # float loads, stores, compares, mtspr, cache operations, sync: no general register
        return d
    return None


def read_facts(vram: int, code: bytes, relocs: list, big_endian: bool = True,
               datum: Callable[[int], int | None] = lambda a: None, sda: tuple[int, int] = (0, 0)) -> Facts:
    """What the function at `vram` does with pointers. `datum(address)`: where the global containing an address starts,
    None when it's no data (code, a number); `sda`: the program's small data bases (r13's _SDA_BASE_, r2's
    _SDA2_BASE_; 0 where unknown)."""
    n = len(code) // 4
    words = struct.unpack(f">{n}I", code[:n * 4])
    targets = {off // 4: addr for off, rtype, addr in relocs if rtype == R_PPC_REL24}
    bases = {SDA: sda[0], SDA2: sda[1]}

    def global_at(addr: int) -> tuple[tuple, int] | None:
        start = datum(addr & 0xFFFFFFFF)
        return None if start is None else ((GLOBAL, start), (addr & 0xFFFFFFFF) - start)

    loops = []
    for k, w in enumerate(words):
        op = w >> 26
        if op == 16 and not w & 3:
            target = k + (_signed(w & 0xFFFC) >> 2)
        elif op == 18 and not w & 3:
            li = w & 0x03FFFFFC
            target = k + ((li - (1 << 26) if li & 0x02000000 else li) >> 2)
        else:
            continue
        if 0 <= target <= k:
            loops.append((target, k))

    def in_loop(k: int) -> bool:
        return any(first <= k <= last for first, last in loops)

    regs: dict[int, tuple[tuple, int]] = {r: ((ARGUMENT, r - 3), 0) for r in ARGUMENTS}
    numbers: dict[int, int] = {}  # registers holding a number being built (lis): its value
    stack: dict[int, tuple[tuple, int]] = {}  # offset from r1 at entry -> the pointer kept there
    saved: dict[int, int] = {}  # offset from r1 at entry -> the register its caller's value was saved from
    sp: int | None = 0  # where r1 points, from where it pointed at entry
    out = Facts()
    end = vram + 4 * n

    def place(a: int, disp: int) -> tuple | None:
        """(term, offset) or ("stack", offset) that rA + disp is."""
        if a == SP:
            return None if sp is None else ("stack", sp + disp)
        if a in regs:
            term, delta = regs[a]
            return term, delta + disp
        if a in numbers:
            return global_at(numbers[a] + disp)
        if a in bases and bases[a]:
            return global_at(bases[a] + disp)
        if a == 0:
            return global_at(disp & 0xFFFF)
        return None

    def put(d: int, value) -> None:
        regs.pop(d, None)
        numbers.pop(d, None)
        if value is not None:
            regs[d] = value

    def call(k: int, callee: int | None, tail: bool) -> None:
        if callee is not None:
            out.calls += [(callee, r - 3, regs[r][0]) for r in ARGUMENTS if r in regs and regs[r][1] == 0]
            result = (CALL, 4 * k, callee)
            out.calls.append((callee, RETURNED, result))
            if tail:
                out.returns.append(result)
        for r in CALLER_SAVED:
            put(r, None)
        if callee is not None and not tail:
            regs[3] = ((CALL, 4 * k, callee), 0)

    for k, w in enumerate(words):
        op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        imm = _signed(w & 0xFFFF)
        if op in LOADS or op in STORES:
            size, kind, update = LOADS.get(op) or STORES[op]
            where = place(a, imm)
            restore = False
            value = None
            if where is not None and where[0] == "stack":
                if op in STORES:
                    if op == 37 and a == SP:  # stwu r1: the frame
                        pass
                    elif d in regs and op not in range(52, 56):
                        stack[where[1]] = regs[d]
                    else:
                        stack.pop(where[1], None)
                        if op not in range(52, 56):
                            saved.setdefault(where[1], d)
                elif op not in FLOAT_LOADS:
                    value = stack.get(where[1])
                    restore = value is None and saved.get(where[1]) == d  # the caller's value back
            elif where is not None:
                out.accesses.append((where[0], where[1], size, kind))
                if op == 36 and d in regs and regs[d][1] == 0:  # stw of a pointer: the field's type is its own
                    out.stores.append((where[0], where[1], regs[d][0]))
                if op in (32, 33):
                    value = ((FIELD, where[0], where[1]), 0)
            if update:
                if a == SP:
                    sp = None if sp is None else sp + imm
                elif a in regs:
                    term, delta = regs[a]
                    if in_loop(k):
                        out.walked.add(term)
                    put(a, (term, delta + imm))
                else:
                    put(a, None)
            if op in LOADS and op not in FLOAT_LOADS and not restore:
                put(d, value)
            continue
        if op in (46, 47):  # lmw, stmw: the caller's registers, saved and given back
            slots = {r: sp + imm + 4 * (r - d) for r in range(d, 32)} if a == SP and sp is not None else {}
            if op == 47:
                for r, slot in slots.items():
                    saved.setdefault(slot, r)
            elif not slots or any(saved.get(slot) != r for r, slot in slots.items()):
                for r in range(d, 32):
                    put(r, None)
            continue
        if op == 15 and a == 0:  # lis
            put(d, None)
            numbers[d] = (imm << 16) & 0xFFFFFFFF
            continue
        if op == 14:  # addi (li when rA is 0)
            if a == 0:
                put(d, None)
                numbers[d] = imm & 0xFFFFFFFF
            elif a == SP and d == SP:
                sp = None if sp is None else sp + imm
            elif a in numbers:
                built = (numbers[a] + imm) & 0xFFFFFFFF
                put(d, global_at(built))
                if d not in regs:
                    numbers[d] = built
            elif a in bases and bases[a]:
                put(d, global_at(bases[a] + imm))
            elif a in regs:
                term, delta = regs[a]
                if d == a and in_loop(k):
                    out.walked.add(term)
                    put(d, (term, delta))  # (the same place in the next element)
                else:
                    put(d, (term, delta + imm))
            else:
                put(d, None)
            continue
        if op == 24 and d in numbers:  # ori rA, rS, lo: lis/ori
            built = numbers[d] | (w & 0xFFFF)
            put(a, global_at(built))
            if a not in regs:
                numbers[a] = built
            continue
        if op == 31:
            xo = (w >> 1) & 0x3FF
            b = (w >> 11) & 31
            if xo == 444 and d == b:  # mr rA, rS
                value, number = regs.get(d), numbers.get(d)
                put(a, value)
                if number is not None:
                    numbers[a] = number
                continue
            if xo in X_LOADS or xo in X_STORES:  # base + index: the element, read as the first
                size, kind = X_LOADS.get(xo) or X_STORES[xo]
                pointer = [r for r in (a, b) if r in regs]
                if len(pointer) == 1:
                    term, delta = regs[pointer[0]]
                    out.accesses.append((term, delta, size, kind))
                if xo in X_LOADS and xo not in X_FLOAT:
                    put(d, None)
                continue
            if xo == 266:  # add rD, rA, rB: a base and an index
                pointer = [r for r in (a, b) if r in regs]
                put(d, regs[pointer[0]] if len(pointer) == 1 else None)
                continue
        if op == 18:  # b, bl
            li = w & 0x03FFFFFC
            target = (li - (1 << 26) if li & 0x02000000 else li) + (0 if w & 2 else vram + 4 * k)
            if k in targets and (li == 0 or not vram <= target < end):
                target = targets[k]
            if w & 1:
                call(k, target, False)
            elif not vram <= target < end:  # a branch out of the function: a tail call
                call(k, target, True)
            continue
        if op == 19:
            xo = (w >> 1) & 0x3FF
            if xo == 16 and not w & 1:  # blr (and a conditional one): a return
                if 3 in regs and regs[3][1] == 0:
                    out.returns.append(regs[3][0])
            elif w & 1:  # bctrl, blrl: a call through a pointer
                call(k, None, False)
            continue
        if op == 16 and w & 1:  # bcl: a call
            call(k, None, False)
            continue
        target = _destination(w)
        if target is not None:
            if target == SP:
                sp = None
            put(target, None)
    return out


def sda_bases(code: bytes, vram: int) -> tuple[int, int]:
    """(r13's base, r2's) as the program's start-up code sets them (`lis r13, hi` then `ori r13, r13, lo` or
    `addi`, in __init_registers); 0 where it doesn't say."""
    n = len(code) // 4
    words = struct.unpack(f">{n}I", code[:n * 4])
    found = {}
    for k, w in enumerate(words[:-1]):
        op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        if op != 15 or a != 0 or d not in (SDA, SDA2) or d in found:
            continue
        nxt = words[k + 1]
        nop, nd, na = nxt >> 26, (nxt >> 21) & 31, (nxt >> 16) & 31
        hi = (w & 0xFFFF) << 16
        if nop == 24 and nd == d and na == d:
            found[d] = hi | (nxt & 0xFFFF)
        elif nop == 14 and nd == d and na == d:
            found[d] = (hi + _signed(nxt & 0xFFFF)) & 0xFFFFFFFF
    return found.get(SDA, 0), found.get(SDA2, 0)


def built_addresses(code: bytes, sda: tuple[int, int] = (0, 0)) -> set[int]:
    """The addresses a function builds in a register: `lis` then `addi` or `ori` (a string's address passed to an
    assert, consoles/gc_wii/sourcenames.py), and `addi` from r13 or r2, the small data bases `sda` (r13's, r2's; 0
    where unknown). Branches aren't followed: a register's `lis` holds until something else writes it or a call
    clobbers it."""
    n = len(code) // 4
    bases = {r: base for r, base in ((SDA, sda[0]), (SDA2, sda[1])) if base}
    high: dict[int, int] = {}  # registers holding a lis: its value
    out: set[int] = set()
    for w in struct.unpack(f">{n}I", code[:n * 4]):
        op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        if op == 15 and a == 0:  # lis rD, hi
            high[d] = (w & 0xFFFF) << 16
            continue
        if op == 14 and a in high:  # addi rD, rA, lo
            out.add((high[a] + _signed(w & 0xFFFF)) & 0xFFFFFFFF)
        elif op == 14 and a in bases and a not in high:  # addi rD, r13, lo
            out.add((bases[a] + _signed(w & 0xFFFF)) & 0xFFFFFFFF)
        elif op == 24 and d in high:  # ori rA, rS, lo (rS is the first register here)
            out.add(high[d] | (w & 0xFFFF))
        if op == 18 and w & 1:  # bl: the callee may change r0 and r3-r12
            for r in CALLER_SAVED:
                high.pop(r, None)
            continue
        written = _destination(w)
        if written is not None:
            high.pop(written, None)
    return out
