"""Start a GameCube or Wii decompilation from scratch: a dtk-template project made for the user's own game.

dtk-template is the community's standard project layout (CC0). decomp-toolkit analyses the game's program, finds
every function and splits the program into objects; the project then rebuilds the program byte for byte (checked
against its SHA-1) on every build, with decompiled source linked in as units match. That makes the result the base
for ports and mods from the first minute, and the same kind of project as the GameCube and Wii decomps on
decomp.dev, so it can be shared and continued anywhere.

The game's REL modules (code loaded at run time: Mario Party's boards and minigames are 99 of them) are analysed
with it, as the community's projects do: often most of a game's functions are in them.

Each code region dtk finds gets a source file (src/auto/text_<address>.c; a module's in src/auto/<module>/) for
agents to write into, and the program's regions that the game's asserts name a file of are that file
(src/game/<name>.c: sourcenames.py); decompdecomp's
fork engine then works on it like on any community project. Tools are decompdecomp's pinned copies (dtk, binutils,
CodeWarrior via wibo, objdiff, sjiswrap), so the build is offline and checksum-verified.

dtk-template builds each Object(...) in configure.py with its library's mw_version, unless the Object names one:
these helpers write Object(NonMatching, "game/x.c", mw_version="GC/1.2.5") for a source file that needs a version
of its own, which try_compiler and Settings switch (issue #26: a file whose functions matched only with GC/1.2.5 in
a project built with GC/1.3.2).
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from decompnet.hostenv import NO_WINDOW

from ... import toolchains
from ...forks import dtksplits
from ...forks.project import ForkError, ForkProject
from ...limits import capped
from . import GAMECUBE, WII, debuginfo, program, sdklib, sourcenames

GC_DEFAULT, WII_DEFAULT = GAMECUBE.usual, WII.usual
REL_EMPTY = "REL/empty.c"
DISC_MAGIC = {b"RVZ\x01": "rvz", b"WIA\x01": "wia", b"WBFS": "wbfs", b"CISO": "ciso"}
GCZ_MAGIC = 0xB10BC001
# a PSP .cso starts with CISO too, then its header's own size (0x18, or 0 from older tools) where a GameCube or Wii
# CISO has its block size (2 MiB by default): not a disc dtk reads
PSP_CISO_HEADER_SIZES = (0, 0x18)
# a disc's header (boot.bin): a magic word says which console's disc it is
GC_DISC_MAGIC, GC_MAGIC_AT = 0xC2339F3D, 0x1C
WII_DISC_MAGIC, WII_MAGIC_AT = 0x5D1C9EA3, 0x18
DISC_HEAD_BYTES = 0x440  # the header: game ID, title and both magics
GAME_ID_CHARS = 6  # GP6E01: game, region, maker
TITLE_START, TITLE_END = 0x20, 0x400
# a program (DOL): 7 text and 11 data sections, as three tables of 18 words (file offsets, addresses, sizes)
DOL_SECTIONS = 18
DOL_TABLE_BYTES = DOL_SECTIONS * 4
DOL_OFFSETS_AT, DOL_ADDRESSES_AT, DOL_SIZES_AT = 0, DOL_TABLE_BYTES, 2 * DOL_TABLE_BYTES
DOL_ENTRY_AT = 0xE0
DOL_HEADER_BYTES = 0x100
DOL_WHOLE_BYTES = 64 << 20  # a file smaller than this is read whole to check it's a DOL, else only its header
RAM_START, RAM_END = 0x80000000, 0x81800000  # the GameCube's 24 MB (the Wii's MEM1): where programs are loaded
# a REL module's header
REL_HEADER_BYTES = 0x40
REL_MAX_SECTIONS = 32
REL_VERSIONS = (1, 3)  # the oldest and newest
REL_MAX_MODULE_ID = 0x10000
REL_VERSION_AT, REL_IMPORTS_AT = 0x1C, 0x28
REL_IMPORT_BYTES = 8  # each import: a module id and where its relocations are
EXTAB_ENTRY_BYTES = 12  # extabindex: (function, size, its extab entry)
MAX_FUNCTION_BYTES = 0x100000  # an exception table's size bigger than this is not a function's
VFS_BATCH = 64  # files copied out of a disc per dtk call
DTK_SECONDS, COPY_SECONDS, BUILD_SECONDS = 600, 1800, 3600
ERROR_TAIL = 300  # how much of a tool's message an error shows
REPAIRS_MAX = 40  # repairs of dtk's split, one at a time, before giving up
_GAME_ID = re.compile(f"[A-Z0-9]{{{GAME_ID_CHARS}}}")


def comment_version(compiler: str) -> int:
    """The `.comment` version dtk writes into split objects, from the CodeWarrior version."""
    if compiler.startswith("Wii"):
        return 14
    m = re.match(r"GC/(\d+)\.(\d+)", compiler)
    major, minor = (int(m.group(1)), int(m.group(2))) if m else (1, 3)
    if major >= 3:
        return 14
    if (major, minor) >= (2, 7):
        return 11
    if (major, minor) >= (1, 3) and "1.3" != compiler[3:]:
        return 10
    return 8


# When CodeWarrior's linker can't link the game's objects (Twilight Princess's modules with the GC 1.3.2 linker:
# "internal linker error"), or links them into other bytes than the game's (TP with 2.6), the game was built with a
# newer one: these are tried in order (TP: 2.7, as its decomp uses).
NEWER_LINKERS = {"GC": ["GC/1.3.2", "GC/2.6", "GC/2.7", "GC/3.0a5"], "Wii": ["Wii/1.0", "Wii/1.1", "Wii/1.3", "Wii/1.7"]}


def _next_linker(compiler: str, log_tail: str) -> str | None:
    """The next newer CodeWarrior linker to try after a link failure, or None."""
    crashed = "internal linker error" in log_tail  # (an undefined symbol is a different problem)
    differs = re.search(r"\.(dol|rel): \S*FAILED", log_tail) is not None  # links, but not into the game's bytes
    if not (crashed or differs):
        return None
    family = NEWER_LINKERS.get(compiler.split("/", 1)[0], [])
    later = family[family.index(compiler) + 1:] if compiler in family else []
    base = Path(toolchains.path("mwcc"))
    return next((v for v in later if (base / v / "mwldeppc.exe").exists()), None)


def _use_linker(root: Path, game_id: str, compiler: str, sources: list[str], rels: bool) -> None:
    cfg = root / "config" / game_id / "config.yml"
    cfg.write_text(re.sub(r"^mw_comment_version: \d+$", f"mw_comment_version: {comment_version(compiler)}",
                          cfg.read_text(encoding="utf-8"), count=1, flags=re.M), encoding="utf-8")
    _write_configure(root, game_id, compiler, sources, rels)


def is_dol(data: bytes) -> bool:
    """A GameCube/Wii program (DOL): 7 text + 11 data section offsets, addresses in 0x80000000-0x81800000."""
    if len(data) < DOL_HEADER_BYTES:
        return False
    offs, addrs, sizes = _dol_tables(data)
    entry = struct.unpack_from(">I", data, DOL_ENTRY_AT)[0]
    used = [(offset, address, size) for offset, address, size in zip(offs, addrs, sizes) if size]
    if not used or not RAM_START <= entry < RAM_END:
        return False
    return all(DOL_HEADER_BYTES <= offset and offset + size <= len(data) and RAM_START <= address < RAM_END
               for offset, address, size in used)


def _dol_tables(dol: bytes) -> tuple[tuple[int, ...], ...]:
    """A DOL's sections: (file offsets, addresses, sizes), 18 each."""
    return tuple(struct.unpack_from(f">{DOL_SECTIONS}I", dol, at)
                 for at in (DOL_OFFSETS_AT, DOL_ADDRESSES_AT, DOL_SIZES_AT))


def disc_kind(head: bytes) -> str | None:
    """GameCube/Wii disc image formats dtk reads (ISO/GCM by magic, compressed formats by their headers)."""
    if len(head) >= GC_MAGIC_AT + 4 and struct.unpack_from(">I", head, GC_MAGIC_AT)[0] == GC_DISC_MAGIC:
        return "gc"
    if len(head) >= WII_MAGIC_AT + 4 and struct.unpack_from(">I", head, WII_MAGIC_AT)[0] == WII_DISC_MAGIC:
        return "wii"
    psp_ciso = head[:4] == b"CISO" and len(head) >= 8 and struct.unpack_from("<I", head, 4)[0] in PSP_CISO_HEADER_SIZES
    if (head[:4] in DISC_MAGIC and not psp_ciso) or (len(head) >= 4 and struct.unpack("<I", head[:4])[0] == GCZ_MAGIC):
        return "packed"
    return None


def _dtk() -> str:
    toolchains.ensure("dtk", log=lambda *_: None)
    return str(toolchains.binary("dtk"))


