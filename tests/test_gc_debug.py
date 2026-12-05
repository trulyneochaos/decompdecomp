"""The game's own debug information on GameCube and Wii: the CodeWarrior linker map its disc may ship
(consoles/gc_wii/debuginfo.py). A map that fits the program names its functions before the project has C for them,
and each function's brief says its real name and the object file it came from. The demo-based check (a map the demo's
own link wrote, beside its DOL) is in test_gc_features.py."""

import json
from pathlib import Path

from decompnet import consoles
from decompnet.consoles.gc_wii import debuginfo, recover
from decompnet.forks.project import ForkProject

MAP = """\
Link map of __start
 1] __start(func, weak) found in crt0.o

.init section layout
  Starting        Virtual
  address  Size   address
  -----------------------
  00000000 000134 80003100  1 .init \tcrt0.o
  00000000 00001c 80003100  4 __init_registers \tcrt0.o

.text section layout
  Starting        Virtual  File
  address  Size   address  offset
  ---------------------------------
  00000000 000098 800032a0 000003a0  1 .text \tgame.o
  00000000 00001c 800032a0 000003a0  4 abs_s32 \tgame.o
  0000001c 000020 800032bc 000003bc  4 OSInit \tos.a OSInit.c
  00000000 000000 800032bc _entry (entry of OSInit) \tos.a OSInit.c

.data section layout
  Starting        Virtual
  address  Size   address
  -----------------------
  00000000 000010 80100000  4 gThing \tgame.o
"""
SYMBOLS = """\
fn_80003100 = .init:0x80003100; // type:function size:0x1C scope:global
fn_800032A0 = .text:0x800032A0; // type:function size:0x1C scope:global
fn_800032BC = .text:0x800032BC; // type:function size:0x20 scope:global
fn_800032DC = .text:0x800032DC; // type:function size:0x20 scope:global
"""


def test_a_map_is_read():
    entries = debuginfo.parse_map(MAP)
    assert [(e["name"], e["addr"], e["size"], e["object"], e["library"]) for e in entries] == [
        ("__init_registers", 0x80003100, 0x1C, "crt0.o", ""), ("abs_s32", 0x800032A0, 0x1C, "game.o", ""),
        ("OSInit", 0x800032BC, 0x20, "OSInit.c", "os.a")]


def test_a_map_naming_functions_by_their_signatures_is_read():
    """A Wii game's map names a function by its whole signature, spaces and all, then a tab and its object; a map
    written with spaces alone still gives one-word names."""
    text = (".text section layout\n"
            "  00000054 000144 80006974  4 drawCallback(J2DOrthoGraph &, void *) \td_home_button.o \n"
            "  00000198 000078 80006ab8  4 dHomeButton_c::create_(int, void *) \td_home_button.o \n"
            "  000001c0 00001c 80006b40  4 abs_s32 game.o\n")
    assert [(e["name"], e["addr"], e["object"]) for e in debuginfo.parse_map(text)] == [
        ("drawCallback(J2DOrthoGraph &, void *)", 0x80006974, "d_home_button.o"),
        ("dHomeButton_c::create_(int, void *)", 0x80006AB8, "d_home_button.o"), ("abs_s32", 0x80006B40, "game.o")]


def _project(tmp_path: Path) -> Path:
    config = tmp_path / "config" / "GTEST01"
    config.mkdir(parents=True)
    (config / "symbols.txt").write_text(SYMBOLS, encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.c").write_text("void fn_800032DC(void) {}\n", encoding="utf-8")
    (tmp_path / ".decomp.wtf.json").write_text(json.dumps({"created": "from scratch", "version": "GTEST01"}))
    return tmp_path


def test_a_map_that_fits_names_the_functions(tmp_path, monkeypatch):
    root = _project(tmp_path)
    monkeypatch.setattr(debuginfo, "MIN_FITS", 2)
    said = debuginfo.apply(root, "GTEST01", [("files/game.map", MAP)], keep={"fn_80003100"}, log=lambda *_: None)
    assert "3 of its functions" in said and "2 named" in said
    names = [f.name for f in recover.functions(root, "GTEST01")]
    assert names == ["fn_80003100", "abs_s32", "OSInit", "fn_800032DC"]  # (kept: a name the project's work has)
    fp = ForkProject(root, "gc")
    known = consoles.get("gc").debug_of(fp, "GTEST01", "OSInit")
    assert known["object"] == "OSInit.c" and known["library"] == "os.a"
    assert "OSInit.c of os.a" in "\n".join(consoles.get("gc").debug_brief(known))


def test_a_map_that_doesnt_fit_is_left(tmp_path):
    root = _project(tmp_path)
    assert debuginfo.apply(root, "GTEST01", [("other.map", MAP.replace("800032a0", "80009000"))],
                           log=lambda *_: None) is None
    assert not debuginfo.load(root, "GTEST01")


def test_a_dol_s_map_beside_it(tmp_path):
    (tmp_path / "sys").mkdir()
    (tmp_path / "files").mkdir()
    (tmp_path / "sys" / "main.dol").write_bytes(b"\0" * 0x100)
    (tmp_path / "files" / "game.MAP").write_text(MAP, encoding="utf-8")
    assert [name for name, _ in debuginfo.map_files(tmp_path / "sys" / "main.dol")] == ["game.MAP"]
