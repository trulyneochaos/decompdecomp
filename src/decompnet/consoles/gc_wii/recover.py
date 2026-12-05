"""A GameCube or Wii project's functions as dtk's config says them, and the changes to them agents agree on or a newer
analysis makes: where a function ends (report_boundary), two functions that are one (join_functions), and the pieces
of functions dtk's analysis cut off, joined back (merge_pieces, arch/ppc.py's `piece`).

dtk reads config/<version>/symbols.txt (and each module's, config/<version>/rels/<module>/symbols.txt) as the game's
known symbols and keeps them: a function's line there, `fn_80012345 = .text:0x80012345; // type:function size:0x40`,
is its extent in every build after. So a change here is a change of those lines; the project's next build splits the
game again with them, and forkengine.reanalyse keeps the change only if the game still rebuilds byte for byte. A
module's addresses are offsets in its sections, as its symbols.txt has them. Source files keep their ranges
(splits.txt): a join across two of them is refused, and a cut leaves the rest in its function's file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ...arch import ppc
from ...forks import dtksplits
from ...forks.project import ForkError

_LINE = re.compile(r"^(?P<name>\S+)(?P<eq>\s*=\s*)(?P<section>[^:\s]+):0x(?P<addr>[0-9A-Fa-f]+);(?P<rest>.*)$")
_SIZE = re.compile(r"\bsize:0x([0-9A-Fa-f]+)")
WORD = 4
MAIN = ""  # the program's module name here (a REL module has its own)


@dataclass
class Function:
    name: str
    section: str
    addr: int
    size: int
    module: str  # MAIN, or the REL module's name (its folder in config/<version>/rels/)
    path: Path  # the symbols.txt that says it
    line: int  # its line there


def symbol_files(root: Path, version: str) -> list[tuple[str, Path]]:
    """(module, symbols.txt) of the program and of each module."""
    base = root / "config" / version
    out = [(MAIN, base / "symbols.txt")] if (base / "symbols.txt").is_file() else []
    return out + [(p.parent.name, p) for p in sorted((base / "rels").glob("*/symbols.txt"))]


def _read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    tmp.replace(path)


def functions(root: Path, version: str) -> list[Function]:
    """Every function the config gives an extent, by module, then section, then address."""
    out = []
    for module, path in symbol_files(root, version):
        for i, line in enumerate(_read(path).splitlines()):
            m = _LINE.match(line)
            size = _SIZE.search(m.group("rest")) if m else None
            if m and "type:function" in m.group("rest") and size:
                out.append(Function(m.group("name"), m.group("section"), int(m.group("addr"), 16),
                                    int(size.group(1), 16), module, path, i))
    return sorted(out, key=lambda f: (f.module, f.section, f.addr))


def find(root: Path, version: str, name: str) -> Function | None:
    return next((f for f in functions(root, version) if f.name == name), None)


def function_extent(root: Path, version: str, name: str) -> tuple[int, int] | None:
    """(address, size) of a function by its symbol: in a module, the offset in its section."""
    f = find(root, version, name)
    return (f.addr, f.size) if f else None


def _set_lines(path: Path, changes: dict[int, str | None], added: list[str] = ()) -> None:
    """symbols.txt with lines replaced (None: removed) and lines added at the end, its line endings kept."""
    text = _read(path)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    for i, new in changes.items():
        lines[i] = new
    lines = [ln for ln in lines if ln is not None] + list(added)
    _write(path, newline.join(lines) + newline)


def _with_size(path: Path, line: int, size: int) -> str:
    text = _read(path).splitlines()[line]
    return _SIZE.sub(f"size:0x{size:X}", text, count=1)


def _file_of(root: Path, version: str, f: Function) -> str | None:
    """The source file whose range holds a function's start (splits.txt: the program's, or its module's)."""
    base = root / "config" / version
    path = base / "splits.txt" if f.module == MAIN else base / "rels" / f.module / "splits.txt"
    try:
        splits = dtksplits.Splits.parse(_read(path))
    except OSError:
        return None
    for unit in splits.files:
        start, end = unit.sections.get(f.section, (None, None))
        if start is not None and start <= f.addr < end:
            return unit.name
    return None


def _set_aside(root: Path, version: str, name: str, why: str) -> None:
    from . import sdklib

    aside = sdklib._load_aside(root, version)
    aside[name] = why
    sdklib._save_aside(root, version, aside)


