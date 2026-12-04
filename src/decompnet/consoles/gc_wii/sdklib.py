"""The SDK's own library code linked into a GameCube or Wii game, found so it can be set aside and named.

A retail game links Nintendo's SDK and CodeWarrior's runtime libraries, and their functions sit in the program's
code with nothing to say they aren't the game's. The user's own SDK (kits/gcsdk.py) holds the libraries the game was
built with as archives of CodeWarrior objects. Each function in them becomes a pattern in which the fields its
relocations fill in are wildcards; a function of the project's that is exactly that size and matches at every other
byte is the library's. Only names and reasons are written to the project, never the library's bytes.

A project can also say which of its own libraries are SDK code: dtk-template's `progress_category: "sdk"`, which
public decomps use. Those source files' functions are set aside without the user's SDK.

Another GameCube/Wii decomp on this computer supplies the same code more directly: its built target objects (the
game's own bytes, with its symbols) or, when it has no game built, its library sources (src/MSL_C, libs/RVL_SDK)
compiled with this project's own compiler. They are matched the same way.

Set aside: config/<version>/set_aside.json, which app/forkengine.py reads (objdiff.game_measures leaves it out of
progress, and agents aren't given it). Named: symbols.txt, only for a function nothing in the project's C or
headers names, and never after a name that's only the import's (fn_...), so a call or definition in the tree keeps
working.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
import struct
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from elftools.elf.sections import SymbolTableSection

from ...arch import ppc
from ...forks import dtksplits
from ...hostenv import NO_WINDOW

SDK = "gcsdk"  # the kit a GameCube/Wii game's SDK is (kits/gcsdk.py)
MIN_FIXED = 8  # a shorter function says too little (every `blr` is every other's); it stays the game's
PADDING = 16  # a function's trailing nop/zero alignment, which the game's symbol size may include
MAX_FUNCTION = 1 << 20  # a library function bigger than this isn't one
MAX_ARCHIVE = 512 << 20  # a bigger file isn't a library archive we read here
COMPILE_SECONDS = 120  # one source's compile: a big file on a slow disk is seconds, not minutes
SOURCE_SUFFIXES = (".c", ".cc", ".cpp", ".cxx")  # a library's C and C++, never its headers
SOURCE_FOLDERS = ("lib", "libs", "src/lib")  # where a project keeps the libraries it builds itself
INCLUDE_DEPTH = 4  # how far below an include root a library's own include folder may sit (libs/RVL_SDK/include)
_AUTO_NAME = re.compile(r"^(?:fn_|lbl_|func_|D_)")  # a name an import invented, not one the library has
USED_FOLDERS = ("src", "include", "lib", "libs")  # the project's own C and headers: a name they use stays
USED_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".inc")
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
_LIBRARY_PARTS = ("lib", "msl", "rvl", "nw4r", "runtime", "dolphin", "revolution", "powerpc", "metrotrk", "trk",
                  "sdk", "jsystem", "audiolib", "j3d", "j2d", "jfw", "jkernel", "jsupport", "jutility", "jgeometry",
                  "jmath", "jstudio", "jmessage", "jas", "jai", "jad", "jor", "jkr", "jgadget", "jstage",
                  "jframework")  # a target object under one of these is a library's, not the game's
# a DOL's sections: 7 text and 11 data, as three tables of 18 words (file offsets, addresses, sizes)
_DOL_OFFSETS, _DOL_ADDRESSES, _DOL_SIZES = 0, 18 * 4, 2 * 18 * 4
_DOL_SECTIONS = 18


@dataclass(frozen=True)
class LibraryFunction:
    """One function of the SDK's own code: what it is and the bytes a linked copy keeps."""

    name: str
    library: str  # the archive's name ("libOS.a")
    member: str  # the object in it ("OS.o")
    size: int
    body: bytes
    mask: bytes  # 1 where a relocation fills the byte, so it may differ in the game

    @property
    def reason(self) -> str:
        """Why it's set aside, as agents and the GUI read it."""
        return f"Nintendo SDK library code: {self.name} from {self.library} ({self.member})"


# ------------------------------------------------------------------ the libraries the user's SDK has

def members(data: bytes):
    """(name, bytes) of every object in a Unix/CodeWarrior ar archive; nothing for another file."""
    if data[:8] != b"!<arch>\n":
        return
    at, longnames = 8, b""
    while at + 60 <= len(data):
        head = data[at:at + 60]
        if head[58:60] != b"`\n":
            return
        raw = head[:16].decode("latin-1").rstrip()
        try:
            size = int(head[48:58].decode("latin-1").strip() or "0")
        except ValueError:
            return
        body = data[at + 60:at + 60 + size]
        if raw == "//":  # GNU's long names, one per line
            longnames = body
        elif raw.startswith("#1/"):  # BSD: the name is the body's first bytes
            try:
                n = int(raw[3:])
            except ValueError:
                return
            yield body[:n].decode("latin-1").rstrip("\0"), body[n:]
        elif raw in ("/", "/SYM64/"):  # the archive's symbol table
            pass
        elif raw.startswith("/") and raw[1:].isdigit():
            off = int(raw[1:])
            end = longnames.find(b"\n", off)
            name = longnames[off:end if end >= 0 else None].decode("latin-1").rstrip("/\n")
            yield name, body
        elif raw:
            yield raw.rstrip("/"), body
        at += 60 + size + (size & 1)


