"""The game's own source file names, from the asserts and error messages compiled into its program: CodeWarrior's
`__FILE__` is a string in the program's data ("CScene.cpp", "D:\\game\\src\\CScene.cpp"), and every function that
asserts passes its address. A function that builds one file's string is that file's; the code from the first such
function to the last is that file's too, unless another file's function is inside it.

The import (scratch.py) names the program's source files after them before any C is written: decomp-toolkit's
analysis splits the program into stretches of code (2,177 for a Wii game's 18,229 functions), so a named file is cut
out of the stretches it's in at its first function's start and at the function after its last, and the code around
it keeps stand-ins (src/auto/text_<address>.c). A Wii game with no symbols named 157 files this way: about 90 of its
own and the NW4R middleware's. scratch.create checks the game still rebuilds byte for byte, and goes back to the
stand-ins if it doesn't. REL modules aren't read yet: their code is linked at offsets until the game loads them, so
the addresses it builds aren't their strings' (ROADMAP.md).
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

from ...arch import ppc_fields
from .program import Program

# The last part of a path, a C or C++ source file's name (assert messages print __FILE__ as it was compiled)
_FILE = re.compile(r"([A-Za-z0-9_][\w.-]*)\.(?:c|cpp|cp|cc|cxx)$", re.I)
MAX_PATH = 260  # bytes: a longer string is no path
FOLDER = "game"


@dataclass
class Named:
    name: str  # the file's name as the program has it (CScene.cpp)
    functions: list[int]  # the starts of the functions that build its string
    start: int  # from the first one's start
    end: int  # to the last one's end

    @property
    def source(self) -> str:
        """Its source file in the project: game/<name>.c (C like every source file the import makes; an agent writing
        C++ changes that as for any other file)."""
        return f"{FOLDER}/{re.sub(r'[.](?:c|cpp|cp|cc|cxx)$', '', self.name, flags=re.I)}.c"


def file_name(prog: Program, addr: int) -> str | None:
    """The source file's name when the string at `addr` in the program's data is a path to one."""
    if prog.code(addr) or prog.datum(addr) is None:
        return None
    data = (prog.read(addr, MAX_PATH + 1) or b"").split(b"\0", 1)
    if len(data) < 2 or not 3 <= len(data[0]) <= MAX_PATH or not all(0x20 <= c < 0x7F for c in data[0]):
        return None
    f = _FILE.fullmatch(data[0].decode("ascii").replace("\\", "/").rsplit("/", 1)[-1])
    return f.group(0) if f else None


def named_files(prog: Program) -> list[Named]:
    """Each file some function names, in address order, with the stretch of code from its first function to its
    last."""
    names: dict[int, str | None] = {}
    by_file: dict[str, list[tuple[int, int]]] = {}
    for addr, size, _ in prog.functions:
        found = set()
        for a in ppc_fields.built_addresses(prog.read(addr, size) or b"", prog.sda):
            if a not in names:
                names[a] = file_name(prog, a)
            if names[a]:
                found.add(names[a])
        for name in found:
            by_file.setdefault(name, []).append((addr, size))
    return sorted((Named(name, [a for a, _ in fns], min(a for a, _ in fns), max(a + s for a, s in fns))
                   for name, fns in by_file.items()), key=lambda f: (f.start, f.name))


def inside(start: int, end: int, files: list[Named], own: Named | None = None) -> list[str]:
    """The other files with a function between start and end."""
    return [f.name for f in files if f is not own and any(start <= a < end for a in f.functions)]


Piece = tuple[str | None, int, int, str, str | None]  # (module, start, end, section, named file's source or None)


def pieces(units: list[tuple[str | None, int, int, str]], files: list[Named], starts: list[int]) -> list[Piece]:
    """The import's code units (scratch._code_units: module, start, end, section), cut so each named file is a piece
    of its own: from its first function to the next function after its last (`starts`: every function's start, so the
    alignment padding after a function stays with it), over as many units as it spans when they follow one another in
    one section. Left out: a file whose stretch holds another file's function (a function that names two files leaves
    both out), and the second of two files whose names differ only in case (CScene.cpp, cscene.cpp), which can't both
    be files on Windows. The rest of each unit stays a piece of its own, unnamed."""
    program = [u for u in units if u[0] is None]
    spans: list[tuple[int, int, str]] = []
    used: set[str] = set()
    for f in files:
        if f.source.lower() in used or inside(f.start, f.end, files, f):
            continue
        mine = [u for u in program if u[1] < f.end and u[2] > f.start]
        if not mine or mine[0][1] > f.start or any(u[3] != mine[0][3] for u in mine) \
                or any(a[2] != b[1] for a, b in zip(mine, mine[1:])):
            continue
        k = bisect.bisect_left(starts, f.end)
        end = min(starts[k] if k < len(starts) else mine[-1][2], mine[-1][2])
        if any(s < end and f.start < e for s, e, _ in spans):
            continue
        spans.append((f.start, end, f.source))
        used.add(f.source.lower())
    spans.sort()
    out: list[Piece] = []
    for module, start, end, section in units:
        cuts = [start, end] if module is not None else sorted({start, end, *(x for s, e, _ in spans for x in (s, e)
                                                                              if start < x < end)})
        for a, b in zip(cuts, cuts[1:]):
            name = None if module is not None else next((n for s, e, n in spans if s <= a and b <= e), None)
            if name and out and out[-1][4] == name and out[-1][2] == a:  # the same file, over the next unit
                out[-1] = (*out[-1][:2], b, section, name)
            else:
                out.append((module, a, b, section, name))
    return out
