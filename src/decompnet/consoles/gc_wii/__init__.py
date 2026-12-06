"""GameCube and Wii: two consoles on one processor (PowerPC, the Gekko and the Broadway) with one way of working:
a dtk-template project (decomp-toolkit splits the game) built with Metrowerks CodeWarrior, PROJECT mode.

- scratch.py: a dtk-template project for the user's game, from a disc image (ISO, GCM, RVZ, WIA, WBFS, CISO, GCZ)
  or a program (DOL): the game's id, its modules (RELs), the first build that must rebuild it byte for byte. It also
  reads and writes configure.py for each source file's own CodeWarrior version (issue #26) and flags
  (mwflags.py: the flags search_flags may set).
- sdklib.py: the SDK's library code in the game, found from the user's SDK or another decomp, set aside and named.
- recover.py: dtk's symbols.txt read and changed: function ends and joins agents agree on, the pieces dtk's analysis
  cut off joined back (on Check again, `ANALYSIS`), and a new analysis merged in (Reimport).
- program.py: the C++ classes and struct layouts of the game's main program (arch/ppc_fields.py).
- debuginfo.py: the game's own linker map, where its disc ships one: real names and each function's object file.
- sourcenames.py: the game's own source file names, from the file names its asserts print: the import names the
  program's source files after them.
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


def _remove_tree(path: Path) -> None:
    """A folder and what's in it, its git objects too (read-only on Windows, where rmtree stops at them)."""
    import os
    import shutil
    import stat

    def writable(func, p, _):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.exists():
        shutil.rmtree(path, onexc=writable)


def _version(fp) -> str | None:
    """The game version a project's config is for: its manifest's, or a public decomp's one config folder."""
    if version := (fp.manifest or {}).get("version"):
        return version
    found = sorted(p.parent.name for p in (fp.root / "config").glob("*/symbols.txt"))
    return found[0] if len(found) == 1 else None


def _reader(root: Path, version: str):
    """(module, address, size) -> the game's bytes there: the program's (a DOL), read once; a module's aren't read
    here yet (b""), so their pieces are left to agents' joins."""
    from . import scratch, sdklib

    dol = None

    def read(module: str, addr: int, size: int) -> bytes:
        nonlocal dol
        if module:
            return b""
        if dol is None:
            dol = scratch.game_dol(root, version) or b""
        return sdklib.dol_code(dol, addr, size)
    return read


def _symbols_of(net, slug: str, names: set[str]) -> set[str]:
    """The config's symbols of functions the app knows by `names` (a row's meta says its symbol where it differs)."""
    proj = net.project_row(slug)
    out = set(names)
    for row in net.store.all("SELECT name, meta FROM functions WHERE project_id=?", proj["id"]):
        if row["name"] in names:
            try:
                meta = json.loads(row["meta"]) if row["meta"] else {}
            except (TypeError, ValueError):
                meta = {}
            if isinstance(meta, dict) and meta.get("symbol"):
                out.add(meta["symbol"])
    return out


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