def _function_size(value: int, size: int, section: bytes, starts: list[int]) -> int:
    """A function's size from its symbol, or where the next function in its section starts (CodeWarrior's
    assembly objects sometimes leave it 0)."""
    if size > 0:
        return size
    later = [at for at in starts if at > value]
    end = min(later) if later else len(section)
    return end - value


def object_functions(data: bytes, library: str, member: str) -> list[LibraryFunction]:
    """The functions of one CodeWarrior object (ELF, PowerPC): its code, with the bytes relocations fill in marked.
    Nothing for another processor's object (an x86 or ARM library in the same folder)."""
    if data[:4] != b"\x7fELF" or len(data) < 52:
        return []
    try:
        elf = ELFFile(BytesIO(data))
        if elf.header["e_machine"] not in ("EM_PPC", "EM_PPC64"):
            return []
        tables = [s for s in elf.iter_sections() if isinstance(s, SymbolTableSection)]
        found: list[tuple[str, int, int, int]] = []  # (name, section, value, size)
        for table in tables:
            for sym in table.iter_symbols():
                shndx, value = sym["st_shndx"], sym["st_value"]
                if sym["st_info"]["type"] != "STT_FUNC" or not isinstance(shndx, int) or not shndx or not sym.name:
                    continue
                found.append((sym.name, shndx, value, sym["st_size"]))
        relocs: dict[int, list[tuple[int, int]]] = defaultdict(list)  # section -> [(offset, type)]
        for sec in elf.iter_sections():
            if not isinstance(sec, RelocationSection):
                continue
            for rel in sec.iter_relocations():
                relocs[sec["sh_info"]].append((rel["r_offset"], rel["r_info_type"]))
        out: list[LibraryFunction] = []
        seen: set[tuple[str, bytes, bytes]] = set()
        for name, shndx, value, size in found:
            try:
                section = elf.get_section(shndx)
                if not section["sh_flags"] & 0x4:  # SHF_EXECINSTR
                    continue
                code = section.data()
            except (ELFError, ValueError, IndexError):
                continue
            starts = [v for _, s, v, _ in found if s == shndx]
            size = _function_size(value, size, code, starts)
            if not 0 < size <= MAX_FUNCTION or value < 0 or value + size > len(code):
                continue
            mask = bytearray(size)
            for offset, kind in relocs.get(shndx, ()):
                delta, length, _ = ppc.RELOC_MASKS.get(kind, (0, 4, 0xFFFFFFFF))
                at = offset - value + delta
                for k in range(length):
                    if 0 <= at + k < size:
                        mask[at + k] = 1
            body = code[value:value + size]
            key = (name, body, bytes(mask))
            if key not in seen:
                seen.add(key)
                out.append(LibraryFunction(name, library, member, size, body, bytes(mask)))
        return out
    except (ELFError, OSError, ValueError, KeyError):
        return []


def library_functions(paths: list[Path]) -> list[LibraryFunction]:
    """Every function in the SDK's archives (or loose objects) at `paths`."""
    out: list[LibraryFunction] = []
    for path in paths:
        try:
            if path.stat().st_size > MAX_ARCHIVE:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if path.suffix.lower() in (".a", ".lib"):
            for member, obj in members(data) or ():
                out += object_functions(obj, path.name, member)
        else:
            out += object_functions(data, path.parent.name, path.name)
    return out


def sdk_libraries() -> list[Path]:
    """The libraries of every copy of the user's SDK that's set up (none: no SDK, so no library matching)."""
    from ... import kits

    found: list[Path] = []
    for folder in kits.folders(SDK):
        try:
            found += kits.get(SDK).libraries(folder)
        except OSError:  # a copy that can't be read: the others still count
            continue
    return found


# ------------------------------------------------------------------ finding the libraries' code in the game

def _padding(code: bytes) -> bool:
    """A function's trailing alignment: PowerPC nops and zero words."""
    return len(code) % 4 == 0 and ppc.is_padding(code, True)


def _fits(code: bytes, fn: LibraryFunction) -> int:
    """How many fixed bytes of the library function `code` matches, or -1 (its size is another's, or a byte differs)."""
    if len(code) != fn.size:
        return -1
    fixed = 0
    for got, want, wild in zip(code, fn.body, fn.mask):
        if wild:
            continue
        if got != want:
            return -1
        fixed += 1
    return fixed


