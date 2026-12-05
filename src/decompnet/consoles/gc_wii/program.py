"""A GameCube or Wii project's C++ classes and struct layouts, read from the game's main program (its DOL) with the
names dtk's symbols.txt gives its functions and data: what get_class, guess_struct, the briefs and the drafts shown as
`Class::method` read (Console.classes, Console.structs).

What each function does with pointers is arch/ppc_fields.py's, read once for both (structs.recover, then
classes.from_facts). A CodeWarrior vtable is two words, then the virtual functions: the first word points to the
class's run-time type information when the game was built with it (-RTTI on), whose first word is the class's name
("JKRHeap", "nw4r::ut::List"); a class is named after that, else after its vtable's symbol where the project has a
real one (__vt__7JKRHeap), else Class_<vtable's address>. The REL modules' code isn't read yet: their addresses are
their sections' offsets until the game loads them (ROADMAP.md).
"""

from __future__ import annotations

import bisect
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from ... import classes, structs
from ...arch import ppc_fields

TEXT_SECTIONS = 7  # a DOL's first seven sections are code, the eleven after them data
VTABLE_HEADER = 8  # CodeWarrior's: the type information's address and `this`'s adjustment, then the functions
MAX_NAME = 256
_AUTO = re.compile(r"^(?:fn|lbl|func|D|jumptable|gap|@\w+)_")  # names an analysis made up, not the game's
_MANGLED_VTABLE = re.compile(r"^__vt__(?:Q\d)?(\d+)(\w+)$")
_FOUND: dict[tuple, tuple[classes.Classes, structs.Structs]] = {}
_FACTS: dict[tuple, dict[int, structs.Facts]] = {}


@dataclass
class Program:
    dol: bytes
    sections: list[tuple[int, int, int, bool]]  # (address, size, file offset, code)
    functions: list[tuple[int, int, str]]  # (address, size, name): the program's, from symbols.txt
    objects: list[tuple[int, int, str]] = field(default_factory=list)  # data symbols (address, size, name), sorted
    sda: tuple[int, int] = (0, 0)

    def read(self, addr: int, n: int) -> bytes | None:
        """Up to `n` bytes of the program at `addr` (to its section's end); None where no section is."""
        for start, size, offset, _ in self.sections:
            if start <= addr < start + size:
                at = offset + addr - start
                return self.dol[at:at + min(n, start + size - addr)]
        return None

    def code(self, addr: int) -> bool:
        return any(start <= addr < start + size and is_code for start, size, _, is_code in self.sections)

    def datum(self, addr: int) -> int | None:
        """Where the global holding `addr` starts: a data symbol's start, else the address itself where it's data
        no symbol covers; None for code, or what isn't the program's (a number)."""
        if not any(start <= addr < start + size and not is_code for start, size, _, is_code in self.sections):
            return None
        k = bisect.bisect_right(self.objects, (addr, 1 << 32)) - 1
        if k >= 0:
            start, size, _ = self.objects[k]
            if start <= addr < start + max(size, 1):
                return start
        return addr


def load(root: Path, version: str) -> Program | None:
    """The project's main program and its symbols, or None without both."""
    from . import scratch, sdklib

    dol = scratch.game_dol(root, version)
    path = root / "config" / version / "symbols.txt"
    if not dol or not path.is_file():
        return None
    offsets, addresses, sizes = (struct.unpack_from(">18I", dol, at) for at in (0, 0x48, 0x90))
    sections = [(a, s, o, i < TEXT_SECTIONS) for i, (o, a, s) in enumerate(zip(offsets, addresses, sizes)) if s]
    prog = Program(dol, sections, [])
    for sym in sdklib.symbols(path):
        if sym.function and sym.size and prog.code(sym.addr):
            prog.functions.append((sym.addr, sym.size, sym.name))
        elif not sym.function and not prog.code(sym.addr):
            prog.objects.append((sym.addr, sym.size, sym.name))
    prog.functions.sort()
    prog.objects.sort()
    first = min((s for s in sections if s[3]), default=None)
    if first is not None:  # __init_registers sets r2 and r13, in .init or early .text
        prog.sda = ppc_fields.sda_bases(prog.read(first[0], 0x40000) or b"", first[0])
    return prog