def cut_function(root: Path, version: str, name: str, at: int, keep: set[str] = frozenset(), why: str = "",
                 code: bytes | None = None) -> str:
    """End `name` at `at` (agents agreed it runs on past its end): the rest becomes a function of its own at `at`, in
    the same source file, open to agents when it reads as code (the analysis merged two functions), else set aside
    with `why` (data, leftovers). `code`: the rest's bytes, where the project has them (the program's: a module's
    aren't read here, and its rest is taken for code). Not a matched function (`keep`). Returns what changed."""
    f = find(root, version, name)
    if f is None:
        raise ForkError(f"{name} isn't one of the game's functions")
    if name in keep:
        raise ForkError(f"{name} is matched: its end is proven")
    if not f.addr < at < f.addr + f.size:
        raise ForkError(f"0x{at:08X} isn't inside {name} (0x{f.addr:08X}, {f.size} bytes)")
    if (at - f.addr) % WORD:
        raise ForkError(f"0x{at:08X} isn't where one of {name}'s instructions ends (they're {WORD} bytes each)")
    rest = f.addr + f.size - at
    if code is not None and ppc.is_padding(code, True):
        raise ForkError(f"what follows 0x{at:08X} is alignment padding: it's part of {name}")
    taken = {g.name for g in functions(root, version)}
    tail = f"fn_{at:08X}" if f.module == MAIN else f"fn_{f.module}_{at:08X}"
    while tail in taken:
        tail += "_"
    # a non-code tail is still a function to dtk (it's in .text): set aside, it's nobody's work and no progress's
    is_code = not _not_code(code, why)
    _set_lines(f.path, {f.line: _with_size(f.path, f.line, at - f.addr)},
               [f"{tail} = {f.section}:0x{at:08X}; // type:function size:0x{rest:X} scope:global"])
    if not is_code:
        _set_aside(root, version, tail, f"not code (cut off {name} by agents): {why}" if why else
                   f"not code (cut off {name})")
    return (f"{name} ends at 0x{at:08X}; the {rest} bytes after it are {tail}, "
            + ("a function of its own" if is_code else "set aside as not code"))


_DATA_WORDS = re.compile(r"\b(data|tables?|strings?|constants?|floats?|literals?|leftovers?|pool|bytes)\b", re.I)


def _not_code(code: bytes | None, why: str) -> bool:
    """Whether a cut-off tail isn't code: a word in its first four no instruction is, or the agents who agreed on the
    cut said it's data (a table, strings, constants) and not another function. Most words of data read as some
    PowerPC instruction (a float's 0x3F800000 is `lis r28, 0`), so the bytes alone rarely say."""
    if code:
        import capstone

        md = capstone.Cs(*ppc.CAPSTONE[True])
        if sum(4 for _ in md.disasm_lite(code[:4 * WORD], 0)) < min(len(code), 4 * WORD):
            return True
    return bool(_DATA_WORDS.search(why)) and not re.search(r"\bfunctions?\b", why, re.I)


def join_functions(root: Path, version: str, first: str, last: str, keep: set[str] = frozenset()) -> str:
    """Make one function of `first`, `last` and every function between them (agents agreed the analysis cut it): the
    first's extent runs to the last's end, and the others' symbols go (dtk labels what still branches there). Refused
    for a matched function, for two that aren't in one section of one module, with a gap of more than padding between
    them, or in two source files. Returns what changed."""
    fns = functions(root, version)
    a = next((f for f in fns if f.name == first), None)
    b = next((f for f in fns if f.name == last), None)
    if a is None or b is None:
        raise ForkError(f"{first if a is None else last} isn't one of the game's functions")
    if (a.module, a.section) != (b.module, b.section):
        raise ForkError(f"{first} and {last} aren't in the same part of the game (section or module)")
    a, b = sorted((a, b), key=lambda f: f.addr)
    if a.addr == b.addr:
        raise ForkError("name two different functions")
    inside = [f for f in fns if (f.module, f.section) == (a.module, a.section) and a.addr < f.addr <= b.addr]
    if bad := [f.name for f in (a, *inside) if f.name in keep]:
        raise ForkError(f"{bad[0]} is matched: joining would change it, so the join is refused")
    end = a.addr + a.size
    for f in inside:
        if f.addr - end >= 0x20:  # (CodeWarrior aligns functions to 4, 16 or 32 bytes: more is something else)
            raise ForkError(f"there are {f.addr - end} bytes no function holds before {f.name}: they aren't one function")
        end = max(end, f.addr + f.size)
    files = {_file_of(root, version, f) for f in (a, *inside)}
    if len(files) > 1:
        raise ForkError(f"they're in {len(files)} source files ({', '.join(sorted(map(str, files)))}): split_file "
                        "can't join them, keep them as they are")
    by_path: dict[Path, dict[int, str | None]] = {}
    by_path.setdefault(a.path, {})[a.line] = _with_size(a.path, a.line, end - a.addr)
    for f in inside:
        by_path.setdefault(f.path, {})[f.line] = None
    for path, changes in by_path.items():
        _set_lines(path, changes)
    return (f"{a.name} runs on to 0x{end:08X} now: {', '.join(f.name for f in inside)} "
            f"{'is' if len(inside) == 1 else 'are'} part of it")