def match(functions: dict[int, bytes], libs: list[LibraryFunction]) -> dict[int, LibraryFunction]:
    """Address -> the library function whose code is there. A function's extent may include the nop/zero padding its
    alignment added (the library's own size is what's compared). A function shorter than MIN_FIXED bytes says too
    little on its own (every `blr` is every other's), so it stays the game's."""
    by_size: dict[int, list[LibraryFunction]] = defaultdict(list)
    for fn in libs:
        by_size[fn.size].append(fn)
    found: dict[int, LibraryFunction] = {}

    def sizes(code: bytes):
        yield len(code)
        for pad in range(4, min(PADDING, len(code) - 1) + 1, 4):
            if _padding(code[len(code) - pad:]):
                yield len(code) - pad

    for addr, code in sorted(functions.items()):
        if len(code) < MIN_FIXED:
            continue
        best: tuple[int, LibraryFunction] | None = None
        for size in sizes(code):
            for fn in by_size.get(size, ()):
                fixed = _fits(code[:size], fn)
                if fixed >= min(size, MIN_FIXED) and (best is None or fixed > best[0]):
                    best = (fixed, fn)
        if best is not None:
            found[addr] = best[1]
    return found


# ------------------------------------------------------------------ the project's symbols and its set-aside list

_LINE = re.compile(r"^(\S+)(\s*=\s*)(\.\w+):(0x[0-9A-Fa-f]+);(.*)$")
_SIZE = re.compile(r"size:(0x[0-9A-Fa-f]+)")


@dataclass
class Symbol:
    name: str
    section: str
    addr: int
    attrs: str
    line: str
    index: int  # its line in symbols.txt

    @property
    def function(self) -> bool:
        return "type:function" in self.attrs

    @property
    def size(self) -> int:
        m = _SIZE.search(self.attrs)
        return int(m.group(1), 16) if m else 0


def symbols(path: Path) -> list[Symbol]:
    """symbols.txt's lines, with what each one is: a function and its extent, or a label or object."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for i, line in enumerate(lines):
        m = _LINE.match(line)
        if m:
            out.append(Symbol(m.group(1), m.group(3), int(m.group(4), 16), m.group(5), line, i))
    return out


def _tables(dol: bytes):
    return tuple(struct.unpack_from(f">{_DOL_SECTIONS}I", dol, at)
                 for at in (_DOL_OFFSETS, _DOL_ADDRESSES, _DOL_SIZES))


def dol_code(dol: bytes, addr: int, size: int) -> bytes:
    """`size` bytes of the program at `addr` (empty when no section of the file holds them)."""
    if len(dol) < 0x100 or size <= 0:
        return b""
    for offset, start, length in zip(*_tables(dol)):
        if length and start <= addr and addr + size <= start + length:
            at = offset + addr - start
            return dol[at:at + size]
    return b""


def _aside_path(root: Path, version: str) -> Path:
    return root / "config" / version / "set_aside.json"


def _load_aside(root: Path, version: str) -> dict:
    try:
        data = json.loads(_aside_path(root, version).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_aside(root: Path, version: str, data: dict) -> bool:
    """Write the list when it changed; True when it did."""
    path = _aside_path(root, version)
    before = _load_aside(root, version)
    if before == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return True


def _unique(name: str, addr: int, used: set[str]) -> str:
    """`name` for the function at `addr`, with its address when another symbol has that name."""
    if name not in used:
        return name
    name = f"{name}_{addr:08X}"
    while name in used:
        name += "'"
    return name


def _stamp(libs: list[Path], dol: bytes) -> str:
    """What a run of the library matching is made from: the SDK's files as they are, the game's program, and the
    names the project keeps."""
    rows = []
    for path in libs:
        try:
            stat = path.stat()
            rows.append([str(path), stat.st_mtime_ns, stat.st_size])
        except OSError:
            rows.append([str(path), 0, 0])
    return hashlib.sha1(json.dumps([rows, hashlib.sha1(dol).hexdigest()]).encode()).hexdigest()


def _used_names(root: Path) -> set[str]:
    """Every identifier the project's own C and header text uses. A rename changes symbols.txt, not the C that calls
    the old name, so a name the project's text mentions stays; the functions nothing in the tree names are the ones
    that can be named after the library."""
    out: set[str] = set()
    seen: set[str] = set()
    for folder in USED_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            try:
                if path.suffix.lower() not in USED_SUFFIXES or not path.is_file():
                    continue
                key = str(path)
                if key in seen:
                    continue
                seen.add(key)
                out.update(_IDENTIFIER.findall(path.read_text(encoding="utf-8", errors="replace")))
            except OSError:  # a link that's gone: the other files still count
                continue
    return out


def _apply_found(root: Path, version: str, dol: bytes | None, libs: list[LibraryFunction],
                 rename: bool = False, keep: set[str] = frozenset(), log=print,
                 what: str = "the SDK's library code from your SDK's libraries") -> str | None:
    """Set aside the functions of the game that are the library functions `libs`, and (with `rename`, before the
    project has C of its own for them) give them the library's names. What was done, as a sentence, or None when
    nothing matched. `what` is how the sentence says where the library code came from. A name in `keep`, or one the
    project's own C or headers mention (the old one or the new one), stays; so does one the library only has as an
    import's (fn_...)."""
    if not dol or not libs:
        return None
    symbols_path = root / "config" / version / "symbols.txt"
    lines = symbols(symbols_path)
    if not lines:
        return None
    functions = {s.addr: code for s in lines if s.function and s.size and (code := dol_code(dol, s.addr, s.size))}
    found = match(functions, libs)
    if not found:
        return None
    text = symbols_path.read_text(encoding="utf-8").splitlines()
    used = {s.name for s in lines}
    mentioned = _used_names(root) if rename else set()
    aside = _load_aside(root, version)
    named = 0
    for addr, fn in sorted(found.items()):
        symbol = next((s for s in lines if s.addr == addr and s.function), None)
        if symbol is None:
            continue
        name = symbol.name
        if rename and name not in keep and name not in mentioned and not _AUTO_NAME.match(fn.name):
            new = _unique(fn.name, addr, used - {name})
            if new in mentioned:  # the project's C already has that name (a call or its own definition)
                new = name
            if new != name:
                text[symbol.index] = new + symbol.line[len(symbol.name):]  # (a name may hold a backslash: no regex)
                used.discard(name)
                used.add(new)
                name = new
                named += 1
        aside[name] = fn.reason
    if rename and named:
        symbols_path.write_text("\n".join(text) + "\n", encoding="utf-8")
    _save_aside(root, version, aside)
    log(f"{len(found)} functions are {what}"
        + (f", {named} of them named after it" if named else "") + ": set aside")
    return f"{len(found)} functions are {what}" + (f" ({named} named after it)" if named else "") + ", set aside"