def _rtti_name(prog: Program, vtable: int) -> str | None:
    """The class's name from its vtable's type information, where the game was built with it."""
    def word(addr: int) -> int | None:
        data = prog.read(addr, 4)
        return struct.unpack(">I", data)[0] if data and len(data) == 4 else None
    rtti = word(vtable)
    name_at = word(rtti) if rtti and prog.datum(rtti) is not None else None
    raw = prog.read(name_at, MAX_NAME) if name_at and prog.datum(name_at) is not None else None
    name = raw.split(b"\0", 1)[0].decode("ascii", "replace") if raw and b"\0" in raw else ""
    return name if re.fullmatch(r"[A-Za-z_][\w:<>, *&]*", name) else None


def _vtable_name(symbol: str) -> str | None:
    """A class's name from its vtable's symbol, where the project has a real one: CodeWarrior's __vt__7JKRHeap, or a
    nested class's __vt__Q29CPackInfo16PACK_INFO_ACCESS (CPackInfo::PACK_INFO_ACCESS, which RTTI calls by its own
    name alone)."""
    m = _MANGLED_VTABLE.match(symbol)
    if not m:
        return None
    rest = symbol[len("__vt__"):]
    q = re.match(r"Q(\d)", rest)
    count = int(q.group(1)) if q else 1
    rest = rest[2:] if q else rest
    parts = []
    for _ in range(count):
        n = re.match(r"\d+", rest)
        if not n or len(rest) < len(n.group()) + int(n.group()):
            return None
        parts.append(rest[len(n.group()):len(n.group()) + int(n.group())])
        rest = rest[len(n.group()) + int(n.group()):]
    return "::".join(parts) if not rest else None


def _read(root: Path, version: str) -> tuple[classes.Classes, structs.Structs] | None:
    try:
        sym = root / "config" / version / "symbols.txt"
        key = (str(root), version, sym.stat().st_mtime_ns)
    except OSError:
        return None
    if key in _FOUND:
        return _FOUND[key]
    prog = load(root, version)
    if prog is None:
        return None
    code_key = (str(root), version, hash(tuple((a, s) for a, s, _ in prog.functions)), hash(prog.dol))
    if code_key not in _FACTS:  # (renames keep them: polishing renames a function at a time)
        _FACTS.clear()
        _FACTS[code_key] = {}
    facts = _FACTS[code_key]

    def read(addr: int, code: bytes, relocs: list, datum) -> structs.Facts:
        if addr not in facts:
            facts[addr] = ppc_fields.read_facts(addr, code, relocs, datum=datum, sda=prog.sda)
        return facts[addr]

    layouts = structs.recover(((a, prog.read(a, s) or b"", []) for a, s, _ in prog.functions), read, prog.datum)
    found = classes.from_facts(facts, prog.read, (structs.ARGUMENT, 0), header=VTABLE_HEADER, big_endian=True)
    labels = {a: name for a, _, name in prog.functions}
    data = {a: name for a, _, name in prog.objects}
    rtti = False
    for vt in found.by_vtable:
        own_rtti = _rtti_name(prog, vt)
        name = _vtable_name(data.get(vt, "")) or own_rtti
        rtti |= own_rtti is not None
        own = data.get(vt) if vt in data and not _AUTO.match(data[vt]) else None
        found.names[vt] = found.labels[vt] = name or own or f"Class_{vt:08X}"
    found.found_from = "the vtables constructors store" + (" and CodeWarrior's run-time type information" if rtti else "")
    for a, _, name in prog.functions:
        found.labels.setdefault(a, name)
        found.symbols[name] = a
    layouts.labels = {**data, **labels}
    layouts.symbols = found.symbols
    _FOUND.clear()
    _FOUND[key] = (found, layouts)
    return found, layouts


def classes_for(root: Path, version: str) -> classes.Classes | None:
    read = _read(root, version)
    return read[0] if read else None


def structs_for(root: Path, version: str) -> structs.Structs | None:
    read = _read(root, version)
    return read[1] if read else None
