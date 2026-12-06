"""GameCube and Wii SDK library code: a project's own configure.py can say which of its libraries are SDK code, and
the user's SDK libraries, another decomp's built objects and its library sources find the rest in the game. What's
found is set aside (out of progress and out of agents' way) and, before the project has C of its own for it, named
after the library. The demo's zlib objects stand in for an SDK archive where CodeWarrior is installed."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from elftools.elf.elffile import ELFFile

from decompnet import kits, toolchains
from decompnet.app.forkengine import _set_aside
from decompnet.consoles.gc_wii import scratch, sdklib
from decompnet.forks.project import ForkProject

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "projects" / "demo-gc"
BUILD, DOL, ELF = DEMO / "build", DEMO / "build" / "main.dol", DEMO / "build" / "demoq_gc.elf"
ZLIB_UNITS = ["adler32", "compress", "crc32", "deflate", "inflate", "infblock", "infcodes", "inffast", "inftrees",
              "infutil", "trees", "uncompr", "zutil"]
DEMO_SKIP = (toolchains.installed("mwcc") is None
             or (sys.platform != "win32" and toolchains.get("wibo").supported and toolchains.installed("wibo") is None))


def _archive(path: Path, members: list[tuple[str, bytes]]) -> Path:
    """A Unix ar archive (what CodeWarrior's libraries are) with these members."""
    data = bytearray(b"!<arch>\n")
    for name, body in members:
        data += f"{name:<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(body):<10}`\n".encode()
        data += body
        if len(body) % 2:
            data += b"\n"
    path.write_bytes(bytes(data))
    return path


def _demo() -> tuple[bytes, dict[str, tuple[int, int]]]:
    """The demo program and its functions' (address, size), built once."""
    if not DOL.exists():
        subprocess.run([sys.executable, str(DEMO / "build.py")], check=True)
    functions = {}
    with open(ELF, "rb") as f:
        for sym in ELFFile(f).get_section_by_name(".symtab").iter_symbols():
            if sym["st_info"]["type"] == "STT_FUNC" and sym.name and sym["st_shndx"] not in ("SHN_UNDEF",) and \
                    sym["st_size"]:
                functions.setdefault(sym.name, (sym["st_value"], sym["st_size"]))
    return DOL.read_bytes(), functions


# ------------------------------------------------------------------ a dtk project's console

def test_a_dtk_projects_console_comes_from_its_game_id_or_linker(tmp_path):
    (tmp_path / "config" / "RZDE01").mkdir(parents=True)
    (tmp_path / "config" / "RZDE01" / "config.yml").write_text("splits: config/RZDE01/splits.txt\n")
    # Twilight Princess's Wii builds link with a GameCube linker: the game's ID is what says which console it is
    (tmp_path / "configure.py").write_text('VERSIONS = ["RZDE01"]\nconfig.linker_version = "GC/3.0a5"\n')
    assert scratch.project_platform(tmp_path) == "wii"
    assert ForkProject(tmp_path).detect_platform() == "wii"
    (tmp_path / "configure.py").write_text('VERSIONS = ["GZ2E01"]\nconfig.linker_version = "GC/1.3.2"\n')
    assert scratch.project_platform(tmp_path) == "gc"
    assert ForkProject(tmp_path).detect_platform() == "gc"
    # an ID that says nothing: the compiler does
    (tmp_path / "configure.py").write_text('VERSIONS = ["D43E01"]\nconfig.linker_version = "Wii/1.0"\n')
    assert scratch.project_platform(tmp_path) == "wii"
    (tmp_path / "configure.py").write_text('VERSIONS = ["D43E01"]\nconfig.linker_version = "GC/1.3.2"\n')
    assert scratch.project_platform(tmp_path) == "gc"
    # dtk-template's placeholder is no ID at all: a Wii linker still says Wii
    (tmp_path / "configure.py").write_text('VERSIONS = ["GAMEID"]\nconfig.linker_version = "Wii/1.5"\n')
    assert scratch.project_platform(tmp_path) == "wii"


def test_a_project_with_no_dtk_says_nothing(tmp_path):
    assert scratch.project_platform(tmp_path) == ""
    assert ForkProject(tmp_path).detect_platform() == ""


# ------------------------------------------------------------------ the user's SDK

def test_the_sdk_kit_finds_a_copy_and_its_libraries(tmp_path):
    (tmp_path / "Wii" / "include").mkdir(parents=True)
    (tmp_path / "Wii" / "libs").mkdir()
    lib = tmp_path / "Wii" / "libs" / "libOS.a"
    lib.write_bytes(b"!<arch>\n")
    kit = kits.get("gcsdk")
    assert kit.locate(tmp_path) == (tmp_path / "Wii").resolve()
    assert kit.libraries(tmp_path / "Wii") == [lib]
    assert kit.locate(tmp_path / "Wii" / "include") is None  # no libraries there


def test_a_library_function_is_matched_by_its_code_and_relocations():
    body = b"\x94\x21\xff\xe0" + b"\x7c\x08\x02\xa6" + b"\x4e\x80\x00\x20"
    fn = sdklib.LibraryFunction("OSInit", "libOS.a", "OS.o", len(body), body, bytes(len(body)))
    assert sdklib.match({0x80001000: body}, [fn]) == {0x80001000: fn}
    # the bytes a relocation fills in may differ (the call's address, the global's)
    mask = bytearray(len(body))
    mask[4:8] = b"\1\1\1\1"
    relocated = sdklib.LibraryFunction("OSInit", "libOS.a", "OS.o", len(body), body, bytes(mask))
    assert sdklib.match({0x80001000: body[:4] + b"\x80\x00\x12\x34" + body[8:]}, [relocated]) == {0x80001000: relocated}
    assert sdklib.match({0x80001000: body[:8] + b"\x4e\x80\x00\x21"}, [relocated]) == {}
    # the game's function may carry the nop alignment after the library's code
    padded = body + b"\x60\x00\x00\x00"
    assert sdklib.match({0x80001000: padded}, [fn]) == {0x80001000: fn}
    # a function too short to say anything on its own stays the game's
    short = b"\x4e\x80\x00\x20"
    tiny = sdklib.LibraryFunction("f", "libOS.a", "OS.o", 4, short, b"\0\0\0\0")
    assert sdklib.match({0x80001000: short}, [tiny]) == {}


def test_a_projects_own_sdk_libraries_are_set_aside(tmp_path):
    config = tmp_path / "config" / "GAMEID"
    config.mkdir(parents=True)
    (config / "config.yml").write_text("symbols: config/GAMEID/symbols.txt\nsplits: config/GAMEID/splits.txt\n")
    (config / "splits.txt").write_text(
        "Sections:\n\t.text       type:code align:4\n\n"
        "Runtime.PPCEABI.H/foo.c:\n\t.text       start:0x80004000 end:0x80004020\n\n"
        "game/bar.c:\n\t.text       start:0x80004020 end:0x80004040\n", encoding="utf-8")
    (config / "symbols.txt").write_text(
        "foo = .text:0x80004000; // type:function size:0x20\n"
        "bar = .text:0x80004020; // type:function size:0x20\n", encoding="utf-8")
    (tmp_path / "configure.py").write_text('''\
config.libs = [
    {"lib": "Runtime.PPCEABI.H", "progress_category": "sdk",
     "objects": [Object(NonMatching, "Runtime.PPCEABI.H/foo.c")]},
    {"lib": "main", "progress_category": "game",
     "objects": [Object(NonMatching, "game/bar.c")]},
]
''', encoding="utf-8")
    assert sdklib.set_aside_configured(tmp_path, "GAMEID") is not None
    aside = json.loads((config / "set_aside.json").read_text(encoding="utf-8"))
    assert aside == {"foo": "SDK library code: Runtime.PPCEABI.H (Runtime.PPCEABI.H/foo.c)"}
    assert sdklib.set_aside_configured(tmp_path, "GAMEID") is None  # nothing new


def test_a_forks_set_aside_list_is_read_without_a_manifest(tmp_path):
    config = tmp_path / "config" / "GAMEID"
    config.mkdir(parents=True)
    (config / "config.yml").write_text("splits: config/GAMEID/splits.txt\n")
    (config / "set_aside.json").write_text(json.dumps({"foo": "SDK library code"}), encoding="utf-8")
    assert _set_aside(ForkProject(tmp_path)) == {"foo": "SDK library code"}


# ------------------------------------------------------------------ the demo's code as an SDK's libraries

@pytest.mark.skipif(DEMO_SKIP, reason="needs CodeWarrior (mwcc, proprietary)")
def test_the_users_sdk_functions_are_named_and_set_aside(tmp_path):
    dol, functions = _demo()
    config = tmp_path / "config" / "DEMO"
    config.mkdir(parents=True)
    lines = [f"fn_{addr:08X} = .text:0x{addr:08X}; // type:function size:0x{size:X}"
             for addr, size in sorted(set(functions.values()))]
    (config / "symbols.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    objects = [BUILD / f"{unit}.o" for unit in ZLIB_UNITS]
    assert all(p.is_file() for p in objects)
    lib = _archive(tmp_path / "libzlib.a", [(p.name, p.read_bytes()) for p in objects])
    said = sdklib.set_aside_libraries(tmp_path, "DEMO", dol, [lib], rename=True)
    assert said and "SDK's library code" in said
    aside = json.loads((config / "set_aside.json").read_text(encoding="utf-8"))
    assert "adler32" in aside and "crc32" in aside and "deflate" in aside
    assert all("Nintendo SDK library code" in why for why in aside.values())
    text = (config / "symbols.txt").read_text(encoding="utf-8")
    assert "adler32 = .text:" in text and "crc32 = .text:" in text
    # a game function of the demo isn't the SDK's, and keeps the name the import gave it
    for name in ("clamp_s32", "abs_s32", "lerp", "player_take_damage"):
        addr, _ = functions[name]
        assert f"fn_{addr:08X} = .text:" in text and f"fn_{addr:08X}" not in aside
    assert sdklib.set_aside_libraries(tmp_path, "DEMO", dol, [lib], rename=True) is None  # the same SDK and game


# ------------------------------------------------------------------ a project's own library sources

def test_a_projects_library_sources_are_found(tmp_path):
    (tmp_path / "lib" / "MSL" / "src").mkdir(parents=True)
    (tmp_path / "lib" / "MSL" / "src" / "mem.c").write_text("")
    (tmp_path / "lib" / "MSL" / "include").mkdir()
    (tmp_path / "lib" / "MSL" / "include" / "string.h").write_text("")
    (tmp_path / "libs" / "RVL_SDK" / "src").mkdir(parents=True)
    (tmp_path / "libs" / "RVL_SDK" / "src" / "OS.c").write_text("")
    (tmp_path / "src" / "lib").mkdir(parents=True)
    (tmp_path / "src" / "lib" / "util.cc").write_text("")
    (tmp_path / "src" / "lib" / "util.cxx").write_text("")
    (tmp_path / "src" / "lib" / "util.hpp").write_text("")
    (tmp_path / "src" / "MSL_C").mkdir(parents=True)
    (tmp_path / "src" / "MSL_C" / "ansi_files.c").write_text("")
    (tmp_path / "src" / "game").mkdir()
    (tmp_path / "src" / "game" / "main.c").write_text("")
    (tmp_path / "configure.py").write_text('''\
config.libs = [
    {"lib": "MSL_C", "progress_category": "sdk",
     "objects": [Object(NonMatching, "MSL_C/ansi_files.c"), Object(NonMatching, "lib/MSL/src/mem.c")]},
    {"lib": "main", "progress_category": "game",
     "objects": [Object(NonMatching, "game/main.c")]},
]
''', encoding="utf-8")
    found = sdklib.source_files(tmp_path)
    names = [p.relative_to(tmp_path).as_posix() for p in found]
    assert names == sorted(names)  # the same order every run
    assert len(names) == len(set(names))  # lib/ and configure.py's path for it are one source
    assert {"lib/MSL/src/mem.c", "libs/RVL_SDK/src/OS.c", "src/lib/util.cc", "src/lib/util.cxx",
            "src/MSL_C/ansi_files.c"} <= set(names)
    assert "src/game/main.c" not in names  # a game library's source is the game's, not the SDK's
    assert not any(p.suffix in (".h", ".hpp") for p in found)


def test_a_projects_compile_command_is_rewritten_for_a_library_source(tmp_path):
    sep = "\\" if sys.platform == "win32" else "/"
    lib = tmp_path / "lib"
    include = lib / "include"
    include.mkdir(parents=True)
    cxx = lib / "MSL" / "src" / "mem.cpp"
    cxx.parent.mkdir(parents=True)
    cxx.write_text("")
    c = cxx.with_suffix(".c")
    c.write_text("")
    # what dtk-template's ninja says for one of the project's own objects: quotes and Windows separators
    command = (f"build{sep}tools{sep}sjiswrap.exe "
               f"\"build{sep}compilers{sep}Wii{sep}1.5{sep}mwcceppc.exe\" -nodefaults -O4,p -lang=c -MMD "
               f"-c \"src{sep}auto{sep}text_8004AEE0.c\" -o \"build{sep}RO3EXJ{sep}src{sep}auto\"")
    template = sdklib._split_command(command)
    assert template[0] == f"build{sep}tools{sep}sjiswrap.exe"
    assert template[1] == f"build{sep}compilers{sep}Wii{sep}1.5{sep}mwcceppc.exe"
    assert "-MMD" in template  # the split keeps it; the rewrite drops it
    argv, cache = sdklib._source_argv(tmp_path, "RO3EXJ", cxx, (lib,), template)
    assert argv[argv.index("-c") + 1] == str(cxx.relative_to(tmp_path))
    assert argv[argv.index("-o") + 1] == str(cache)  # mwcc writes <stem>.o into the directory
    assert "-MMD" not in argv and "-lang=c++" in argv
    assert cache.parent.name == "sdk" and cache.parent.parent.name == ".decomp-wtf"
    pairs = set(zip(argv, argv[1:]))
    assert ("-i", str(cxx.parent)) in pairs  # the library's own headers
    assert ("-i", str(include)) in pairs
    assert "-Drestrict=" not in argv
    retried, _ = sdklib._source_argv(tmp_path, "RO3EXJ", cxx, (lib,), template, restrict=True)
    assert "-Drestrict=" in retried
    c_argv, _ = sdklib._source_argv(tmp_path, "RO3EXJ", c, (lib,), template)
    assert "-lang=c" in c_argv and "-lang=c++" not in c_argv


def test_another_projects_library_target_objects_are_preferred(tmp_path):
    obj = tmp_path / "build" / "GAMEID" / "obj"
    (obj / "MSL_C").mkdir(parents=True)
    (obj / "game").mkdir()
    lib = obj / "MSL_C" / "ansi_files.o"
    game = obj / "game" / "main.o"
    lib.write_bytes(b"")
    game.write_bytes(b"")
    (tmp_path / "objdiff.json").write_text(json.dumps({"units": [
        {"target_path": "build/GAMEID/obj/MSL_C/ansi_files.o"},
        {"target_path": "build/GAMEID/obj/game/main.o"}]}), encoding="utf-8")
    assert sdklib.target_objects(tmp_path) == [lib]
    # a project whose objects aren't under a library's name still gives its objects
    plain = tmp_path / "plain"
    (plain / "build" / "GAMEID" / "obj" / "game").mkdir(parents=True)
    only = plain / "build" / "GAMEID" / "obj" / "game" / "main.o"
    only.write_bytes(b"")
    assert sdklib.target_objects(plain) == [only]


# ------------------------------------------------------------------ the demo's objects as another decomp's libraries

@pytest.mark.skipif(DEMO_SKIP, reason="needs CodeWarrior (mwcc, proprietary)")
def test_another_decomp_of_the_same_game_gives_only_its_library_sources(tmp_path, monkeypatch):
    """A second import of a Wii game, its objects all stand-ins, gave the first 17,188 of its 18,229 functions as "the
    SDK's library code" (none of its objects were under a library's name, so all of them counted). Another decomp of
    the same game, in any region, gives only its library sources; another game's decomp still gives its objects."""
    from types import SimpleNamespace

    from decompnet.consoles import gc_wii

    own, again, japan, other = (tmp_path / n for n in ("own", "again", "japan", "other"))
    for root, gid in ((own, "RO3EXJ"), (again, "RO3EXJ"), (japan, "RO3J01"), (other, "GZLE01")):
        (root / "config" / gid).mkdir(parents=True)
    rows = [{"root": str(r), "config": json.dumps({"platform": "wii"})} for r in (own, again, japan, other)]
    net = SimpleNamespace(store=SimpleNamespace(all=lambda *_: rows))
    used, compiled = [], []
    monkeypatch.setattr(sdklib, "target_objects", lambda root: [root / "build" / "x.o"])
    monkeypatch.setattr(sdklib, "source_files", lambda root: [root / "libs" / "a.c"] if root != own else [])
    monkeypatch.setattr(sdklib, "set_aside_objects", lambda *a, owner="", **k: used.append(owner))
    monkeypatch.setattr(sdklib, "set_aside_sources", lambda root, v, dol, sources, *a, **k: compiled.extend(sources))
    gc_wii._set_aside_library_code(net, own, "RO3EXJ", b"dol", set())
    assert used == ["other"]
    assert compiled == [again / "libs" / "a.c", japan / "libs" / "a.c"]
    assert gc_wii.same_game("RO3EXJ", japan) and not gc_wii.same_game("RO3EXJ", other)


def test_a_projects_library_sources_are_named_and_set_aside(tmp_path, monkeypatch):
    dol, functions = _demo()
    config = tmp_path / "config" / "DEMO"
    config.mkdir(parents=True)
    lines = [f"fn_{addr:08X} = .text:0x{addr:08X}; // type:function size:0x{size:X}"
             for addr, size in sorted(set(functions.values()))]
    (config / "symbols.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    lib = tmp_path / "lib" / "MSL" / "src"
    lib.mkdir(parents=True)
    for unit in ZLIB_UNITS:
        (lib / f"{unit}.c").write_text("")
    objects = [BUILD / f"{unit}.o" for unit in ZLIB_UNITS]
    monkeypatch.setattr(sdklib, "compile_sources", lambda *args, **kwargs: objects)
    sources = sdklib.source_files(tmp_path)
    crc_addr, _ = functions["crc32"]
    kept = f"fn_{crc_addr:08X}"  # its C is in the project: the name stays even though it's set aside
    deflate_addr, _ = functions["deflate"]
    mentioned = f"fn_{deflate_addr:08X}"  # the project's C calls it by that name: renaming would break the call
    inflate_addr, _ = functions["inflate"]
    inflate_old = f"fn_{inflate_addr:08X}"
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "caller.c").write_text(
        f"void f(void) {{ {mentioned}(); {inflate_old}(); }}\nvoid g(void) {{ inflate(); }}\n")
    said = sdklib.set_aside_sources(tmp_path, "DEMO", dol, sources, rename=True, keep={kept})
    assert said and "decompiled source" in said and "named after it" in said
    aside = json.loads((config / "set_aside.json").read_text(encoding="utf-8"))
    assert "adler32" in aside
    assert kept in aside and "crc32" in aside[kept]
    assert mentioned in aside and "deflate" in aside[mentioned]
    # the C already has a name "inflate": the new name would collide with it, so the symbol keeps fn_...
    assert inflate_old in aside and "inflate" in aside[inflate_old]
    assert all("Nintendo SDK library code" in why for why in aside.values())
    text = (config / "symbols.txt").read_text(encoding="utf-8")
    assert "adler32 = .text:" in text and f"{kept} = .text:" in text and f"{mentioned} = .text:" in text
    assert "crc32 = .text:" not in text and "deflate = .text:" not in text and "inflate = .text:" not in text
    assert f"{inflate_old} = .text:" in text
    for name in ("clamp_s32", "abs_s32", "lerp", "player_take_damage"):
        addr, _ = functions[name]
        assert f"fn_{addr:08X} = .text:" in text and f"fn_{addr:08X}" not in aside
    assert sdklib.set_aside_sources(tmp_path, "DEMO", dol, sources, rename=True, keep={kept}) is None  # same sources


@pytest.mark.skipif(DEMO_SKIP, reason="needs CodeWarrior (mwcc, proprietary)")
def test_another_decomps_built_objects_are_set_aside(tmp_path):
    dol, functions = _demo()
    config = tmp_path / "config" / "DEMO"
    config.mkdir(parents=True)
    lines = [f"fn_{addr:08X} = .text:0x{addr:08X}; // type:function size:0x{size:X}"
             for addr, size in sorted(set(functions.values()))]
    (config / "symbols.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    objects = [BUILD / f"{unit}.o" for unit in ZLIB_UNITS]
    said = sdklib.set_aside_objects(tmp_path, "DEMO", dol, objects)
    assert said and "built objects" in said
    aside = json.loads((config / "set_aside.json").read_text(encoding="utf-8"))
    # rename is off for another project's objects: the game keeps its names, the reason says whose code it is
    assert all("Nintendo SDK library code" in why for why in aside.values())
    assert any("adler32" in why for why in aside.values())
    assert any("crc32" in why for why in aside.values())
    assert any("deflate" in why for why in aside.values())
    assert sdklib.set_aside_objects(tmp_path, "DEMO", dol, objects) is None  # the same objects and game