def merge_analysis(root: Path, version: str, fresh: Path, fresh_version: str,
                   keep: set[str] = frozenset()) -> str | None:
    """A new analysis of the game (`fresh`: a project the newest import made of the same game) in place of the
    project's, keeping the work: every matched function (`keep`) keeps its extent and name, and what the new analysis
    has there yields to it; every symbol at an address the project has one at keeps the project's name (a real name,
    a rename, the SDK's); source files keep their ranges (splits.txt stays), so agents' C stays where it is. Each
    module's symbols.txt the same way; one the new analysis lacks stays as it was. Returns what changed, as a
    sentence; None: nothing did."""
    mine = dict(symbol_files(root, version))
    theirs = dict(symbol_files(fresh, fresh_version))
    before = after = kept = 0
    changed = False
    for module, path in mine.items():
        new_path = theirs.get(module)
        if new_path is None:
            continue
        old_lines = _read(path).splitlines()
        old = [(m, line) for line in old_lines if (m := _LINE.match(line))]
        names = {(m.group("section"), int(m.group("addr"), 16)): m.group("name") for m, _ in old}
        held = [(m, line) for m, line in old if m.group("name") in keep and "type:function" in m.group("rest")]
        spans = [(m.group("section"), int(m.group("addr"), 16),
                  int(m.group("addr"), 16) + int(s.group(1), 16) if (s := _SIZE.search(m.group("rest"))) else 0)
                 for m, _ in held]
        out, used = [line for _, line in held], {m.group("name") for m, _ in held}
        order: dict[str, int] = {}
        for line in _read(new_path).splitlines():
            m = _LINE.match(line)
            if not m:
                continue
            section, addr = m.group("section"), int(m.group("addr"), 16)
            order.setdefault(section, len(order))
            if any(section == sec and start <= addr < end for sec, start, end in spans):
                continue  # inside a matched function: the project's extent stands
            name = names.get((section, addr), m.group("name"))
            if name in used:
                continue
            used.add(name)
            out.append(f"{name}{m.group('eq')}{section}:0x{m.group('addr')};{m.group('rest')}")
        out.sort(key=lambda ln: (order.get((m := _LINE.match(ln)).group("section"), len(order)),
                                 int(m.group("addr"), 16)))  # (as dtk writes them: by section, then address)
        before += sum("type:function" in m.group("rest") for m, _ in old)
        after += sum("type:function" in ln for ln in out)
        kept += len(held)
        if sorted(out) != sorted(line for _, line in old):
            text = _read(path)
            _write(path, ("\r\n" if "\r\n" in text else "\n").join(out) + ("\r\n" if "\r\n" in text else "\n"))
            changed = True
    if not changed:
        return None
    return (f"decomp-toolkit analysed the game again with this decompdecomp's rules: {after} functions where there "
            f"were {before}, the {kept} matched ones as they were, every name kept at its address")


def merge_pieces(root: Path, version: str, read, keep: set[str] = frozenset(), log=print) -> dict[str, list[str]]:
    """Join the pieces of functions dtk's analysis cut off (arch/ppc.py's `piece`: code that uses what only the code
    before it set) to the function right before them, in one source file. `read(module, address, size)`: a function's
    bytes, or b"" where they can't be read (a module's, for now). Not a matched function, nor one hand-written
    assembly (asm_reason) explains. Returns each function that grew, with the pieces it took."""
    fns = functions(root, version)
    joined: dict[str, list[str]] = {}
    previous: Function | None = None
    owner: dict[str, str] = {}  # a piece's function, for a run of pieces
    for f in fns:
        before, previous = previous, f
        if before is None or (before.module, before.section) != (f.module, f.section):
            continue
        head = owner.get(before.name, before.name)
        if f.name in keep or head in keep or f.addr - (before.addr + before.size) >= 0x20:
            continue
        code = read(f.module, f.addr, f.size)
        if not code or ppc.asm_reason(code) or not (why := ppc.piece(code)):
            continue
        if _file_of(root, version, f) != _file_of(root, version, before):
            continue
        joined.setdefault(head, []).append(f.name)
        owner[f.name] = head
        log(f"{f.name} is a piece of {head}: {why}")
    by_name = {f.name: f for f in fns}
    by_path: dict[Path, dict[int, str | None]] = {}
    for head, pieces in joined.items():
        h, last = by_name[head], by_name[pieces[-1]]
        by_path.setdefault(h.path, {})[h.line] = _with_size(h.path, h.line, last.addr + last.size - h.addr)
        for p in pieces:
            by_path.setdefault(by_name[p].path, {})[by_name[p].line] = None
    for path, changes in by_path.items():
        _set_lines(path, changes)
    return joined