def _vfs_read(disc: Path, inner: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="decompwtf-disc-") as tmp:
        out = Path(tmp) / Path(inner).name
        res = subprocess.run(capped([_dtk(), "vfs", "cp", f"{disc}:{inner}", str(out)]), capture_output=True, text=True,
                             timeout=DTK_SECONDS, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        if res.returncode != 0 or not out.exists():
            why = (res.stderr or res.stdout).strip()[-ERROR_TAIL:]
            raise ForkError(f"couldn't read {inner} from the disc image: {why}")
        return out.read_bytes()


def disc_id(path: Path) -> str | None:
    """The game ID (e.g. GP6E01) of a GameCube/Wii disc image in any format dtk reads, or None if it isn't one."""
    try:
        with open(path, "rb") as f:
            head = f.read(DISC_HEAD_BYTES)
        kind = disc_kind(head)
        if kind is None:
            return None
        boot = head if kind in ("gc", "wii") else _vfs_read(path, "sys/boot.bin")
    except (OSError, ForkError):
        return None
    gid = boot[:GAME_ID_CHARS].decode("ascii", "replace")
    return gid if _GAME_ID.fullmatch(gid) else None


def vfs_copy(disc: Path, inner: list[str], dest: Path) -> None:
    """Copy files (paths inside the disc, like files/dll/m699Dll.rel) out of a disc image into `dest`."""
    dest.mkdir(parents=True, exist_ok=True)
    for at in range(0, len(inner), VFS_BATCH):
        batch = [f"{disc}:{name}" for name in inner[at:at + VFS_BATCH]]
        res = subprocess.run(capped([_dtk(), "vfs", "cp", "-q", *batch, f"{dest}{os.sep}"]),
                             capture_output=True, text=True, timeout=COPY_SECONDS, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        if res.returncode != 0:
            why = (res.stderr or res.stdout).strip()[-ERROR_TAIL:]
            raise ForkError(f"couldn't copy files out of the disc image: {why}")


def vfs_list(disc: Path) -> list[str]:
    """Every file in a disc image (paths like files/dll/m302Dll.rel)."""
    res = subprocess.run(capped([_dtk(), "vfs", "ls", "-r", "-s", f"{disc}:"]), capture_output=True, text=True,
                         timeout=DTK_SECONDS, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    if res.returncode != 0:
        raise ForkError(f"couldn't list the disc image's files: {(res.stderr or res.stdout).strip()[-ERROR_TAIL:]}")
    return [line.strip() for line in res.stdout.splitlines() if line.strip() and not line.strip().endswith("/")]


def is_rel(data: bytes) -> bool:
    """A REL module: a small module id, up to 32 sections whose table follows the 0x40-byte header (version 1-3)."""
    if len(data) < REL_HEADER_BYTES:
        return False
    module_id, _, _, sections, table = struct.unpack_from(">IIIII", data)
    version = struct.unpack_from(">I", data, REL_VERSION_AT)[0]
    oldest, newest = REL_VERSIONS
    return (0 < module_id < REL_MAX_MODULE_ID and 0 < sections <= REL_MAX_SECTIONS
            and REL_HEADER_BYTES <= table < len(data) and oldest <= version <= newest)


def rel_imports(data: bytes) -> set[int]:
    """The ids of the modules a REL module refers to (its import table; 0 is the program)."""
    if len(data) < REL_IMPORTS_AT + REL_IMPORT_BYTES:
        return set()
    table, size = struct.unpack_from(">II", data, REL_IMPORTS_AT)
    end = min(table + size, len(data) - REL_IMPORT_BYTES + 1)
    return {struct.unpack_from(">I", data, at)[0] for at in range(table, end, REL_IMPORT_BYTES)}


def is_compressed_rel(data: bytes) -> bool:
    """A REL module packed with Sega's SaCompGC (Sonic Adventure DX keeps some of its modules so): the marker sits
    near the start of the file. decompdecomp can't unpack those yet."""
    return b"SaCompGC" in data[:REL_HEADER_BYTES] or b"SACompGC" in data[:REL_HEADER_BYTES]


NLZSS = ":nlzss"  # dtk's VFS suffix that unpacks Nintendo's LZ: New Super Mario Bros. Wii keeps its modules so


def _module_file(path: str) -> str:
    """A module's file name, as dtk copies it out: its last path part, without the VFS's unpacking suffix."""
    return path.removesuffix(NLZSS).replace(":", "/").rsplit("/", 1)[-1]


def disc_modules(disc: Path, packed: list[str] | None = None) -> list[tuple[str, str, str, int]]:
    """The REL modules on a disc: (name, path in the disc, sha1, module id), in the disc's order. Modules can also
    be packed in an archive (Twilight Princess keeps 134 of its 250 in files/RELS.arc): dtk reads those by the
    path "files/RELS.arc:mmem/d_a_bg.rel". Archives are looked into when their name says they hold RELs. A module
    compressed with Nintendo's LZ (a Wii game's files/rels/d_profileNP.rel.LZ) is read unpacked, through dtk's
    ":nlzss" suffix: its sha1 is the unpacked module's, which the build makes.
    `packed`: gets the paths of modules compressed in a way decompdecomp can't read (see is_compressed_rel)."""
    files = vfs_list(disc)
    rels = [f for f in files if f.lower().endswith(".rel")]
    rels += [f + NLZSS for f in files if f.lower().endswith(".rel.lz")]
    for arc in (f for f in files if re.search(r"rel", Path(f).name, re.I) and Path(f).suffix.lower() in (".arc", ".szs", ".carc")):
        try:
            rels += [f"{arc}:{inner}" for inner in vfs_list(Path(f"{disc}:{arc}")) if inner.lower().endswith(".rel")]
        except ForkError:
            continue
    if not rels:
        return []
    out, names = [], set()
    unique = len({_module_file(r) for r in rels}) == len(rels)
    with tempfile.TemporaryDirectory(prefix="decompwtf-rels-") as tmp:
        if unique:  # all at once; else one folder each (two modules may share a file name in different folders)
            vfs_copy(disc, rels, Path(tmp) / "all")
        for i, rel in enumerate(rels):
            if not unique:
                vfs_copy(disc, [rel], Path(tmp) / str(i))
            data = (Path(tmp) / ("all" if unique else str(i)) / _module_file(rel)).read_bytes()
            if not is_rel(data):
                if packed is not None and is_compressed_rel(data):
                    packed.append(rel)
                continue
            stem = re.sub(r"\.rel(\.lz)?$", "", _module_file(rel), flags=re.I)
            name = re.sub(r"[^A-Za-z0-9_]", "_", stem) or f"module{i}"
            while name in names:
                name += "_"
            names.add(name)
            out.append((name, rel, hashlib.sha1(data).hexdigest(), struct.unpack(">I", data[:4])[0]))
    return out


def game_info(path: Path) -> dict:
    """What the user dropped: {"platform": gc|wii, "id", "title", "kind": dol|disc, "dol": bytes}."""
    with open(path, "rb") as f:
        head = f.read(DISC_HEAD_BYTES)
    if is_dol(path.read_bytes() if path.stat().st_size < DOL_WHOLE_BYTES else head):
        dol = path.read_bytes()
        stem = re.sub(r"[^A-Z0-9]", "", path.stem.upper())[:GAME_ID_CHARS]
        game_id = stem if len(stem) >= 4 and stem != "MAIN" else "G" + hashlib.sha1(dol).hexdigest()[:5].upper()
        return {"platform": "gc", "id": game_id, "title": path.stem, "kind": "dol", "dol": dol}
    kind = disc_kind(head)
    if kind is None:
        raise ForkError("this isn't a GameCube or Wii disc image or program (DOL)")
    boot = head if kind in ("gc", "wii") else _vfs_read(path, "sys/boot.bin")
    platform = "wii" if struct.unpack_from(">I", boot, WII_MAGIC_AT)[0] == WII_DISC_MAGIC else "gc"
    game_id = boot[:GAME_ID_CHARS].decode("ascii", "replace")
    if not _GAME_ID.fullmatch(game_id):
        raise ForkError("the disc header has no valid game ID")
    title = boot[TITLE_START:TITLE_END].split(b"\0", 1)[0].decode("ascii", "replace").strip() or game_id
    return {"platform": platform, "id": game_id, "title": title, "kind": "disc", "dol": _vfs_read(path, "sys/main.dol")}


def tool_args() -> list[str]:
    """configure.py arguments pointing at decompdecomp's pinned tools."""
    for tid in ("dtk", "gc-wii-binutils", "objdiff-cli", "sjiswrap", "wibo"):
        if tid != "wibo" or (os.name != "nt" and toolchains.get("wibo").supported):
            toolchains.ensure(tid, log=lambda *_: None)
    if toolchains.installed("mwcc") is None:
        raise ForkError("GameCube and Wii games are built with CodeWarrior, which is proprietary: install it in Setup "
                        "(Metrowerks CodeWarrior) if you accept that, then try again")
    args = ["--dtk", str(toolchains.binary("dtk")), "--binutils", str(toolchains.path("gc-wii-binutils")),
            "--compilers", str(toolchains.path("mwcc")), "--objdiff", str(toolchains.binary("objdiff-cli")),
            "--sjiswrap", str(toolchains.binary("sjiswrap"))]
    if toolchains.get("wibo").supported and os.name != "nt":  # configure.py has --wrapper only off Windows
        args += ["--wrapper", str(toolchains.binary("wibo"))]
    return args


TYPES_H = """/* Basic types for this decompilation (CodeWarrior conventions). Agents add structs and prototypes here or in
 * new headers next to it. */
#ifndef COMMON_H
#define COMMON_H

typedef signed char s8;
typedef unsigned char u8;
typedef signed short s16;
typedef unsigned short u16;
typedef signed long s32;
typedef unsigned long u32;
typedef signed long long s64;
typedef unsigned long long u64;
typedef float f32;
typedef double f64;
typedef int BOOL;
#define TRUE 1
#define FALSE 0
#ifndef NULL
#define NULL ((void*)0)
#endif

#endif
"""


def _libs_block(compiler: str, sources: list[str], rels: bool = False) -> str:
    """The program's source files, and the REL modules' (auto/<module>/...: compiled without small data, as RELs
    are, since a module can't reach the program's small data sections)."""
    def lib(name: str, cflags: str, files: list[str]) -> str:
        objects = "".join(f'            Object({"Matching" if s == REL_EMPTY else "NonMatching"}, "{s}"),\n' for s in files)
        return f'''    {{
        "lib": "{name}",
        "mw_version": config.linker_version,
        "cflags": {cflags},
        "progress_category": "game",
        "objects": [
{objects}        ],
    }},
'''
    main = [s for s in sources if s.count("/") == 1]
    modules = ([REL_EMPTY] if rels else []) + [s for s in sources if s.count("/") > 1]
    return "config.libs = [\n" + lib("game", "cflags_base", main) + (lib("modules", "cflags_rel", modules) if modules else "") + "]\n\n\n"


def _write_configure(root: Path, game_id: str, compiler: str, sources: list[str], rels: bool = False) -> None:
    p = root / "configure.py"
    s = p.read_text(encoding="utf-8")
    s = re.sub(r'VERSIONS = \[\n.*?\n\]', f'VERSIONS = [\n    "{game_id}",  # 0\n]', s, count=1, flags=re.S)
    s = re.sub(r'^config\.linker_version = ".*"$', f'config.linker_version = "{compiler}"', s, count=1, flags=re.M)
    if "config.shift_jis = False" not in s:  # sources are plain C (turn it back on for Japanese string literals)
        s = s.replace(f'config.linker_version = "{compiler}"', f'config.linker_version = "{compiler}"\nconfig.shift_jis = False', 1)
    if rels and "config.rel_empty_file" not in s:  # what an empty module is linked from (marked Matching)
        s = s.replace("config.shift_jis = False", f'config.shift_jis = False\nconfig.rel_empty_file = "{REL_EMPTY}"', 1)
        (root / "src" / REL_EMPTY).parent.mkdir(parents=True, exist_ok=True)
        (root / "src" / REL_EMPTY).write_text("", encoding="utf-8")
    start = s.index("config.libs = [")
    end = s.index("# Optional callback to adjust link order")
    p.write_text(s[:start] + _libs_block(compiler, sources, rels) + s[end:], encoding="utf-8")


# ------------------------------------------------------------------ each source file's compiler (issue #26)

# dtk-template builds every Object(...) with its library's mw_version ("mw_version": config.linker_version in what
# _libs_block writes), unless the Object names one: Object(NonMatching, "game/x.c", mw_version="GC/1.2.5") builds
# that file with another CodeWarrior. One file needing another version than the project's is what an agent found on a
# GameCube game (issue #26: its code matched 100% with GC/1.2.5 while the project built everything with GC/1.3.2).
_LINKER_VERSION = re.compile(r'^config\.linker_version\s*=\s*"([^"]*)"', re.M)
_MW_VERSION = re.compile(r'\bmw_version\s*=\s*(["\'])(.*?)\1')


def _read(path: Path) -> str:
    """A project file as it is on disk, its line endings kept too (a project made on Windows has CRLF)."""
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    """Write a project file in one step: a build reading it meanwhile sees the old text or the new one, never half."""
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    tmp.replace(path)


def configured_compiler(root: Path) -> str | None:
    """The project's own CodeWarrior version: configure.py's config.linker_version, what each of its libraries builds
    with (None: configure.py doesn't say)."""
    try:
        found = _LINKER_VERSION.search(_read(root / "configure.py"))
    except OSError:
        return None
    return found.group(1) if found else None


def _configure(root: Path) -> str:
    """configure.py's text, for a change that must write it: a project without one is not set up."""
    try:
        return _read(root / "configure.py")
    except OSError:
        raise ForkError("configure.py isn't there: this project's build setup is missing (set the project up again)") from None


def object_name(source_dir: str, source: str) -> str:
    """A source file as configure.py's Object(...) names it: `source` is relative to the project, as objdiff.json
    names it, and configure.py's paths start at config.src_dir."""
    prefix = source_dir.strip("/") + "/"
    return source[len(prefix):] if source.startswith(prefix) else source


def _entry(text: str, name: str) -> tuple[int, int] | None:
    """Where the Object(...) entry that builds `name` (a path relative to the source directory) starts and ends."""
    for lib in dtksplits.libs(text):
        for path, start, end in lib.objects:
            if path == name:
                return start, end
    return None


@functools.lru_cache(maxsize=4)
def _versions(text: str) -> dict[str, str]:
    """{Object path: the mw_version it names ("" when it names none)} in configure.py's `text`, read once per version
    of the file: the app asks for each source file's compiler when it measures a project, and a big game's configure.py
    has thousands of entries. The text is the cache's key, so an edited file is read anew."""
    out = {}
    for lib in dtksplits.libs(text):
        for path, start, end in lib.objects:
            found = _MW_VERSION.search(text[start:end])
            out[path] = found.group(2) if found else ""
    return out


def object_compiler(root: Path, source_dir: str, source: str) -> str | None:
    """The CodeWarrior version a source file's Object(...) names for itself; None: it builds with the project's own
    (and a file configure.py doesn't list has none either)."""
    try:
        text = _read(root / "configure.py")
    except OSError:
        return None
    return _versions(text).get(object_name(source_dir, source)) or None


def _with_compiler(entry: str, compiler: str | None) -> str:
    """An Object(...) entry, on one line or over several, with `compiler` as its mw_version (None: without one).
    Everything else it names (extra_cflags, its status, its path) stays as it was."""
    return _with_keyword(entry, "mw_version", r'(["\']).*?\1', None if compiler is None else f'"{compiler}"')


_EXTRA_CFLAGS = r"\[[^\]]*\]"  # extra_cflags=[...]: a list of strings, none with a bracket in it


def _with_keyword(entry: str, key: str, value_re: str, value: str | None) -> str:
    """An Object(...) entry with `key`=`value` (Python text: '"GC/1.2.5"', '["-O4,s"]'; None: without the keyword).
    `value_re`: what the keyword's value looks like, to find one there already."""
    found = re.search(rf"\b{key}\s*=\s*{value_re}", entry, re.S)
    if value is None:
        if not found:
            return entry
        own_line = re.compile(rf"\r?\n[ \t]*{key}\s*=\s*{value_re},?", re.S)
        if own_line.search(entry):  # the keyword has a line of its own: the line goes with it
            return own_line.sub("", entry, count=1)
        return re.sub(rf",\s*{key}\s*=\s*{value_re}", "", entry, count=1, flags=re.S)  # mid-line: the comma too
    if found:  # replace it, never add a second
        return entry[:found.start()] + f"{key}={value}" + entry[found.end():]
    close = entry.rfind(")")
    end = re.search(r"\r?\n([ \t]*)\)\s*$", entry) if "\n" in entry[:close] else None
    if end is None:  # the call's last argument is on the line its closing parenthesis is on
        head = entry[:close].rstrip()
        return head + (" " if head.endswith(",") else ", ") + f"{key}={value}" + entry[close:]
    first = re.match(r"Object\(\r?\n([ \t]*)", entry)
    newline = "\r\n" if entry[end.start():].startswith("\r\n") else "\n"
    head = entry[:end.start()].rstrip()
    if not head.endswith(","):
        head += ","
    indent = first.group(1) if first else end.group(1) + "    "
    return head + newline + indent + f"{key}={value}," + entry[end.start():]


def object_flags(root: Path, source_dir: str, source: str) -> list[str]:
    """A source file's own CodeWarrior flags: its Object(...)'s extra_cflags ([] when it names none, or configure.py
    doesn't build it)."""
    import ast

    try:
        text = _read(root / "configure.py")
    except OSError:
        return []
    span = _entry(text, object_name(source_dir, source))
    found = re.search(rf"\bextra_cflags\s*=\s*({_EXTRA_CFLAGS})", text[span[0]:span[1]]) if span else None
    try:
        flags = ast.literal_eval(found.group(1)) if found else []
    except (ValueError, SyntaxError):  # a list built from names: the project's own, not one written here
        return []
    return [f for f in flags if isinstance(f, str)]


def set_file_flags(root: Path, source_dir: str, source: str, flags: list[str]) -> None:
    """Make configure.py build `source` with `flags` on top of the project's (its Object's extra_cflags; none: the
    keyword goes), in one atomic write."""
    path = root / "configure.py"
    text = _configure(root)
    span = _entry(text, object_name(source_dir, source))
    if span is None:
        raise ForkError(f"{source} isn't one of the project's source files: configure.py doesn't build it")
    entry = _with_keyword(text[span[0]:span[1]], "extra_cflags", _EXTRA_CFLAGS,
                          json.dumps(list(flags)) if flags else None)
    _write(path, text[:span[0]] + entry + text[span[1]:])


def set_file_compiler(root: Path, source_dir: str, source: str, compiler: str, own: str) -> None:
    """Make configure.py build `source` with `compiler`, in one atomic write; the project's own (`own`) needs no
    keyword, since every library of a project decompdecomp made builds with config.linker_version."""
    path = root / "configure.py"
    text = _configure(root)
    span = _entry(text, object_name(source_dir, source))
    if span is None:
        raise ForkError(f"{source} isn't one of the project's source files: configure.py doesn't build it")
    entry = _with_compiler(text[span[0]:span[1]], None if compiler == own else compiler)
    _write(path, text[:span[0]] + entry + text[span[1]:])


def set_own_compiler(root: Path, source_dir: str, compiler: str, own: str, sources: list[str]) -> None:
    """Make `compiler` configure.py's config.linker_version, each of `sources` keeping the version it had: its Object
    names that version when it differs from the new own, and loses the keyword when it is the new own. A source
    configure.py doesn't list is left alone."""
    path = root / "configure.py"
    text = _configure(root)
    spans = sorted({span for source in sources if (span := _entry(text, object_name(source_dir, source)))}, reverse=True)
    for start, end in spans:  # back to front: an edit doesn't move the entries before it
        entry = text[start:end]
        found = _MW_VERSION.search(entry)
        version = found.group(2) if found else own
        text = text[:start] + _with_compiler(entry, None if version == compiler else version) + text[end:]
    _write(path, _LINKER_VERSION.sub(f'config.linker_version = "{compiler}"', text, count=1))


def file_ranges(root: Path, version: str, source_dir: str) -> dict[str, list[tuple[int, int]]]:
    """{source file (relative to the project): [(start, end)]} of its .text (or .textN), from the splits.txt of the
    program and of every module (Settings switches the files whose code is in an address range). A module's addresses
    are offsets in the module, as its splits.txt has them."""
    out: dict[str, list[tuple[int, int]]] = {}
    prefix = source_dir.strip("/") + "/"
    for path in sorted((root / "config" / version).rglob("splits.txt")):
        for f in dtksplits.Splits.parse(_read(path)).files:
            for sec, rng in f.sections.items():
                if re.fullmatch(r"\.text\d*", sec):
                    out.setdefault(prefix + f.name, []).append(rng)
    return out


def _build(fp: ForkProject, log) -> tuple[bool, str]:
    ok, tail = fp.run([sys.executable, "configure.py", *tool_args()], log=log)
    if not ok:
        return False, tail
    return fp.run(["ninja"], log=log, timeout=BUILD_SECONDS)


_SECTION_LINE = re.compile(r"^\t(\S+)(\s+type:\w+.*)$")


def _unique_sections(root: Path, game_id: str) -> list[str]:
    """dtk names the program's sections from their kind and order. A game whose linker script added a section of its
    own (Mario Kart: Double Dash!! keeps archives in a .BINARY section before .rodata) gets two of one name, which dtk
    writes into splits.txt and then refuses to read back ("Multiple sections with name .rodata"). Keep the usual name
    on the last of them, where the standard layout has it, give the others names of their own, and let dtk analyse
    the program again with those names (its symbols name sections too, so they start over). Returns the new names."""
    renamed = []
    for path in [root / "config" / game_id / "splits.txt", *sorted((root / "config" / game_id / "rels").glob("*/splits.txt"))]:
        renamed += _unique_in(path)
    return renamed


# CodeWarrior's REL modules keep their sections at fixed indices; dtk calls one it can't place ".section<i>"
REL_SECTIONS = {1: (".text", "code"), 2: (".ctors", "rodata"), 3: (".dtors", "rodata"), 4: (".rodata", "rodata"),
                5: (".data", "data"), 6: (".bss", "bss")}


def _standard_module_sections(root: Path, game_id: str) -> list[str]:
    """A module's sections as CodeWarrior names them by index (REL_SECTIONS), where dtk's names would break the
    build: a section it couldn't name (Mario Party 4's nisDll: 16 bytes of constants as ".section4", type data) is
    left out of the rebuilt module, and sections it named alike by their contents (a Wii game's d_a_obj_eff: its
    4-byte .ctors, .dtors and .rodata all ".rodata", its .data ".section5") stop dtk reading the module back
    ("Multiple sections with name .rodata"), while the names _unique_sections would give them (.rodata1) crash
    CodeWarrior's linker. A module's sections are listed in their index order, .text (1) first, so a section's index
    is its place in the list plus one, as a ".sectionN" in it confirms; where one says otherwise, only those are
    named. A name is given when no other section of the module has it, and dtk analyses the module again. Returns the
    names given. (Before _unique_sections: a module's duplicates are CodeWarrior's names, not new ones.)"""
    named = []
    for path in sorted((root / "config" / game_id / "rels").glob("*/splits.txt")):
        lines, names = _splits_sections(path)
        if not lines:
            continue
        unnamed = {i: int(k.group(1)) for i, name in enumerate(names) if (k := re.fullmatch(r"\.section(\d+)", name or ""))}
        in_order = all(index == i + 1 for i, index in unnamed.items())
        changed = False
        for i, name in enumerate(names):
            alike = name is not None and names.count(name) > 1
            if i not in unnamed and not (alike and in_order):
                continue
            standard = REL_SECTIONS.get(unnamed.get(i, i + 1))
            if standard is None or standard[0] == name or standard[0] in names[:i] + names[i + 1:]:
                continue
            align = re.search(r"align:\d+", lines[i])
            lines[i] = f"\t{standard[0]:<11} type:{standard[1]}" + (f" {align.group(0)}" if align else "")
            names[i] = standard[0]
            named.append(f"{path.parent.name} {standard[0]}")
            changed = True
        if changed:
            path.write_text("Sections:\n" + "\n".join(lines) + "\n", encoding="utf-8")
            (path.parent / "symbols.txt").unlink(missing_ok=True)
    return named


def _splits_sections(path: Path) -> tuple[list[str], list[str | None]]:
    """The section lines and their names from a splits.txt `Sections:` block, in index order."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return [], []
    m = re.search(r"^Sections:\n((?:\t.*\n?)+)", text, re.M)
    if not m:
        return [], []
    lines = m.group(1).rstrip("\n").split("\n")
    names = [(_SECTION_LINE.match(line) or [None, None])[1] for line in lines]
    return lines, names


def _splits_section(splits: Path, index: int) -> str | None:
    """The section name at `index` in a splits.txt, when present (#316: dtk errors identify sections by index,
    and a program with multiple `.text` sections renames earlier ones to `.text3` etc. in `splits.txt`)."""
    _, names = _splits_sections(splits)
    if 0 <= index < len(names) and names[index]:
        return names[index]
    return None


def _section_name(splits: Path, index: int) -> str:
    """dtk's section `index` by its name in a splits.txt, else `.text`. Before dtk has written splits.txt (its first
    analysis failed) nothing else says: `dtk dol info` runs the same function analysis before it prints the sections,
    so it fails the same way."""
    return _splits_section(splits, index) or ".text"


# the object a dtk error is about, as dtk names it in the error's context: "While loading object 'd_a_bg.rel'" (the
# file's name alone, a module's or the program's main.dol) or "While processing object 'd_a_bg.rel' (module d_a_bg ID
# 3)" (seen on a Wii game's disc: a REL in an archive, RELS.arc:rels/mmem/d_a_bg.rel)
_CONTEXT = re.compile(r"While (?:loading|processing) object '([^']+)'(?: \(module (?:(\S+) )?ID (\d+)\))?")
PROGRAM_START = 0x80000000  # where a program's addresses start; a module's are offsets in its sections


def _failing_object(root: Path, game_id: str, log_tail: str) -> tuple[Path, Path] | None:
    """(symbols.txt, splits.txt) of the object dtk's error is about: the program's (module ID 0, or the program's own
    file), or the REL module config.yml lists with that file name (its addresses are offsets in the module's sections,
    its section indices the module's: .text is 0). None when two modules share the name, or none has it. An error
    without a context is taken for the program's (_overlap_hint checks its addresses are)."""
    config = root / "config" / game_id
    program = (config / "symbols.txt", config / "splits.txt")
    m = _CONTEXT.search(log_tail)
    if m is None or m.group(3) == "0":
        return program
    try:
        text = (config / "config.yml").read_text(encoding="utf-8")
    except OSError:
        text = ""

    def base(path: str) -> str:  # (a compressed module's config path ends in dtk's :nlzss: its file is before it)
        return re.split(r"[/\\:]", path.removesuffix(NLZSS))[-1]
    named = base(m.group(1))
    top = re.search(r"^object: (\S+)", text, re.M)
    if m.group(3) is None and base(top.group(1) if top else "sys/main.dol") == named:
        return program
    found = []
    for block in re.finditer(r"^- object: (\S+)\n((?:  [^\n]*\n?)*)", text, re.M):
        if base(block.group(1)) != named:
            continue
        sym = re.search(r"^  symbols: (\S+)", block.group(2), re.M)
        spl = re.search(r"^  splits: (\S+)", block.group(2), re.M)
        if sym and spl:
            found.append((root / sym.group(1), root / spl.group(1)))
    return found[0] if len(found) == 1 else None


def _unique_in(path: Path) -> list[str]:
    lines, names = _splits_sections(path)
    if not lines:
        return []
    renamed = []
    for i, name in enumerate(names):
        if name and names.count(name) > 1 and name in names[i + 1:]:
            new, k = f"{name}{i}", i  # letters and digits only: dtk reads no other section names in symbols.txt
            while new in names:
                k += 1
                new = f"{name}{k}"
            names[i] = new
            lines[i] = f"\t{new:<11} {_SECTION_LINE.match(lines[i]).group(2).strip()}"  # dtk's own layout
            renamed.append(new)
    if renamed:
        path.write_text("Sections:\n" + "\n".join(lines) + "\n", encoding="utf-8")
        (path.parent / "symbols.txt").unlink(missing_ok=True)
    return renamed


def _name_entry(root: Path, game_id: str, dol: bytes) -> bool:
    """CodeWarrior links from __start: make sure the program's entry point carries that name."""
    path = root / "config" / game_id / "symbols.txt"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    if re.search(r"^__start = ", text, re.M):
        return False
    entry = struct.unpack_from(">I", dol, DOL_ENTRY_AT)[0]
    new, n = re.subn(rf"^\w+ = (\.(?:init|text)\d*):0x{entry:08X};", rf"__start = \1:0x{entry:08X};", text, count=1, flags=re.M)
    if n:
        path.write_text(new, encoding="utf-8")
    return bool(n)


_OVERLAP = re.compile(r"Overlapping functions (\d+):0x([0-9A-Fa-f]+)-\d+:0x([0-9A-Fa-f]+) -> \d+:0x([0-9A-Fa-f]+)")


def differing_files(root: Path, game_id: str, log_tail: str) -> list[str] | None:
    """The files that rebuilt but not into the game's bytes, when that's what the build's failure is (its checksum
    step: dtk asked again, as the build's output can be too long to keep); None when something else failed."""
    if not re.search(r"\.(dol|rel): \S*FAILED|build\.sha1", log_tail) or "internal linker error" in log_tail:
        return None
    if any(e != f"build/{game_id}/ok" for e in re.findall(r"^FAILED: (?:\[code=\d+\] )?(\S+)", log_tail, re.M)):
        return None  # another step failed (what's on disk may be from an earlier build)
    res = subprocess.run(capped([_dtk(), "shasum", "-c", f"config/{game_id}/build.sha1"]), cwd=root, capture_output=True,
                         text=True, timeout=DTK_SECONDS, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in (res.stdout + res.stderr).splitlines()]
    results = [re.match(r"^(\S+\.(?:dol|rel)): (OK|FAILED)$", ln) for ln in lines]
    if any(m is None for m, ln in zip(results, lines) if re.search(r"\.(dol|rel)\b", ln)):
        return None  # a file is missing or unreadable: the build didn't get that far
    failed = [Path(m.group(1)).name for m in results if m and m.group(2) == "FAILED"]
    return failed or None


def _overlap_hint(root: Path, game_id: str, log_tail: str) -> str | None:
    """dtk stops at "Overlapping functions A-B -> C" when hand-written code looks like a function starting inside
    another: Mario Kart Wii's DWCi_Np_CPUCopyFast, a copy routine with entry points of its own, which dtk's first
    analysis cuts in two and then can't read back. The fix is the community's: one function. A function of dtk's
    that ends right where A starts gets A's code too (up to B); otherwise A is declared to end where C starts.
    A REL module's overlap is said in its own symbols.txt, with its own sections (_failing_object).
    Returns the address it changed, or None when there's nothing left to try."""
    m = _OVERLAP.search(log_tail)
    if not m:
        return None
    where = _failing_object(root, game_id, log_tail)
    if where is None:
        return None
    path, splits = where
    sec_idx = int(m.group(1))
    start, end, inner = int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16)
    if (path == root / "config" / game_id / "symbols.txt") != (start >= PROGRAM_START):
        return None  # a module's offset said of the program, or a program's address of a module: not this object's
    # #316: resolve the section index from splits.txt (e.g. `.text3` on a DOL with multiple `.text` sections)
    # instead of hardcoding `.text`, which would point at the last `.text` range after `_unique_sections`.
    section = _section_name(splits, sec_idx)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    line_re = rf"^(\S+) = {re.escape(section)}:0x([0-9A-Fa-f]{{8}});(.*?)size:0x([0-9A-Fa-f]+)(.*)$"
    lines = text.splitlines()
    at = next((i for i, ln in enumerate(lines) if (mm := re.match(line_re, ln)) and int(mm.group(2), 16) == start), None)
    before = next((i for i, ln in enumerate(lines) if (mm := re.match(line_re, ln))
                   and int(mm.group(2), 16) + int(mm.group(4), 16) == start and "type:function" in ln), None)
    if before is not None:  # one function: the one before takes A's code
        mm = re.match(line_re, lines[before])
        lines[before] = f"{mm.group(1)} = {section}:0x{mm.group(2)};{mm.group(3)}size:0x{end - int(mm.group(2), 16):X}{mm.group(5)}"
        if at is not None:
            del lines[at]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"0x{int(mm.group(2), 16):08X}"
    size = f"size:0x{inner - start:X}"
    if at is not None:
        if re.search(rf"\b{size}\b", lines[at]):
            return None  # already said: dtk didn't take it
        mm = re.match(line_re, lines[at])
        lines[at] = f"{mm.group(1)} = {section}:0x{mm.group(2)};{mm.group(3)}{size}{mm.group(5)}"
    else:
        lines = [ln for ln in lines if not re.match(rf"^\S+ = \S+:0x{start:08X};", ln)]
        lines.append(f"fn_{start:08X} = {section}:0x{start:08X}; // type:function {size}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"0x{start:08X}"


_MISSING_FUNCTION = re.compile(r"Failed to find function symbol @ (\d+):0x([0-9A-Fa-f]{8})")


def game_dol(root: Path, version: str) -> bytes | None:
    """The game's program (a DOL) a project keeps: its manifest's game path, or where an import puts one. A project
    made from a disc keeps the disc, not its DOL: that is extracted once, into the app's state folder, because
    reading a compressed disc for it is slow."""
    cached = root / ".decomp-wtf" / f"main-{version}.dol"
    for path in (cached, root / "orig" / version / "sys" / "main.dol", root / "orig" / version / "main.dol"):
        if path.is_file():
            return path.read_bytes()
    try:
        manifest = json.loads((root / ".decomp.wtf.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    rel = (manifest.get("game") or {}).get("path")
    path = root / rel if rel else None
    if path is None or not path.is_file():
        return None
    try:
        if path.stat().st_size < DOL_WHOLE_BYTES and is_dol(path.read_bytes()):
            return path.read_bytes()
        dol = game_info(path)["dol"]  # (a disc: dtk reads its sys/main.dol)
    except (ForkError, OSError):
        return None
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(dol)
    return dol


def project_platform(root: Path) -> str:
    """The console a dtk-template project is for: "gc" or "wii", from its game's ID or the CodeWarrior version its
    configure.py builds with (a Wii project may use a GC linker, as Twilight Princess does, so the ID comes first);
    "" when it says neither."""
    try:
        text = _read(root / "configure.py")
    except OSError:
        text = ""
    m = re.search(r'VERSIONS\s*=\s*\[\s*"([A-Za-z0-9]{4,6})"', text)
    gid = m.group(1) if m else next(iter(sorted(p.parent.name for p in (root / "config").glob("*/config.yml"))), "")
    if gid and gid != "GAMEID":  # (the template's placeholder says nothing)
        if gid[:1] == "R":
            return "wii"
        if gid[:1] == "G":
            return "gc"
    for pattern in (r'config\.linker_version\s*=\s*"([^"]+)"', r'"mw_version"\s*:\s*"([^"]+)"'):
        found = re.search(pattern, text)
        if found:
            if found.group(1).startswith("Wii/"):
                return "wii"
            if found.group(1).startswith("GC/"):
                return "gc"
    return "gc" if gid[:1] == "D" else ""


def _dol_read(dol: bytes, address: int, size: int) -> bytes:
    """`size` bytes of the program at `address` (empty when no section of the file holds them)."""
    for offset, start, length in zip(*_dol_tables(dol)):
        if length and start <= address and address + size <= start + length:
            return dol[offset + address - start:offset + address - start + size]
    return b""


def _exception_table_size(dol: bytes, address: int, sections: list[tuple[str, int, int]]) -> int | None:
    """The size the game's exception table gives the function at `address`: extabindex is a list of 12-byte entries
    (function, size, its extab entry), in the section dtk names extabindex."""
    for name, start, size in sections:
        if name != "extabindex":
            continue
        table = _dol_read(dol, start, size)
        for at in range(0, len(table) - EXTAB_ENTRY_BYTES + 1, EXTAB_ENTRY_BYTES):
            fn, length, _ = struct.unpack_from(">III", table, at)
            if fn == address and 0 < length < MAX_FUNCTION_BYTES:
                return length
    return None


def _declare_function(root: Path, game_id: str, dol: bytes, log_tail: str) -> tuple[str, int] | None:
    """dtk's analysis ends a function at a zeroed word inside it (CodeWarrior leaves some in real functions: RoadKill
    at 0x8004C13C), and then the function its exception table lists doesn't exist ("Failed to find function symbol").
    Declare it in symbols.txt with the table's size (dtk keeps the symbols it's given). Returns (address, size)."""
    m = _MISSING_FUNCTION.search(log_tail)
    if not m or not re.search(r"While processing object '[^']*' \(module ID 0\)", log_tail):
        return None  # (a module's table is relocated at load time: its addresses aren't in the file)
    sec_idx, address = int(m.group(1)), int(m.group(2), 16)
    sections = _dtk_sections(dol)
    size = _exception_table_size(dol, address, sections)
    section = next((s for s in sections if s[1] <= address < s[1] + s[2]), None)
    if size is None or section is None:
        return None
    sec_name = _splits_section(root / "config" / game_id / "splits.txt", sec_idx) or section[0]
    path = root / "config" / game_id / "symbols.txt"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if re.search(rf"^\S+ = {re.escape(sec_name)}:0x{address:08X}; // type:function size:0x{size:X}\b", text, re.M):
        return None  # already declared, and dtk still fails: something else is wrong
    lines = [ln for ln in text.splitlines() if not re.match(rf"^\S+ = \S+:0x{address:08X};", ln)]
    lines.append(f"fn_{address:08X} = {sec_name}:0x{address:08X}; // type:function size:0x{size:X}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"0x{address:08X}", size


def _dtk_sections(dol: bytes) -> list[tuple[str, int, int]]:
    """(name, address, size) of the program's sections, named as dtk names them."""
    with tempfile.TemporaryDirectory(prefix="decompwtf-dol-") as tmp:
        (Path(tmp) / "main.dol").write_bytes(dol)
        res = subprocess.run(capped([_dtk(), "dol", "info", str(Path(tmp) / "main.dol")]), capture_output=True,
                             text=True, timeout=DTK_SECONDS, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    table = res.stdout.split("Sections:", 1)[-1].split("\n\n", 1)[0]
    return [(m.group(1), int(m.group(2), 16), int(m.group(3), 16))
            for m in re.finditer(r"^[ \t]*(\S+) \| 0x([0-9A-Fa-f]+)\s*\| 0x([0-9A-Fa-f]+)\s*\|", table, re.M)]


_UNALIGNED = re.compile(r"Unaligned symbol entry @ 0x([0-9A-Fa-f]{8})")
WORD = 4


def _block_relocation(root: Path, game_id: str, dol: bytes, log_tail: str) -> str | None:
    """dtk stops writing a data unit's assembly at "Unaligned symbol entry @ X" when a relocation it found in the
    program's data (a word that looks like an address, inside strings) runs across the start of a symbol: Super Mario
    Galaxy's .data at 0x805668DC, two bytes before a string at 0x805668DE. Its decomp blocks that relocation in
    config.yml (block_relocations: - source: .data:0x805668DC), and so does this: the word holding X, by its section's
    name in splits.txt. Returns the place blocked, None when it isn't such an error or that place is blocked already.
    (The program's only: a module's data is relocated by the module's own table.)"""
    m = _UNALIGNED.search(log_tail)
    context = _CONTEXT.search(log_tail)
    if not m or (context is not None and context.group(3) not in (None, "0")):
        return None
    addr = int(m.group(1), 16)
    source = addr & ~(WORD - 1)
    if source == addr or addr < PROGRAM_START:
        return None
    sections = _dtk_sections(dol)
    index = next((i for i, (_, start, size) in enumerate(sections) if start <= source < start + size), None)
    if index is None:
        return None
    section = _splits_section(root / "config" / game_id / "splits.txt", index) or sections[index][0]
    path = root / "config" / game_id / "config.yml"
    text = path.read_text(encoding="utf-8")
    entry = f"- source: {section}:0x{source:08X}"
    if entry in text:
        return None
    if re.search(r"^block_relocations:\n", text, re.M):
        text = re.sub(r"^block_relocations:\n", f"block_relocations:\n{entry}\n", text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + f"\nblock_relocations:\n{entry}\n"
    path.write_text(text, encoding="utf-8")
    return f"{section}:0x{source:08X}"


def _source_name(module: str | None, section: str, start: int) -> str:
    """The source file a stretch of code dtk found gets: auto/text_<start>.c (a module's in auto/<module>/). A module's
    addresses are offsets in each of its sections, so two code sections can both start at 0: a file is named after
    its section and start (text_00000000.c, text1_00000000.c; the program's .text3 is text3_80005E40.c)."""
    file = f"{section.lstrip('.')}_{start:08X}.c"
    return f"auto/{file}" if module is None else f"auto/{module}/{file}"


def _symbol_addresses(root: Path, game_id: str, module: str | None) -> dict[str, list[tuple[str, int]]]:
    """{name: [(section, address)]} of the program's symbols.txt, or a module's (its addresses are section offsets)."""
    config = root / "config" / game_id
    out: dict[str, list[tuple[str, int]]] = {}
    for sym in sdklib.symbols(config / "symbols.txt" if module is None else config / "rels" / module / "symbols.txt"):
        out.setdefault(sym.name, []).append((sym.section, sym.addr))
    return out


def _unit_start(elf, symbol: str, section: str, addresses: dict[str, list[tuple[str, int]]]) -> int | None:
    """Where a unit dtk named after its first symbol (auto_fn_8004AF50_text) starts: that symbol's address, less its
    offset in the unit's object. A name dtk made up says its address (fn_8004AF50; a module's fn_1_40 its offset):
    the SDK's names replace some in symbols.txt before the units are read (pformatter, StringWrite). None when
    neither says. dtk drops a name's leading underscores in its unit's (__pformatter's unit is auto_pformatter_text)."""
    symbol = next((s for s in (symbol, f"_{symbol}", f"__{symbol}") if s in addresses), symbol)
    found = addresses.get(symbol) or []
    at = [a for s, a in found if s == section] or ([found[0][1]] if len(found) == 1 else [])
    if not at and (made_up := re.fullmatch(r"(?:fn|lbl|func)_(?:\d+_)?([0-9A-Fa-f]+)", symbol)):
        at = [int(made_up.group(1), 16)]
    if not at:
        return None
    offset = 0
    symtab = elf.get_section_by_name(".symtab")
    if symtab is not None:
        offset = next((s["st_value"] for s in symtab.iter_symbols() if s.name == symbol), 0)
    return at[0] - offset


def _code_units(root: Path, game_id: str) -> list[tuple[str | None, int, int, str]]:
    """(module or None for the program, start, end, section) of the code regions dtk split out automatically (not
    .init: hand-written start-up). A module's addresses are offsets in its section, as its splits.txt has them. dtk
    names a unit after its address (auto_05_80100000_text), or after its first symbol where it starts at one
    (auto_fn_8004AF50_text, auto_OSInit_text): a Wii game had 9,811 of those to 2,177 of the others, and they got
    no source file (most of its functions had nowhere to be written)."""
    from elftools.elf.elffile import ELFFile

    cfg = json.loads((root / "build" / game_id / "config.json").read_text(encoding="utf-8"))
    out = []
    addresses: dict[str | None, dict[str, list[tuple[str, int]]]] = {}
    for module, units in [(None, cfg.get("units") or []),
                          *[(m.get("name"), m.get("units") or []) for m in (cfg.get("modules") or [])]]:
        for unit in units:
            m = re.match(r"auto_(?:\d+_([0-9A-F]{8})|(.+))_(text\d*)$", unit.get("name", ""))
            if not m:
                continue
            sec_name = f".{m.group(3)}"
            with open(root / unit["object"], "rb") as f:
                elf = ELFFile(f)
                sec = elf.get_section_by_name(sec_name)
                size = sec["sh_size"] if sec is not None else 0
                if not size:
                    continue
                if m.group(1):
                    start_ = int(m.group(1), 16)
                else:
                    if module not in addresses:
                        addresses[module] = _symbol_addresses(root, game_id, module)
                    start_ = _unit_start(elf, m.group(2), sec_name, addresses[module])
                    if start_ is None:
                        continue
            out.append((module, start_, start_ + size, sec_name))
    return sorted(out, key=lambda u: (u[0] or "", u[1]))


# CodeWarrior's runtime puts three entries in the program's constructor and destructor tables (__init_cpp_exceptions.cpp
# and global_destructor_chain.c): nothing refers to them, so CodeWarrior's linker strips them from a link of the split
# objects unless it's told to keep them. The tables then come out short and every section after them moves: a Wii
# game's .ctors was 0x20 bytes short and its main.dol differed; another's 758 modules all differed, their references
# into the program off by the same 0x20.
RUNTIME_TABLE_ENTRIES = ("__init_cpp_exceptions_reference", "__fini_cpp_exceptions_reference",
                         "__destroy_global_chain_reference")


def _keep_runtime_entries(root: Path, game_id: str) -> list[str]:
    """Have the link keep the runtime's constructor and destructor table entries the program has (config.yml's
    force_active, which dtk writes into the linker script's FORCEACTIVE, as the community's decomps do). Returns the
    names added; [] when there's none to add."""
    config = root / "config" / game_id
    try:
        symbols = (config / "symbols.txt").read_text(encoding="utf-8")
        text = (config / "config.yml").read_text(encoding="utf-8")
    except OSError:
        return []
    found = [n for n in RUNTIME_TABLE_ENTRIES if re.search(rf"^{re.escape(n)} = \.[cd]tors:", symbols, re.M)]
    listed = re.search(r"^force_active:\n((?:- \S+\n?)*)", text, re.M)
    have = set(re.findall(r"^- (\S+)", listed.group(1), re.M)) if listed else set()
    added = [n for n in found if n not in have]
    if not added:
        return []
    lines = "".join(f"- {n}\n" for n in added)
    if listed:
        text = text[:listed.end(1)] + lines + text[listed.end(1):]
    else:
        text = text.rstrip("\n") + "\nforce_active:\n" + lines
    (config / "config.yml").write_text(text, encoding="utf-8")
    return added


def _drop_module(root: Path, game_id: str, log_tail: str) -> list[str] | None:
    """A REL module decomp-toolkit can't analyse is left out (its code isn't decompiled; the game keeps the original
    module): Mario Party 6's m433Dll refers to an address the program doesn't have ("Failed to locate DOL section"),
    and the community's MP6 decomp leaves it out the same way. When what it lacks is another module ("Failed to
    locate module 1": Sonic Adventure DX's event modules all need one the disc keeps compressed), every module that
    needs that one is left out at once, not one per analysis. Returns their names."""
    m = re.search(r"Failed: [^\n]*\bmodule (\w+)", log_tail)
    if not m:
        return None
    cfg = root / "config" / game_id / "config.yml"
    text = cfg.read_text(encoding="utf-8")
    blocks = {b.group(1): b for b in re.finditer(r"^- object: [^\n]*/(\w+)\.rel(?:\.lz:nlzss)?\n(?:  [^\n]*\n)*", text,
                                                 re.M | re.I)}  # (a compressed one too: disc_modules)
    if m.group(1) not in blocks:
        return None
    names = [m.group(1)]
    if (need := re.search(r"Failed to locate module (\d+)", log_tail)):
        ob = re.search(r"^object_base:\s*(\S+)", text, re.M)
        base = root / ob.group(1) if ob else root
        for name, block in blocks.items():
            obj = re.match(r"- object: (\S+)", block.group(0)).group(1)
            try:
                data = (base / obj).read_bytes() if ":" not in obj else b""
            except OSError:
                continue
            if name not in names and int(need.group(1)) in rel_imports(data):
                names.append(name)
    why = m.group(0)[8:].strip() + (f" ({need.group(0)})" if need and need.group(0) not in m.group(0) else "")
    for name in names:
        block = blocks[name]
        left_out = f"# left out: decomp-toolkit can't analyse it ({why})\n" \
            + "".join(f"# {ln}\n" for ln in block.group(0).splitlines())
        text = text.replace(block.group(0), left_out, 1)
    cfg.write_text(text, encoding="utf-8")
    sha = root / "config" / game_id / "build.sha1"
    if sha.exists():
        sha.write_text("".join(ln for ln in sha.read_text(encoding="utf-8").splitlines(keepends=True)
                               if not any(f"/{n}/{n}.rel" in ln for n in names)), encoding="utf-8")
    return names


def _named_pieces(root: Path, game_id: str, units: list[tuple[str | None, int, int, str]],
                  log) -> list[sourcenames.Piece]:
    """The program's code units cut so the game's own source files, from the file names its asserts print
    (sourcenames.py), are pieces of their own; [] when none are (a help: a program it can't read names none)."""
    try:
        prog = program.load(root, game_id)
        files = sourcenames.named_files(prog) if prog else []
    except (OSError, ValueError, struct.error) as e:
        log(f"the game's asserts couldn't be read, so its source files keep decomp-toolkit's names: {e}")
        return []
    cut = sourcenames.pieces(units, files, [addr for addr, _, _ in prog.functions]) if files else []
    named = sorted(name.rsplit("/", 1)[-1] for *_, name in cut if name)
    if not named:
        return []
    log(f"{len(named)} source files are named after the game's own, as its asserts print them "
        f"({', '.join(named[:5])}{', ...' if len(named) > 5 else ''})"
        + (f"; {len(files) - len(named)} more names it prints don't have code of their own" if len(files) > len(named) else ""))
    return cut


def _write_sources(root: Path, game_id: str, cut: list[sourcenames.Piece], splits: dict[str | None, str]) -> list[str]:
    """A source file for each piece of code (_named_pieces: a named file's, else a stand-in named by its start),
    written into the splits.txt texts `splits` start from (the analysis's own, before any source file). Returns the
    files."""
    config = root / "config" / game_id
    texts = dict(splits)
    sources = []
    for module, start, end, section, named in cut:
        name = named or _source_name(module, section, start)
        sources.append(name)
        texts[module] += f"\n{name}:\n\t{section:<11} start:0x{start:08X} end:0x{end:08X}\n"
        src = root / "src" / name
        src.parent.mkdir(parents=True, exist_ok=True)
        where = "" if module is None else f" of {module}"
        what = f"the game's {Path(name).stem} source file, named by the asserts in its code" if named else \
            "found by decomp-toolkit"
        src.write_text(f'/* Functions from 0x{start:08X} to 0x{end:08X}{where}, {what}. */\n'
                       f'#include "common.h"\n', encoding="utf-8")
    for module, text in texts.items():
        (config / "splits.txt" if module is None else config / "rels" / module / "splits.txt").write_text(text, encoding="utf-8")
    return sources


def create(root: Path, game: Path, *, compiler: str | None = None, log=print) -> dict:
    """Make the project in `root` (which must not exist yet) and build it once. Returns facts about the game."""
    info = game_info(game)
    gid, platform = info["id"], info["platform"]
    compiler = compiler or (WII_DEFAULT if platform == "wii" else GC_DEFAULT)
    template = toolchains.ensure("dtk-template", log=log)
    shutil.copytree(template, root, ignore=shutil.ignore_patterns(".decompnet-toolchain.json"))
    for placeholder in ("orig/GAMEID", "config/GAMEID"):
        shutil.rmtree(root / placeholder, ignore_errors=True)
    orig, config = root / "orig" / gid, root / "config" / gid
    (orig / "sys").mkdir(parents=True)
    config.mkdir(parents=True)
    if info["kind"] == "dol":
        (orig / "sys" / "main.dol").write_bytes(info["dol"])
    else:
        try:
            (orig / game.name).hardlink_to(game)
        except OSError:
            shutil.copyfile(game, orig / game.name)
    sha1 = hashlib.sha1(info["dol"]).hexdigest()
    packed: list[str] = []
    modules = disc_modules(game, packed) if info["kind"] == "disc" else []
    if modules:
        log(f"{len(modules)} REL modules on the disc: analysed with the program")
    if packed:
        log(f"{len(packed)} more modules are compressed (Sega's SaCompGC: {', '.join(Path(p).name for p in packed[:4])}"
            f"{', ...' if len(packed) > 4 else ''}): decompdecomp can't read those yet, so they and the modules that need "
            "them aren't decompiled")
    # Modules that are never loaded together may share an id (Mario Party's minigames all do): a reference to
    # "module 1" then can't be resolved, and each links against the program only, as the community's projects set it
    shared_ids = len({m[3] for m in modules}) < len(modules)
    (config / "config.yml").write_text(f"""# Made by decompdecomp. See config.example.yml for every option.
object_base: orig/{gid}
object: sys/main.dol
hash: {sha1}
symbols: config/{gid}/symbols.txt
splits: config/{gid}/splits.txt
mw_comment_version: {comment_version(compiler)}
detect_objects: true
detect_strings: true
write_asm: true
""" + ("modules:\n" + "".join(f"""- object: {path}
  hash: {rel_sha1}
  symbols: config/{gid}/rels/{name}/symbols.txt
  splits: config/{gid}/rels/{name}/splits.txt
""" + ("  links: []\n" if shared_ids else "") for name, path, rel_sha1, _ in modules) if modules else ""), encoding="utf-8")
    for name, *_ in modules:
        (config / "rels" / name).mkdir(parents=True, exist_ok=True)
    (config / "build.sha1").write_text(f"{sha1}  build/{gid}/main.dol\n" + "".join(
        f"{rel_sha1}  build/{gid}/{name}/{name}.rel\n" for name, _, rel_sha1, _ in modules), encoding="utf-8")
    (root / "include").mkdir(exist_ok=True)
    (root / "include" / "common.h").write_text(TYPES_H, encoding="utf-8")
    _write_configure(root, gid, compiler, [], rels=bool(modules))

    fp = ForkProject(root)
    log(f"analysing {info['title']} ({gid}) with decomp-toolkit")
    ok, tail = _build(fp, log)
    closest: tuple[int, str] | None = None  # (files that differ, linker): the linker that came closest
    for _ in range(REPAIRS_MAX):  # what a real game needs that dtk's defaults don't do: one repair at a time, then again
        if ok:
            break
        if _name_entry(root, gid, info["dol"]):
            log("the program's entry point is __start (CodeWarrior links from it)")
        elif (hint := _overlap_hint(root, gid, tail)):
            log(f"code at {hint} is hand-written, with branch targets of its own: analysing again")
        elif (named := _standard_module_sections(root, gid)):
            log(f"named module sections as CodeWarrior does ({', '.join(named[:4])}{', ...' if len(named) > 4 else ''}): "
                "analysing again")
        elif (renamed := _unique_sections(root, gid)):
            log(f"the program has sections of its own (named {', '.join(renamed)} here): analysing again")
        elif (blocked := _block_relocation(root, gid, info["dol"], tail)):
            log(f"decomp-toolkit took a word of the program's data at {blocked} for an address (it runs across a "
                "symbol's start): blocked, as the community's decomps do, analysing again")
        elif (declared := _declare_function(root, gid, info["dol"], tail)):
            log(f"the program's exception table has a function decomp-toolkit's analysis stopped short of (a zeroed "
                f"word inside its code): declared {declared[0]} ({declared[1]} bytes), analysing again")
        elif (dropped := _drop_module(root, gid, tail)):
            need = re.search(r"Failed to locate module (\d+)", tail)
            what = (f"the module {dropped[0]}" if len(dropped) == 1 else
                    f"{len(dropped)} modules ({', '.join(dropped[:4])}{', ...' if len(dropped) > 4 else ''})")
            log(f"left out {what}: decomp-toolkit can't analyse "
                + (f"them without module {need.group(1)}, which isn't among the modules decompdecomp could read"
                   + (" (the disc keeps some compressed)" if packed else "") if need else "it")
                + " (the community's decomps of games like this leave such modules out too); the game keeps your copy's")
        elif (kept := _keep_runtime_entries(root, gid)):
            log(f"the linker is told to keep the runtime's constructor and destructor table entries ({', '.join(kept)}): "
                "nothing refers to them, so it left them out and everything after the tables moved")
        elif (newer := _next_linker(compiler, tail)):
            if (diff := differing_files(root, gid, tail)) is not None and (closest is None or len(diff) < closest[0]):
                closest = (len(diff), compiler)
            log(f"CodeWarrior's {compiler} linker can't link this game into its bytes: trying {newer}")
            compiler = newer
            _use_linker(root, gid, compiler, [], bool(modules))
        else:
            break
        ok, tail = _build(fp, log)
    diff = None if ok else differing_files(root, gid, tail)
    if not ok and closest is not None and closest[1] != compiler and (diff is None or closest[0] <= len(diff)):  # the closest (earliest of equals)
        compiler = closest[1]
        _use_linker(root, gid, compiler, [], bool(modules))
        ok, tail = _build(fp, log)
        diff = None if ok else differing_files(root, gid, tail)
    if not ok and diff is None:
        raise ForkError(f"the first build failed:\n{tail[-1500:]}")
    if diff:  # decompiling works per function; the whole game doesn't rebuild into its bytes yet (link order...)
        log(f"note: {len(diff)} of the game's files don't rebuild byte for byte yet ({', '.join(diff[:5])}"
            f"{', ...' if len(diff) > 5 else ''}). Decompiling works anyway: every function is compared with your copy's.")

    # the SDK's library code is not the game's: set it aside before any C exists for it, so it can be named after the
    # library (an SDK that isn't set up, or a copy that doesn't match, leaves every function as the game's)
    try:
        said = sdklib.apply(root, gid, info["dol"], sdklib.sdk_libraries(), rename=True, log=log)
    except (OSError, ValueError) as e:  # the SDK is a help: its libraries never fail an import
        log(f"the SDK's libraries couldn't be matched, so its code stays the game's: {e}")
    else:
        if said:
            log(said)
    # the game's own linker map, where its disc ships one (or it sits beside the DOL): real names, before any C
    try:
        debuginfo.apply(root, gid, debuginfo.map_files(game), log=log)
    except (OSError, ValueError, ForkError) as e:  # a help: a map that can't be read never fails an import
        log(f"the game's linker map couldn't be read, so its names aren't used: {e}")

    units = _code_units(root, gid)
    splits = {module: (config / "splits.txt" if module is None else config / "rels" / module / "splits.txt")
              .read_text(encoding="utf-8").rstrip("\n") + "\n" for module in {u[0] for u in units}}
    plain = [(*u, None) for u in units]
    cut = _named_pieces(root, gid, units, log)
    sources = _write_sources(root, gid, cut or plain, splits)
    _write_configure(root, gid, compiler, sources, rels=bool(modules))
    log(f"{len(sources)} source files for agents to write into")
    ok, tail = _build(fp, log)
    if not ok and cut:  # one stand-in per stretch of code, as dtk found them, rebuilt the game before this
        log("the files named after the game's asserts didn't rebuild it byte for byte: their code keeps stand-ins")
        for name in set(sources):
            (root / "src" / name).unlink(missing_ok=True)
        sources = _write_sources(root, gid, plain, splits)
        _write_configure(root, gid, compiler, sources, rels=bool(modules))
        ok, tail = _build(fp, log)
    if not ok and (differing_files(root, gid, tail) is None or not diff):
        raise ForkError(f"the project didn't rebuild the game identically after adding source files:\n{tail[-1500:]}")
    rebuild = {"identical": True, "detail": "identical"} if ok else {
        "identical": False, "detail": f"{len(diff)} files differ: {', '.join(diff[:8])}{', ...' if len(diff) > 8 else ''}"}

    (root / ".decomp.wtf.json").write_text(json.dumps({
        "created": "from scratch", "platform": platform, "version": gid, "compiler": compiler,
        "game": {"what": "your copy of the game", "path": f"orig/{gid}/" + ("sys/main.dol" if info["kind"] == "dol" else game.name),
                 "sha1": hashlib.sha1((orig / "sys" / "main.dol").read_bytes()).hexdigest() if info["kind"] == "dol" else None},
        # a project that doesn't rebuild identically yet builds what decompiling needs (not its checksum step)
        "setup": [["python", "configure.py", *tool_args()], ["ninja"] if ok else ["ninja", "all_source", f"build/{gid}/report.json"]],
        "rebuild": rebuild,
    }, indent=2), encoding="utf-8")
    (root / "README.example.md").unlink(missing_ok=True)
    with open(root / ".gitignore", "a", encoding="utf-8") as f:
        f.write("\n# decompdecomp\n.decomp-wtf/\n")
    (root / "README.md").write_text(f"""# {info['title']} ({gid}) decompilation

Started from scratch with [decompdecomp](https://github.com/n-delic/decompdecomp) on [dtk-template](https://github.com/encounter/dtk-template),
the layout GameCube and Wii decomps use. Every build rebuilds `main.dol` and checks it against your copy, byte for byte.

1. Put your own copy of the game in `orig/{gid}/` (never commit it).
2. `python configure.py` (downloads the tools it needs), then `ninja`.
3. Decompiled code goes in `src/`; `objdiff` (objdiff.json) shows each function's progress.

Compiler: CodeWarrior {compiler} (change `config.linker_version` in configure.py if the game used another).
""", encoding="utf-8")
    if shutil.which("git"):
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", "-c", "user.name=decompdecomp", "-c", "user.email=noreply@decompdecomp.invalid", "commit", "-q", "-m",
                     f"Start the {gid} decompilation (decompdecomp, dtk-template)"]):
            subprocess.run(cmd, cwd=root, capture_output=True, creationflags=NO_WINDOW)
    return {"platform": platform, "id": gid, "title": info["title"], "compiler": compiler, "sources": len(sources),
            "rebuild": rebuild}