def same_game(version: str, other: Path) -> bool:
    """Whether another decomp is of the same game as `version` (a game ID: RO3EXJ), in any region or revision: one
    of its config/ folders is a game ID with the same title code (RO3 in RO3EXJ and RO3P01). Its built objects are
    then the whole game, not its libraries: a second import of a Wii game had 17,188 of the first's 18,229 functions
    set aside as "the SDK's library code"."""
    if len(version) != 6:
        return False
    try:
        ids = [d.name for d in (other / "config").iterdir() if d.is_dir()]
    except OSError:
        return False
    return any(len(i) == 6 and i.isalnum() and i[:3].upper() == version[:3].upper() for i in ids)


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
    game of its own to be read), with every root they are compiled against. Another decomp of the same game gives only
    its library sources (same_game). The functions `keep` (the project's C) keep their names. Returns what was done,
    as sentences."""
    from . import sdklib

    said = []
    sources = list(sdklib.source_files(root))
    roots = [root]
    for other in _other_gc_wii_roots(net, root):
        roots.append(other)
        try:
            objs = [] if same_game(version, other) else sdklib.target_objects(other)  # (its library sources still count)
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
        self._analyse(net, slug, log)

    # what a project made from scratch has had done to its config, in its manifest's "analysis": 1 the pieces of
    # functions dtk's analysis cut off joined to them (recover.merge_pieces), 2 the game's own linker map read, where
    # it ships one (debuginfo.py: real names, and each function's object file in its brief). A project with less gets
    # the rest when the app starts, or when it's checked again
    ANALYSIS = 2

    def _analyse(self, net, slug: str, log=print) -> None:
        from ...network import NetworkError
        from . import debuginfo, recover

        _, fp, cfg = net.forks.get(slug)
        manifest = fp.manifest or {}
        level = manifest.get("analysis", 0)
        if not _from_scratch(manifest) or level >= self.ANALYSIS:
            return
        version = manifest["version"]
        read = _reader(fp.root, version)
        joined: dict[str, list[str]] = {}

        def names(fp):  # (a project imported before decompdecomp read maps: the user's copy, where the manifest says)
            game = fp.root / ((fp.manifest or {}).get("game") or {}).get("path", "")
            if not game.is_file() or debuginfo.load(fp.root, version):
                return None
            try:
                return debuginfo.apply(fp.root, version, debuginfo.map_files(game), keep=_kept_symbols(net, slug),
                                       log=log)
            except (OSError, ValueError) as e:
                log(f"the game's linker map couldn't be read: {e}")
                return None

        def pieces(fp):  # not into or out of a matched function: its C would no longer be the whole function
            matched = {r["name"] for r in net.store.all("SELECT name FROM functions WHERE project_id=? AND "
                                                        "status='matched'", net.project_row(slug)["id"])}
            joined.update(recover.merge_pieces(fp.root, version, read, keep=_symbols_of(net, slug, matched), log=log))
            n = sum(len(v) for v in joined.values())
            return (f"{n} pieces of functions decomp-toolkit's analysis cut off are part of the function they belong "
                    "to again" if n else None)
        if level < 1:
            net.forks.reanalyse(slug, pieces, log=log)
        if level < 2:
            net.forks.reanalyse(slug, names, log=log)
        agent, _ = net.local_agent("decompdecomp")
        for name, took in joined.items():
            net.joined(name, slug)
            try:
                net.add_note(agent, slug, f"decompdecomp joined {', '.join(took)} to this function: it's the whole "
                                          "function now, not a fragment, whatever older notes say. Worth a try.", name)
            except NetworkError:  # gone meanwhile, or known by another name
                pass
        now = net.forks.get(slug)[1].manifest or {}  # with the rebuild reanalyse wrote
        (fp.root / ".decomp.wtf.json").write_text(json.dumps({**now, "analysis": self.ANALYSIS}, indent=2),
                                                 encoding="utf-8")

    reimports = True  # (a project made from scratch: reimport says so for the others)

    def reimport(self, net, slug: str, game: Path, log=print) -> str | None:
        """decomp-toolkit's analysis again with this decompdecomp's import (its repairs, its pinned dtk), merged into
        the project (recover.merge_analysis: matched functions keep their extents, every name stays at its address,
        source files keep their ranges), through forkengine.reanalyse: kept only when the game still rebuilds as it
        did."""
        from ...forks.project import ForkError
        from ...network import NetworkError
        from . import recover, scratch

        fp = net.forks.get(slug)[1]
        manifest = fp.manifest or {}
        if not _from_scratch(manifest):
            raise NetworkError("this project's own build sets its functions: it can't be reimported")
        version = manifest["version"]
        try:
            info = scratch.game_info(game)
            config = (fp.root / "config" / version / "config.yml").read_text(encoding="utf-8")
        except (ForkError, OSError) as e:
            raise NetworkError(f"that file can't be read as this project's game: {e}") from None
        want = next((ln.split(":", 1)[1].strip() for ln in config.splitlines() if ln.startswith("hash:")), "")
        if hashlib.sha1(info["dol"]).hexdigest() != want:
            raise NetworkError("that isn't this project's game (its program's SHA-1 differs): choose the same disc or "
                               "DOL, or start a new project for another one")
        fresh = fp.root / ".decomp-wtf" / "reimport"
        _remove_tree(fresh)
        log("analysing the game with decomp-toolkit again (a big game takes several minutes)")
        try:
            made = scratch.create(fresh, game, compiler=scratch.configured_compiler(fp.root) or manifest.get("compiler"),
                                  log=log)
            keep = _symbols_of(net, slug, {r["name"] for r in net.store.all(
                "SELECT name FROM functions WHERE project_id=? AND status='matched'", net.project_row(slug)["id"])})
            return net.forks.reanalyse(slug, lambda fp: recover.merge_analysis(fp.root, version, fresh, made["id"],
                                                                               keep=keep), log=log)
        except ForkError as e:
            raise NetworkError(f"the new analysis failed: {e}") from None
        finally:
            _remove_tree(fresh)

    def debug_of(self, fp, version: str, symbol: str) -> dict | None:
        """What the game's own linker map says about a function (debuginfo.py), where its disc shipped one."""
        from . import debuginfo

        return debuginfo.debug_of(fp.root, version, symbol)

    def debug_brief(self, known: dict) -> list[str]:
        from . import debuginfo

        return debuginfo.brief(known)

    def function_extent(self, fp, symbol: str) -> tuple[int, int] | None:
        """(address, size) from dtk's symbols.txt (a module's: the offset in its section), in a project made from
        scratch, whose rebuild check stands behind a cut; None in a public decomp's, whose functions are its own."""
        from . import recover

        manifest = fp.manifest or {}
        return recover.function_extent(fp.root, manifest["version"], symbol) if _from_scratch(manifest) else None

    def cut_function(self, fp, symbol: str, at: int, keep: set[str], why: str = "") -> str:
        from . import recover

        version = (fp.manifest or {})["version"]
        f = recover.find(fp.root, version, symbol)
        code = _reader(fp.root, version)(f.module, at, f.addr + f.size - at) if f else b""
        return recover.cut_function(fp.root, version, symbol, at, keep=keep, why=why, code=code or None)

    def join_functions(self, fp, first: str, last: str, keep: set[str], log=print) -> str:
        from ...forks.project import ForkError
        from . import recover

        manifest = fp.manifest or {}
        if not _from_scratch(manifest):
            raise ForkError("this project's own config says its functions: join them there")
        return recover.join_functions(fp.root, manifest["version"], first, last, keep=keep)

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

    def classes(self, fp):
        """The classes of the game's main program (program.py: the vtables its constructors store, named by
        CodeWarrior's run-time type information or the vtable's symbol); None without the program or its symbols."""
        from . import program

        version = _version(fp)
        return program.classes_for(fp.root, version) if version else None

    def structs(self, fp):
        from . import program

        version = _version(fp)
        return program.structs_for(fp.root, version) if version else None

    own_tools = frozenset({"redraft", "search_flags"})  # (drafts follow the headers: forkengine's m2c drafts)

    def file_flags(self, fp, source: str) -> list[str] | None:
        """A source file's own CodeWarrior flags, its Object(...)'s extra_cflags in configure.py, in a project made
        from scratch (a public decomp's build decides alone)."""
        from . import scratch

        if not _from_scratch(fp.manifest or {}):
            return None
        return scratch.object_flags(fp.root, fp.src_dir(), source)

    def set_file_flags(self, fp, source: str, flags: list[str]) -> str:
        from ...forks.project import ForkError
        from . import scratch

        if not _from_scratch(fp.manifest or {}):
            raise ForkError("this project's own build sets its flags")
        scratch.set_file_flags(fp.root, fp.src_dir(), source, flags)
        return "configure.py"

    def flag_variants(self, flags: list[str], fp=None, source: str = "", named: str = "") -> list[list[str]]:
        """Every CodeWarrior flag that changes code (mwflags.py), for the file's compiler: the agent's `named` ones
        (checked against that list), else one choice changed at a time, but what the project's cflags give already."""
        from . import mwflags, scratch

        compiler = (self.file_compiler(fp, source) if fp is not None else None) or self.usual
        try:
            base = mwflags.base_flags(scratch._read(fp.root / "configure.py")) if fp is not None else []
        except OSError:
            base = []
        return mwflags.variants(flags, base, compiler, mwflags.parse(named, compiler) if named.strip() else [])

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
