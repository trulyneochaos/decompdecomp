"""GameCube and Wii: two consoles on one processor (PowerPC, the Gekko and the Broadway) with one way of working:
a dtk-template project (decomp-toolkit splits the game) built with Metrowerks CodeWarrior, PROJECT mode.

- scratch.py: a dtk-template project for the user's game, from a disc image (ISO, GCM, RVZ, WIA, WBFS, CISO, GCZ)
  or a program (DOL): the game's id, its modules (RELs), the first build that must rebuild it byte for byte. It also
  reads and writes configure.py for each source file's own CodeWarrior version (issue #26).
- guides/mwcc.md: what agents read about matching CodeWarrior's code.

dtk projects someone published are forked like any public decomp: forks/ reads their layout (forks/dtksplits.py).
Its demo game is projects/demo-gc (the Demo Quest game built with CodeWarrior GC 1.3.2).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import BETA, PROJECT, REBUILD_CHECK, Compiler, Console

GC_VERSIONS = ["GC/1.0", "GC/1.1", "GC/1.1p1", "GC/1.2.5", "GC/1.2.5n", "GC/1.3", "GC/1.3.2", "GC/1.3.2r", "GC/2.0",
               "GC/2.0p1", "GC/2.5", "GC/2.6", "GC/2.7", "GC/3.0a3", "GC/3.0a3.2", "GC/3.0a3.3", "GC/3.0a3.4",
               "GC/3.0a5", "GC/3.0a5.2"]
WII_VERSIONS = ["Wii/0x4201_127", "Wii/1.0RC1", "Wii/1.0a", "Wii/1.0", "Wii/1.1", "Wii/1.3", "Wii/1.5", "Wii/1.6",
                "Wii/1.7"]
DETAIL_BYTES = 300  # of a failed rebuild's last line, shown on the project
SMALL = 64 << 20  # a program (DOL) is smaller than this; a disc image is read in place


def _from_scratch(manifest: dict) -> bool:
    """Whether decompdecomp made the project from the user's own game (a public dtk decomp's cloned here has no
    manifest, and a console that can't tell lets the project's build decide its compilers)."""
    return manifest.get("created") == "from scratch" and bool(manifest.get("version"))


def _kept_symbols(net, slug: str) -> set[str]:
    """The project's symbols whose name must be kept when SDK library code is named: a rename would orphan the C or
    the work in the tree. That is a matched function, one with a best source, or one with an attempt, a note or a
    claim (the rows' meta says the symbol; a row without one is its name)."""
    proj = net.project_row(slug)
    keep = set()
    rows = net.store.all(
        "SELECT f.name, f.meta FROM functions f WHERE f.project_id=? AND (f.status='matched' "
        "OR (f.status='open' AND f.best_source IS NOT NULL AND f.best_source<>'') "
        "OR EXISTS (SELECT 1 FROM attempts a WHERE a.function_id=f.id) "
        "OR EXISTS (SELECT 1 FROM notes n WHERE n.function_id=f.id AND n.project_id=f.project_id) "
        "OR EXISTS (SELECT 1 FROM claims c WHERE c.function_id=f.id))", proj["id"])
    for row in rows:
        try:
            meta = json.loads(row["meta"]) if row["meta"] else {}
        except (TypeError, ValueError):
            meta = {}
        keep.add((meta.get("symbol") if isinstance(meta, dict) else None) or row["name"])
    return keep


def _other_gc_wii_roots(net, own: Path) -> list[Path]:
    """The other GameCube and Wii decomps on this computer: their roots, from the projects decompdecomp knows (the
    console its config names, or for a clone whose config hasn't been read yet the console its own layout says). A
    project that can't be read is left out: a broken project must never fail the one being analysed."""
    from ...forks.project import ForkProject

    roots = []
    for row in net.store.all("SELECT root, config FROM projects"):
        try:
            root = Path(row["root"])
            if root.resolve() == own.resolve():
                continue
            cfg = json.loads(row["config"])
            platform = cfg.get("platform") if isinstance(cfg, dict) else None
            if platform not in ("gc", "wii"):
                if platform:
                    continue
                platform = ForkProject(root).detect_platform()
        except (OSError, TypeError, ValueError):
            continue
        if platform in ("gc", "wii"):
            roots.append(root)
    return roots


_COMPILER_TABLES: dict[str, tuple[tuple, tuple | None]] = {}  # a project's root -> (its files' stamps, the table)


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _compiler_table(fp, usual: str) -> tuple[str, dict[str, str], str] | None:
    """(the project's CodeWarrior version, {configure.py's Object path: the version it names, "" for none}, where its
    paths start), read once for each version of configure.py and the manifest; None for a project decompdecomp didn't
    make. file_compiler is asked for each source file in turn: it read configure.py three times a file, and a Wii game
    with 11,240 source files has a 2 MB configure.py, so its project page took minutes to answer and the app looked
    frozen."""
    from . import scratch

    stamp = (_stamp(fp.root / ".decomp.wtf.json"), _stamp(fp.root / "configure.py"))
    known = _COMPILER_TABLES.get(str(fp.root))
    if known is not None and known[0] == stamp:
        return known[1]
    manifest = fp.manifest or {}
    table = None
    if _from_scratch(manifest):
        try:
            text = scratch._read(fp.root / "configure.py")
        except OSError:
            text = ""
        found = scratch._LINKER_VERSION.search(text)
        own = (found.group(1) if found else None) or manifest.get("compiler") or usual
        table = (own, scratch._versions(text) if text else {}, fp.src_dir())
    _COMPILER_TABLES[str(fp.root)] = (stamp, table)
    return table


def _set_aside_library_code(net, root: Path, version: str, dol: bytes | None, keep: set[str],
                            log=print) -> list[str]:
    """Set aside the library code of the other GameCube and Wii decomps on this computer: their built target objects
    where they have them (the exact SDK code, with their symbols.txt names), and their library sources compiled with
    this project's compilers where they don't (a public checkout's libs/ holds RVL_SDK, MSL and nw4r, and needs no
    game of its own to be read), with every root they are compiled against. The functions `keep` (the project's C)
    keep their names. Returns what was done, as sentences."""
    from . import sdklib

    said = []
    sources = list(sdklib.source_files(root))
    roots = [root]
    for other in _other_gc_wii_roots(net, root):
        roots.append(other)
        try:
            objs = sdklib.target_objects(other)
            if objs:
                said.append(sdklib.set_aside_objects(root, version, dol, objs, owner=other.name, rename=True,
                                                     keep=keep, log=log))
            else:
                sources.extend(sdklib.source_files(other))
        except (OSError, ValueError) as e:
            log(f"the library code of {other.name} couldn't be read: {e}")
    if sources:
        said.append(sdklib.set_aside_sources(root, version, dol, list(dict.fromkeys(sources)), tuple(roots),
                                             rename=True, keep=keep, log=log))
    return [s for s in said if s]


class GameCube(Console):
    id = "gc"
    name = "GameCube"
    short = "GameCube"
    status = BETA  # BETA until its conformance test passes and one real game rebuilt byte for byte (CodeWarrior and dtk
    # can't run in public CI, and nothing has been tested end to end yet)
    arch = "ppc"
    big_endian = True
    mode = PROJECT
    layout = "dtk-template"
    compilers = tuple(Compiler(v, f"CodeWarrior {v}") for v in GC_VERSIONS)
    packs = (("mwcc", "CodeWarrior, the compilers of GameCube and Wii games (proprietary)"),)
    kits = ("gcsdk",)  # the user's own Nintendo SDK: its libraries find the SDK's code in a game (sdklib.py)
    # the SDK and CodeWarrior's runtime code a game links is not the game's own: an import asks what the project
    # covers, and the functions sdklib.py finds are set aside (progress leaves them out, agents aren't given them)
    sets_aside = True
    guides = ("ppc", "mwcc", "cpp")
    compiler_guide = "mwcc"  # CodeWarrior's register and stack rules decide most of what's left
    compiler_family = "mwcc"
    thunk_names = True  # MWCC names a class's this-adjust thunks @N@<mangled override> (#300); Wii inherits it
    m2c = "ppc-mwcc"
    ram = (0x80000000, 0x81800000)
    demo = "demo-gc"
    demo_tools = ("mwcc", "dtk", "gc-wii-binutils", "objdiff-cli", "sjiswrap", "dtk-template", "wibo")
    own_features = frozenset({REBUILD_CHECK})
    usual = "GC/1.3.2"  # what most of its games were built with: the default until the game says otherwise
    compiler_config = (".decomp.wtf.json", "configure.py", "config/**/*")  # Object(...) versions, splits.txt
    disc_kinds = ("gc", "packed")  # what scratch.disc_kind says its discs are (a compressed one can be either's)

    def sniff(self, head: bytes, file) -> bool:
        from . import scratch

        if scratch.disc_kind(head) in self.disc_kinds:
            return True
        if not isinstance(file, Path):
            return scratch.is_dol(bytes(file))
        return file.stat().st_size < SMALL and scratch.is_dol(file.read_bytes())

    def upload_name(self, data: bytes) -> str:
        from . import scratch

        return "main.dol" if scratch.is_dol(data) else "game.iso"

    def default_compiler(self, info: dict, splat_guess: str) -> str:
        return self.usual

    def create_project(self, root: Path, game: Path, *, compiler: str | None = None, log=print,
                       scope: str | None = None) -> dict:
        """`scope`: what the project covers (SCOPES), which create_scratch keeps in its manifest; the import
        analyses the same code whatever it is, so the project is made the same way."""
        from . import scratch

        return scratch.create(root, game, compiler=compiler, log=log)

    def game_info(self, game: Path) -> dict:
        from . import scratch

        info = scratch.game_info(game)
        return info | {"sha1": hashlib.sha1(info["dol"]).hexdigest()}  # the main program decides which game it is

    def tool_args(self) -> list[str]:
        from . import scratch

        return scratch.tool_args()

    def on_start(self, net, slug: str, log=print) -> None:
        """Set aside the SDK library code a project has: what its own configure.py marks as SDK (`progress_category:
        "sdk"`), the functions of the user's SDK libraries that are in the game (sdklib.py), and the ones of the
        library code the other GameCube and Wii decomps on this computer have — their built target objects where they
        have them (the exact SDK code, with their symbols.txt names), their library sources compiled with this
        project's compilers where they don't (a public checkout's libs/ needs no game of its own) — named after it
        where the project has no work in the tree. Through forkengine.reanalyse: one commit and one line in the
        project's feed, and where the project checks its rebuild, kept only if that still holds. Nothing when nothing
        says there is any."""
        from . import scratch, sdklib

        if not net.fork_slug(slug):
            return
        _, fp, cfg = net.forks.get(slug)
        version = (fp.manifest or {}).get("version") or cfg.get("version")
        if not version or not (fp.root / "config" / version / "symbols.txt").is_file():
            return
        dol = scratch.game_dol(fp.root, version)
        libs = sdklib.sdk_libraries()
        keep = _kept_symbols(net, slug)

        def step(fp):
            said = []
            try:
                said.append(sdklib.apply(fp.root, version, dol, libs, rename=True, keep=keep, log=log))
                said.extend(_set_aside_library_code(net, fp.root, version, dol, keep, log))
            except (OSError, ValueError) as e:  # a broken project never fails this one
                log(f"the SDK's library code couldn't be read: {e}")
            return "; ".join(s for s in said if s) or None

        net.forks.reanalyse(slug, step, log=log)

    def identity(self, path: Path) -> str | None:
        """The disc's main program (any disc format; a DOL on its own too): the same game in another disc format is
        the same game."""
        from ...forks.project import ForkError
        from . import scratch

        with open(path, "rb") as f:
            head = f.read(0x440)
        try:
            if scratch.is_dol(head if path.stat().st_size >= SMALL else path.read_bytes()) or \
                    scratch.disc_kind(head) is not None:
                return hashlib.sha1(scratch.game_info(path)["dol"]).hexdigest()
        except ForkError:
            pass
        return None

    def rename_symbol(self, fp, version: str, old: str, new: str) -> dict:
        """dtk's symbols.txt (the game's, and each module's): `old = .section:0x...` becomes `new = ...`."""
        import re

        from ...forks.project import ForkError

        saved = {}
        for path in sorted((fp.root / "config" / version).rglob("symbols.txt")):
            text = path.read_text(encoding="utf-8")
            if re.search(rf"^{re.escape(new)}\s*=", text, re.M):
                raise ForkError(f"{new} is a symbol of the game already")
            changed = re.sub(rf"^{re.escape(old)}(?=\s*=)", new, text, flags=re.M)
            if changed != text:
                saved[path] = text
                path.write_text(changed, encoding="utf-8")
        if not saved:
            raise ForkError(f"{old} isn't one of the game's symbols")
        return saved

    def check_rebuild(self, fp, version: str, log=print) -> dict:
        from . import scratch

        ok, tail = fp.verify(log=log)
        diff = scratch.differing_files(fp.root, version, tail) or []
        return {"identical": ok, "detail": "identical" if ok else f"{len(diff)} files differ: {', '.join(diff[:8])}"
                if diff else (tail.strip().splitlines() or ["the build failed"])[-1][-DETAIL_BYTES:]}

    def file_compiler(self, fp, source: str) -> str | None:
        """Each source file's own CodeWarrior version: its Object(...) in configure.py names one when it needs another
        than the project's (issue #26: a GameCube game whose code matched with GC/1.2.5 and GC/1.1 where the project
        built everything with GC/1.3.2). `source` "": the project's own, for the engine's "does it have per-file
        compilers" question. None: not a project decompdecomp made from scratch, whose build decides alone."""
        from . import scratch

        table = _compiler_table(fp, self.usual)
        if table is None:
            return None
        own, versions, source_dir = table
        return own if not source else versions.get(scratch.object_name(source_dir, source)) or own

    def set_file_compiler(self, fp, source: str, compiler: str) -> str:
        """Write a source file's CodeWarrior version into configure.py's Object(...) for it: try_compiler switches the
        file with it, and keeps the switch only when its functions match."""
        from ...forks.project import ForkError
        from . import scratch

        manifest = fp.manifest or {}
        if not _from_scratch(manifest):
            raise ForkError("this project's own build sets its compilers")
        own = scratch.configured_compiler(fp.root) or manifest.get("compiler") or self.usual
        scratch.set_file_compiler(fp.root, fp.src_dir(), source, compiler, own)
        _COMPILER_TABLES.pop(str(fp.root), None)  # (a version of the same length can keep the file's size)
        return "configure.py"

    def file_ranges(self, fp) -> dict[str, list[tuple[int, int]]]:
        """Where each source file's code is, from the program's and its modules' splits.txt (Settings switches the
        files whose code is in an address range)."""
        from . import scratch

        manifest = fp.manifest or {}
        return scratch.file_ranges(fp.root, manifest["version"], fp.src_dir()) if _from_scratch(manifest) else {}

    def set_own_compiler(self, fp, compiler: str, sources: list[str]) -> list[str]:
        """Make `compiler` the project's own (configure.py's config.linker_version and the manifest) with each of
        `sources` keeping the version it had: an Object naming its own only where that differs, as Settings' "for the
        whole game" leaves the files that still match with theirs."""
        from ...forks.project import ForkError
        from . import scratch

        manifest = fp.manifest or {}
        if not _from_scratch(manifest):
            raise ForkError("this project's own build sets its compilers")
        own = scratch.configured_compiler(fp.root) or manifest.get("compiler") or self.usual
        scratch.set_own_compiler(fp.root, fp.src_dir(), compiler, own, sources)
        fp.update_manifest(compiler=compiler)
        _COMPILER_TABLES.pop(str(fp.root), None)
        return ["configure.py", ".decomp.wtf.json"]


class Wii(GameCube):
    id = "wii"
    name = "Wii"
    short = "Wii"
    compilers = tuple(Compiler(v, f"CodeWarrior {v}") for v in WII_VERSIONS)
    ram = (0x80000000, 0x94000000)  # MEM1, then MEM2
    demo = ""  # none yet: the GameCube demo's tests cover the same code
    usual = "Wii/1.0"
    disc_kinds = ("wii",)  # its programs (DOLs) and compressed discs are taken for a GameCube's, and told apart later

    def sniff(self, head: bytes, file) -> bool:
        from . import scratch

        return scratch.disc_kind(head) in self.disc_kinds


GAMECUBE = GameCube()
WII = Wii()