def set_aside_libraries(root: Path, version: str, dol: bytes | None, libs: list[Path],
                        rename: bool = False, keep: set[str] = frozenset(), log=print) -> str | None:
    """Set aside the functions of a project that are the SDK's library code, and (with `rename`, before the project
    has C of its own for them) give them the library's names; `keep` names aren't renamed. Nothing when there's no
    SDK, no match, or the SDK and the program haven't changed since the last run."""
    if not dol or not libs:
        return None
    state = root / "config" / version / "sdk.json"
    stamp = _stamp(libs, dol)
    try:
        if json.loads(state.read_text(encoding="utf-8")).get("stamp") == stamp and _aside_path(root, version).is_file():
            return None
    except (OSError, ValueError, AttributeError):
        pass
    symbols_path = root / "config" / version / "symbols.txt"
    if not symbols(symbols_path):
        return None
    said = _apply_found(root, version, dol, library_functions(libs), rename=rename, keep=keep, log=log)
    try:
        state.write_text(json.dumps({"stamp": stamp, "libraries": len(libs)}, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass
    return said or "the SDK's libraries are read: no function of the game is theirs"


# ------------------------------------------------------------------ a project's own library sources

def _configured_sources(root: Path) -> list[Path]:
    """The sources of the libraries a project's configure.py marks as SDK code. A public decomp keeps its SDK in
    src/MSL_C, src/RVL_SDK, src/nw4r and src/Runtime (Petari, TP), not under lib/, and configure.py is what names
    them."""
    try:
        text = (root / "configure.py").read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        libs = dtksplits.libs(text)
    except (ValueError, IndexError, KeyError):  # a configure.py too unusual to read: the lib/ folders still count
        return []
    out: list[Path] = []
    for lib in libs:
        if not _CATEGORY.search(text[lib.start:lib.end]):
            continue
        for source, _, _ in lib.objects:
            for base in (root / "src", root, root / "libs"):
                path = base / source
                try:
                    if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES:
                        out.append(path)
                except OSError:
                    continue
    return out


def source_files(root: Path) -> list[Path]:
    """The C and C++ sources of the libraries a project builds itself: under lib/, libs/ and src/lib/, and the ones
    configure.py marks as SDK code (a public decomp's src/MSL_C, src/RVL_SDK). Headers are skipped: they have no
    object of their own to match."""
    found: dict[str, Path] = {}
    for folder in SOURCE_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            try:
                if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES:
                    found[str(path)] = path
            except OSError:  # a link that's gone: the other sources still count
                continue
    for path in _configured_sources(root):
        found[str(path)] = path
    return [found[key] for key in sorted(found)]


def _ninja(root: Path, args: list[str]) -> str:
    """What ninja says, or nothing: a project whose build can't be asked has no command to take."""
    from ...forks.project import _tool  # the installed app's ninja isn't necessarily on PATH

    try:
        proc = subprocess.run([_tool("ninja") or "ninja", *args], cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=COMPILE_SECONDS, creationflags=NO_WINDOW,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _build_command(root: Path, version: str) -> str:
    """The command the project's own build runs to compile a source object: a target under build/<version>/src,
    with the command ninja would run for it (sjiswrap and the SDK's mwcc on a dtk project). Nothing when the
    project hasn't configured its build."""
    if not (root / "build.ninja").is_file():
        return ""
    prefix = f"build/{version}/src/"
    targets: set[str] = set()
    for line in _ninja(root, ["-t", "targets", "all"]).splitlines():
        target = line.partition(":")[0].strip()
        if target.startswith(prefix) and target.endswith(".o"):
            targets.add(target)
    for target in sorted(targets):
        lines = _ninja(root, ["-t", "commands", target]).splitlines()
        if lines:
            return lines[-1].strip()
    return ""


def _split_command(command: str) -> list[str]:
    """A command line as its argv. Windows' quoting isn't POSIX's: there a backslash is a path separator, not an
    escape, so it's split without the shell's escapes and the quotes shlex leaves in each token are stripped."""
    try:
        parts = shlex.split(command, posix=sys.platform != "win32")
    except ValueError:  # an unbalanced quote: no command to trust
        return []
    out: list[str] = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
            part = part[1:-1]
        out.append(part)
    return out


def _source_key(source: Path) -> str:
    """The source path a cache entry is keyed on: absolute, so a caller's relative and absolute forms share it."""
    try:
        return str(source.resolve())
    except OSError:
        return str(source)


def _cache_dir(root: Path, source: Path) -> Path:
    """Where one source's object goes: a directory of its own, since mwcc writes <source stem>.o into the -o
    directory and two libraries can have a file of the same name."""
    return root / ".decomp-wtf" / "sdk" / hashlib.sha1(_source_key(source).encode()).hexdigest()


def _relative(root: Path, path: Path) -> str:
    """`path` as the project's build names it (relative to its root when it's inside), so the compiler sees the same
    paths the build does."""
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except (OSError, ValueError):
        return str(path)


def _nested_includes(base: Path) -> list[Path]:
    """Every folder named include below `base`, at most INCLUDE_DEPTH deep: a public decomp keeps a library's headers
    beside its sources (libs/RVL_SDK/include), which the project's own build doesn't know about. The build and VCS
    trees are skipped so a big checkout stays quick."""
    out: list[Path] = []
    stack = [(base, 0)]
    while stack:
        folder, level = stack.pop()
        try:
            entries = sorted(folder.iterdir(), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            if entry.name.startswith(".") or entry.name == "build":
                continue
            depth = level + 1
            if entry.name == "include":
                out.append(entry)
            if depth < INCLUDE_DEPTH:
                stack.append((entry, depth))
    return sorted(out)


def _root_include_dirs(version: str, include_roots: tuple[Path, ...]) -> list[Path]:
    """The include folders the roots themselves have: their own and the libraries' nested ones (bounded), found once
    for every source a run compiles."""
    out: list[Path] = []
    seen: set[str] = set()

    def add(folder: Path):
        try:
            if not folder.is_dir():
                return
            key = str(folder.resolve())
        except OSError:
            return
        if key not in seen:
            seen.add(key)
            out.append(folder)

    for base in include_roots:
        add(base)
        add(base / "include")
        add(base / "lib")
        add(base / "libs")
        add(base / "build" / version / "include")
        for folder in _nested_includes(base):
            add(folder)
    return out


def _include_dirs(version: str, source: Path, include_roots: tuple[Path, ...],
                  root_dirs: list[Path] | None = None) -> list[Path]:
    """The -i folders a library source is compiled with: its own folder and the folders above it up to the include
    root, the include folders beside it, and the roots' own include folders. The project's build command only knows
    the project's own includes, not the other decomps' nested ones."""
    out: list[Path] = []
    seen: set[str] = set()

    def add(folder: Path):
        try:
            if not folder.is_dir():
                return
            key = str(folder.resolve())
        except OSError:
            return
        if key not in seen:
            seen.add(key)
            out.append(folder)

    add(source.parent)
    for folder in root_dirs if root_dirs is not None else _root_include_dirs(version, include_roots):
        add(folder)
    for base in include_roots:
        try:
            above = source.parent.resolve().relative_to(base.resolve())
        except (OSError, ValueError):
            continue
        current = base
        for part in above.parts:
            current = current / part
            add(current)
    return out


def _source_argv(root: Path, version: str, source: Path, include_roots: tuple[Path, ...], template: list[str],
                 restrict: bool = False, root_dirs: list[Path] | None = None) -> tuple[list[str], Path] | None:
    """The project's own compile command for `source`: its argv (the compiler, flags, this source, and a cache
    directory its object goes in) and that directory. None when the template has no -c source or -o argument.
    `restrict` adds `-Drestrict=` for the MSL headers' C99 qualifier, which mwcc in C mode doesn't know."""
    try:
        c_at, o_at = template.index("-c"), template.index("-o")
    except ValueError:
        return None
    if c_at + 1 >= len(template) or o_at + 1 >= len(template):
        return None
    argv = [part for part in template if part != "-MMD"]
    c_at, o_at = argv.index("-c"), argv.index("-o")
    cache = _cache_dir(root, source)
    argv[c_at + 1] = _relative(root, source)
    argv[o_at + 1] = str(cache)
    lang = "-lang=c++" if source.suffix.lower() in (".cc", ".cpp", ".cxx") else "-lang=c"
    for i, part in enumerate(argv):
        if part.startswith("-lang="):
            argv[i] = lang
    extra: list[str] = []
    for folder in _include_dirs(version, source, include_roots, root_dirs):
        extra += ["-i", str(folder)]
    if restrict:
        extra.append("-Drestrict=")
    argv[c_at:c_at] = extra
    return argv, cache


def _cached(cache: Path, source: Path, argv: list[str], version: str, obj: Path) -> bool:
    """Whether the object in `cache` is this source's, compiled by this command, for this version."""
    try:
        stamp = json.loads((cache / "stamp.json").read_text(encoding="utf-8"))
        stat = source.stat()
    except (OSError, ValueError):
        return False
    return (obj.is_file() and stamp.get("source") == _source_key(source)
            and stamp.get("mtime_ns") == stat.st_mtime_ns and stamp.get("size") == stat.st_size
            and stamp.get("argv") == argv and stamp.get("version") == version)


def _run_source(root: Path, source: Path, argv: list[str], obj: Path) -> list[str] | None:
    """Compile one source with `argv`; the argv when it produced `obj`, or None (logged at debug)."""
    try:
        obj.unlink(missing_ok=True)  # a failed compile must not leave the last object to be taken for this one
    except OSError:
        pass
    run = list(argv)
    if not Path(run[0]).is_absolute() and (root / run[0]).is_file():
        run[0] = str(root / run[0])  # CreateProcess looks for a relative program beside the parent's cwd, not root
    try:
        proc = subprocess.run(run, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=COMPILE_SECONDS, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        logging.debug("SDK source %s: could not compile (%s)", source, error)
        return None
    if proc.returncode != 0 or not obj.is_file():
        message = (proc.stderr or proc.stdout).strip().replace("\n", " ")[-400:]
        logging.debug("SDK source %s: compiler failed (%s)", source, message)
        return None
    return argv


def compile_sources(root: Path, version: str, sources: list[Path], include_roots: tuple[Path, ...] = (),
                    log=print) -> list[Path]:
    """The objects of the project's library sources, compiled with the command the project's own build uses, or []
    when it hasn't configured its build. Each source's object is cached under .decomp-wtf/sdk/ and reused while the
    source, the command and the version are unchanged; a source that doesn't compile is logged and skipped, never
    fatal."""
    if not sources:
        return []
    template = _split_command(_build_command(root, version))
    if not template:
        return []
    root_dirs = _root_include_dirs(version, include_roots)
    built: list[Path] = []
    fresh = 0
    for source in sources:
        try:
            source.stat()
        except OSError:
            logging.debug("SDK source %s: gone", source)
            continue
        rewritten = _source_argv(root, version, source, include_roots, template, root_dirs=root_dirs)
        if rewritten is None:
            logging.debug("SDK source %s: the project's compile command has no -c source or -o", source)
            continue
        argv, cache = rewritten
        obj = cache / (source.stem + ".o")
        if _cached(cache, source, argv, version, obj):
            built.append(obj)
            continue
        retried = _source_argv(root, version, source, include_roots, template, restrict=True, root_dirs=root_dirs)
        if retried is not None and _cached(cache, source, retried[0], version, obj):
            built.append(obj)
            continue
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            logging.debug("SDK source %s: no cache directory (%s)", source, error)
            continue
        argv_used = _run_source(root, source, argv, obj)
        if argv_used is None and retried is not None:
            # the MSL headers' C99 `restrict` isn't C to mwcc: retry with it defined away (a qualifier only)
            argv_used = _run_source(root, source, retried[0], obj)
        if argv_used is None:
            continue
        try:
            (cache / "stamp.json").write_text(json.dumps({
                "source": _source_key(source), "mtime_ns": source.stat().st_mtime_ns,
                "size": source.stat().st_size, "argv": argv_used, "version": version}, indent=1) + "\n",
                encoding="utf-8")
        except OSError:
            pass  # the object is built; the next run recompiles it
        built.append(obj)
        fresh += 1
    if fresh:
        log(f"{fresh} of {len(sources)} library sources compiled")
    return built


def _object_libraries(root: Path, sources: list[Path], objects: list[Path]) -> list[LibraryFunction]:
    """The functions of compiled source objects, labelled with the source they came from."""
    by_dir = {_cache_dir(root, source): source for source in sources}
    by_stem: dict[str, Path | None] = {}
    for source in sources:
        by_stem[source.stem] = None if source.stem in by_stem else source
    out: list[LibraryFunction] = []
    for obj in objects:
        try:
            data = obj.read_bytes()
        except OSError:
            continue
        source = by_dir.get(obj.parent) or by_stem.get(obj.stem)
        if source is not None:
            library, member = _relative(root, source.parent), source.name
        else:
            library, member = obj.parent.name, obj.name
        out += object_functions(data, library, member)
    return out


def _sources_stamp(root: Path, version: str, sources: list[Path], include_roots: tuple[Path, ...],
                   dol: bytes) -> str:
    """What a run of the source matching is made from: the sources as they are, the build's configuration, the game's
    program, and the names the project keeps."""
    rows = []
    for path in sources:
        try:
            stat = path.stat()
            rows.append([str(path), stat.st_mtime_ns, stat.st_size])
        except OSError:
            rows.append([str(path), 0, 0])
    try:
        build = (root / "build.ninja").stat()
        configured = [build.st_mtime_ns, build.st_size]
    except OSError:
        configured = [0, 0]
    return hashlib.sha1(json.dumps([rows, [str(path) for path in include_roots], configured, version,
                                    hashlib.sha1(dol).hexdigest()]).encode()).hexdigest()


def set_aside_sources(root: Path, version: str, dol: bytes | None, sources: list[Path],
                      include_roots: tuple[Path, ...] = (), rename: bool = False, keep: set[str] = frozenset(),
                      log=print) -> str | None:
    """Set aside the functions of a project that are its own library sources' (the SDK's code as a decomp keeps it),
    compiled with the project's compiler and matched like the SDK's archives, with the same set-aside list and
    renaming as set_aside_libraries. `keep` names (whose C the project has) aren't renamed. Nothing when there's no
    game program or source, the build isn't configured, no function matches, or the sources and program haven't
    changed since the last run."""
    if not dol or not sources:
        return None
    state = root / "config" / version / "sdk-sources.json"
    stamp = _sources_stamp(root, version, sources, include_roots, dol)
    try:
        if json.loads(state.read_text(encoding="utf-8")).get("stamp") == stamp and _aside_path(root, version).is_file():
            return None
    except (OSError, ValueError, AttributeError):
        pass
    objects = compile_sources(root, version, sources, include_roots=include_roots, log=log)
    if not objects:
        return None
    said = _apply_found(root, version, dol, _object_libraries(root, sources, objects), rename=rename, log=log,
                        what="the SDK libraries' decompiled source", keep=keep)
    try:
        state.write_text(json.dumps({"stamp": stamp, "sources": len(sources), "objects": len(objects)},
                                    indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass
    return said


# ------------------------------------------------------------------ another decomp's built target objects

def _library_object(root: Path, path: Path) -> bool:
    """Whether a target object's path says it is a library's (MSL_C, RVL_SDK, nw4r, Runtime, Dolphin, ...) rather
    than the game's own code."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(token in part.lower() for part in parts for token in _LIBRARY_PARTS)


def target_objects(root: Path) -> list[Path]:
    """The objects a project's build produced for its target code: objdiff.json's units' target_path, or the build's
    obj/ and src/ objects. A clone with its game built has the exact code, named, so matching it needs no compiler.
    The library objects are preferred when the project has them: a game function that happens to equal a library's
    must not be set aside."""
    found: dict[str, Path] = {}
    try:
        data = json.loads((root / "objdiff.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    units = data.get("units") if isinstance(data, dict) else None
    for unit in units if isinstance(units, list) else ():
        target = unit.get("target_path") if isinstance(unit, dict) else None
        if not isinstance(target, str) or not target:
            continue
        path = Path(target)
        if not path.is_absolute():
            path = root / path
        try:
            if path.is_file():
                found[str(path)] = path
        except OSError:
            continue
    if not found:
        for pattern in ("build/*/obj/**/*.o", "build/*/src/**/*.o"):
            try:
                candidates = list(root.glob(pattern))
            except OSError:
                continue
            for path in candidates:
                if path.is_file():
                    found[str(path)] = path
    paths = [found[key] for key in sorted(found)]
    return [path for path in paths if _library_object(root, path)] or paths


def _objects_stamp(objects: list[Path], dol: bytes, owner: str) -> str:
    """What a run of the target-object matching is made from: the objects as they are, the game's program, the names
    the project keeps, and which checkout the objects are from."""
    rows = []
    for path in objects:
        try:
            stat = path.stat()
            rows.append([str(path), stat.st_mtime_ns, stat.st_size])
        except OSError:
            rows.append([str(path), 0, 0])
    return hashlib.sha1(json.dumps([rows, hashlib.sha1(dol).hexdigest(), owner]).encode()).hexdigest()


def set_aside_objects(root: Path, version: str, dol: bytes | None, objects: list[Path],
                      rename: bool = False, keep: set[str] = frozenset(), owner: str = "",
                      log=print) -> str | None:
    """Set aside the functions of a project that are another decomp's built target objects (its game's own code,
    with its symbols), with the same set-aside list and renaming as set_aside_libraries and no compiling. `owner`
    names the checkout they are from; `keep` names (whose C the project has) aren't renamed, and a name the import
    invented (fn_, lbl_, func_, D_) never replaces one; the function is still set aside. Nothing when there's no
    game program or object, no match, or the objects and program haven't changed since the last run."""
    if not dol or not objects:
        return None
    # one state file per checkout's objects: several other decomps are read, and each is skipped on its own
    key = hashlib.sha1(json.dumps([owner, *sorted(str(path) for path in objects)]).encode()).hexdigest()[:12]
    state = root / "config" / version / f"sdk-objects-{key}.json"
    stamp = _objects_stamp(objects, dol, owner)
    try:
        if json.loads(state.read_text(encoding="utf-8")).get("stamp") == stamp and _aside_path(root, version).is_file():
            return None
    except (OSError, ValueError, AttributeError):
        pass
    libs: list[LibraryFunction] = []
    for path in objects:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        try:
            member = str(path.relative_to(root))
        except ValueError:
            member = path.name
        libs += object_functions(data, owner or root.name, member)
    said = _apply_found(root, version, dol, libs, rename=rename, log=log, keep=keep,
                        what=(f"the SDK's library code from {owner}'s built objects" if owner
                              else "the SDK's library code from another decomp's built objects"))
    try:
        state.write_text(json.dumps({"stamp": stamp, "objects": len(objects)}, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass
    return said


# ------------------------------------------------------------------ a project's own sdk-category libraries

_CATEGORY = re.compile(r'"progress_category"\s*:\s*[^\n]*?\bsdk\b')


def _functions_in_source(root: Path, version: str, source: str) -> list[str]:
    """The function symbols of the source file `source` (as splits.txt and symbols.txt place them), in every
    module."""
    out = []
    try:
        modules = dtksplits.modules(root, version)
    except (OSError, ValueError, KeyError):
        return out
    for module in modules.values():
        try:
            splits = dtksplits.Splits.parse(module.splits.read_text(encoding="utf-8"))
            names = dtksplits.symbols(module.symbols)
        except OSError:
            continue
        block = next((f for f in splits.files if f.name == source), None)
        if block is None:
            continue
        for section, (lo, hi) in block.sections.items():
            if section not in (".text", ".init"):
                continue
            for name, (at_section, addr, size) in names.items():
                if at_section == section and size and lo <= addr < hi:
                    out.append(name)
    return out


def set_aside_configured(root: Path, version: str) -> str | None:
    """Set aside the functions of libraries the project's configure.py says are SDK code (`progress_category:
    "sdk"`, as public decomps mark Dolphin, Revolution, MSL and Runtime libraries). None when it marks none, or they
    are set aside already."""
    try:
        text = (root / "configure.py").read_text(encoding="utf-8")
    except OSError:
        return None
    aside = _load_aside(root, version)
    added = 0
    for lib in dtksplits.libs(text):
        if not _CATEGORY.search(text[lib.start:lib.end]):
            continue
        for source, _, _ in lib.objects:
            for name in _functions_in_source(root, version, source):
                if name not in aside:
                    aside[name] = f"SDK library code: {lib.name} ({source})"
                    added += 1
    if added and _save_aside(root, version, aside):
        return (f"{added} functions are SDK library code the project's configure.py marks as such, set aside")
    return None


def apply(root: Path, version: str, dol: bytes | None, libs: list[Path], rename: bool = False,
          keep: set[str] = frozenset(), log=print) -> str | None:
    """Set aside every SDK library function the project has, from its own configure.py and from the user's SDK.
    `keep` names (whose C the project has) aren't renamed. Returns what was done, as a sentence, or None."""
    said = [s for s in (set_aside_configured(root, version),
                        set_aside_libraries(root, version, dol, libs, rename=rename, keep=keep, log=log)) if s]
    return "; ".join(said) or None
