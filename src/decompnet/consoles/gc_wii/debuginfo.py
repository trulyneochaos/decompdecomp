"""The game's own debug information on GameCube and Wii: the CodeWarrior linker map a disc often ships (files/*.map,
*.MAP: the linker's list of every function and object it placed, with the object file and library each came from).

A map that fits the game's program (its functions at the addresses and sizes dtk found them) is kept in the project's
state folder (.decomp-wtf/map-<version>.json, out of git: it's read from the user's copy), and gives:
- real names: each function dtk found where the map has one of the same size gets the map's name in symbols.txt,
  before the project has C for it (a name the project's C or headers use stays, as sdklib.py's renames do);
- each function's brief: its real name, and the source file and library it was compiled from (Console.debug_of).

Types and prototypes need the DWARF 1.1 a development build's ELF keeps, which retail discs don't ship: not read yet
(ROADMAP.md). A REL module's own map isn't read either (its addresses are its sections' offsets).
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

CODE = re.compile(r"^\.(init|text\d*)$")
MAX_MAP = 64 << 20  # a bigger file isn't a map
MAX_MAPS = 4096  # maps read from one disc
MIN_FITS = 8  # functions a map must place where dtk found them, at their size, to be the game's
_LAYOUT = re.compile(r"^(\.\w+) section layout\s*$")
# "  00000000 000088 80005940 00000980  4 main \tmain.o" (newer: with a file offset), or without it (GC 1.x)
# the name runs to the tab before the object file: a map can name a function by its whole signature, spaces and all
# ("dHomeButton_c::create_(int, void *)", a Wii game's)
_ENTRY = re.compile(r"^\s+([0-9A-Fa-f]{8})\s+([0-9A-Fa-f]{6,8})\s+([0-9A-Fa-f]{8})(?:\s+[0-9A-Fa-f]{8})?"
                    r"\s+(\d+)\s+([^\t]+?)\s*(?:\t\s*(.*))?$")
_NAME = re.compile(r"^[^\s\"'=;]+$")  # what symbols.txt takes as a name without quoting


def parse_map(text: str) -> list[dict]:
    """The functions a CodeWarrior map places in code sections: {"name", "section", "addr", "size", "object",
    "library"}, in its order (the section's own line and zero-sized entries left out)."""
    out, section = [], None
    for line in text.splitlines():
        m = _LAYOUT.match(line)
        if m:
            section = m.group(1) if CODE.match(m.group(1)) else None
            continue
        if section is None:
            continue
        e = _ENTRY.match(line)
        if not e or e.group(5).startswith(".") or not int(e.group(2), 16) or e.group(3) == "00000000":
            continue
        name, where = e.group(5), (e.group(6) or "").split()
        if e.group(6) is None:  # no tab before the object (a map written with spaces): the name is one word
            name, *where = name.split()
        out.append({"name": name, "section": section, "addr": int(e.group(3), 16), "size": int(e.group(2), 16),
                    "object": where[-1] if where else "", "library": where[0] if len(where) > 1 else ""})
    return out


def map_files(game: Path) -> list[tuple[str, str]]:
    """(name, text) of the linker maps that come with the user's game: on its disc, or beside a DOL (its folder, and
    an extracted disc's files/ next to sys/)."""
    from ...forks.project import ForkError
    from . import scratch

    out = []
    with open(game, "rb") as f:
        head = f.read(scratch.DISC_HEAD_BYTES)
    if scratch.disc_kind(head) is not None:
        try:
            found = [p for p in scratch.vfs_list(game) if p.lower().endswith(".map")]
        except ForkError:
            return []
        found = found[:MAX_MAPS]  # (a Wii game ships one per module: 759, the program's among them)
        with tempfile.TemporaryDirectory(prefix="decompwtf-maps-") as tmp:
            unique = len({Path(p).name for p in found}) == len(found)
            try:
                if unique:  # all at once; else one folder each (two maps may share a name in different folders)
                    scratch.vfs_copy(game, found, Path(tmp) / "all")
            except ForkError:
                return []
            for i, inner in enumerate(found):
                try:
                    if not unique:
                        scratch.vfs_copy(game, [inner], Path(tmp) / str(i))
                    path = Path(tmp) / ("all" if unique else str(i)) / Path(inner).name
                    if path.stat().st_size < MAX_MAP:
                        out.append((inner, path.read_text(encoding="utf-8", errors="replace")))
                except (ForkError, OSError):
                    continue
        return out
    folders = [game.parent] + ([game.parent.parent / "files"] if game.parent.name.lower() == "sys" else [])
    for folder in folders:
        for path in sorted(folder.glob("*")) if folder.is_dir() else ():
            if path.suffix.lower() == ".map" and path.is_file() and path.stat().st_size < MAX_MAP:
                out.append((path.name, path.read_text(encoding="utf-8", errors="replace")))
    return out


def fits(entries: list[dict], functions: dict[int, int]) -> int:
    """How many of a map's functions are where dtk found one, at the same size (`functions`: address -> size)."""
    return sum(1 for e in entries if functions.get(e["addr"]) == e["size"])


def _state(root: Path, version: str) -> Path:
    return root / ".decomp-wtf" / f"map-{version}.json"


def load(root: Path, version: str) -> dict[int, dict]:
    """The kept map: address -> its function's entry ({} without one)."""
    try:
        data = json.loads(_state(root, version).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {int(k, 16): v for k, v in data.get("functions", {}).items()}


def apply(root: Path, version: str, maps: list[tuple[str, str]], keep: set[str] = frozenset(),
          log=print) -> str | None:
    """Keep the map that fits the program best (at least MIN_FITS of its functions where dtk found them) and name the
    project's functions after it, but a name in `keep` (the project's work) or one its C or headers use. Returns what
    was done, as a sentence; None when no map fits."""
    from . import recover, sdklib

    functions = {f.addr: f.size for f in recover.functions(root, version) if f.module == recover.MAIN}
    scored = sorted(((fits(entries, functions), name, entries) for name, text in maps
                     if (entries := parse_map(text))), key=lambda s: -s[0])
    if not scored or scored[0][0] < MIN_FITS:
        return None
    count, name, entries = scored[0]
    path = _state(root, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"map": name, "functions": {f"{e['addr']:08X}": e for e in entries}}, indent=1),
                    encoding="utf-8")
    symbols_path = root / "config" / version / "symbols.txt"
    lines = sdklib.symbols(symbols_path)
    by_addr = {e["addr"]: e for e in entries}
    used = {s.name for s in lines}
    mentioned = sdklib._used_names(root)
    text = recover._read(symbols_path)
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = text.splitlines()
    named = 0
    for s in lines:
        e = by_addr.get(s.addr)
        if (not s.function or e is None or e["size"] != s.size or e["name"] == s.name or s.name in keep
                or s.name in mentioned or not _NAME.match(e["name"])):
            continue
        new = sdklib._unique(e["name"], s.addr, used - {s.name})
        if new in mentioned:
            continue
        rows[s.index] = new + s.line[len(s.name):]
        used.discard(s.name)
        used.add(new)
        named += 1
    if named:
        recover._write(symbols_path, newline.join(rows) + newline)
    said = f"the game's linker map ({name}) places {count} of its functions: {named} named after it"
    log(said)
    return said


def debug_of(root: Path, version: str, symbol: str) -> dict | None:
    """What the kept map says about a function of the program, by its symbol."""
    from . import recover

    known = load(root, version)
    if not known:
        return None
    f = recover.find(root, version, symbol)
    return known.get(f.addr) if f and f.module == recover.MAIN else None


def brief(known: dict) -> list[str]:
    where = known.get("object", "")
    lib = f" of {known['library']}" if known.get("library") else ""
    return ["", "### The game's own linker map says", f"- {known['name']}: {known['size']} bytes, compiled from "
            f"{where or 'an object it doesn’t name'}{lib}. Its source file's name says where it belongs; a mangled name "
            "(CodeWarrior's: __ct__7JKRHeapFv) is the C++ signature to write."]
