"""The rows of ROADMAP.md's table a GameCube game started from scratch has, run on the demo game (projects/demo-gc)
through the same engine and network calls the app and agents use: each change to the project's functions is kept only
while the game rebuilds byte for byte. Needs CodeWarrior, dtk and the rest of the demo's tools (wibo off Windows);
skipped without them, as in CI."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import consoles, seeds, structs, toolchains
from decompnet.app.engine import RomNetwork
from decompnet.forks import csource

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "projects" / "demo-gc"
GAME_C = ROOT / "projects" / "demo-n64" / "original" / "game.c"
GC = consoles.get("gc")


def _missing() -> list[str]:
    import shutil

    out = []
    for tool in GC.demo_tools:
        try:
            tc = toolchains.get(tool)
            if not (tc.supported and toolchains.installed(tool) is not None):
                out.append(tool)
        except toolchains.ToolchainError:
            if shutil.which(tool) is None:
                out.append(tool)
    return out


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    if (missing := _missing()):
        pytest.skip(f"the GameCube demo needs {', '.join(missing)}")
    key = DEMO / "build" / "demo.json"
    if not key.exists():
        subprocess.run([sys.executable, str(DEMO / "build.py")], check=True)
    built = json.loads(key.read_text())
    work = tmp_path_factory.mktemp("gc")
    net = RomNetwork(work / "app.db", work)
    slug = net.import_rom(DEMO / "build" / built["game"], confirmed=True, log=lambda *_: None)
    return net, slug, built["symbols"]


def _name(net, slug, symbols, name: str) -> str:
    address = symbols[name]
    pid = net.project_row(slug)["id"]
    return next(r["name"] for r in net.store.all("SELECT name FROM functions WHERE project_id=?", pid)
                if f"{address:08x}" in r["name"].lower())


def _agree(net, slug, call, *args) -> str:
    """Three agents of two models say the same: what a function end or a join needs."""
    said = ""
    for who in ("model-a-1", "model-a-2", "model-b-1"):
        said = call(net.local_agent(who)[0], slug, *args)
    return said


def test_function_ends_and_joins_hold_by_the_rebuild(demo):
    net, slug, symbols = demo
    fp = net.forks.get(slug)[1]
    name = _name(net, slug, symbols, "game_tick")
    start, size = GC.function_extent(fp, name)
    at = start + 0x10
    said = _agree(net, slug, net.forks.report_boundary, name, f"0x{at:08X}",
                  "a second function starts here: it saves its own registers")
    assert "still builds byte for byte" in said, said
    assert GC.function_extent(net.forks.get(slug)[1], name) == (start, 0x10)
    tail = f"fn_{at:08X}"
    assert net.store.one("SELECT 1 FROM functions WHERE project_id=? AND name=?", net.project_row(slug)["id"], tail)
    said = _agree(net, slug, net.forks.propose_join, name, tail, "the tail reads r31, which only the head sets")
    assert "still builds byte for byte" in said, said
    assert GC.function_extent(net.forks.get(slug)[1], name) == (start, size)


def test_check_again_analyses_once(demo):
    net, slug, _ = demo
    GC.on_start(net, slug, log=lambda *_: None)
    assert net.forks.get(slug)[1].manifest["analysis"] == GC.ANALYSIS


def test_search_flags_finds_the_files_flags(demo):
    net, slug, symbols = demo
    name = _name(net, slug, symbols, "abs_s32")
    source = csource.get(GAME_C.read_text(), "abs_s32").replace("abs_s32(", f"{name}(", 1)
    _, fp, _ = net.forks.get(slug)
    unit = fp.unit(net.store.one("SELECT unit FROM functions WHERE project_id=? AND name=?",
                                 net.project_row(slug)["id"], name)["unit"])
    assert GC.file_flags(fp, unit.source) == []
    GC.set_file_flags(fp, unit.source, ["-O0"])  # the file built wrong: search_flags finds the project's flags back
    fp.git("commit", "-qam", "build the file at -O0")
    agent = net.local_agent("flags-agent")[0]
    said = net.forks.search_flags(agent, slug, name, source=source)
    assert "is built with them from now on" in said, said
    assert GC.file_flags(net.forks.get(slug)[1], unit.source) == []
    with pytest.raises(Exception, match="isn't a flag"):  # (named flags are the catalogue's, nothing else)
        GC.flag_variants([], net.forks.get(slug)[1], unit.source, "-o /tmp/x")
    assert GC.flag_variants([], net.forks.get(slug)[1], unit.source, "-inline deferred -O4,s")[1] == [
        "-inline deferred", "-O4,s"]


@pytest.mark.skipif(not seeds.available(), reason="m2c isn't installed")
def test_drafts_follow_the_headers_and_redraft(demo):
    net, slug, symbols = demo
    proj, fp, cfg = net.forks.get(slug)
    name = _name(net, slug, symbols, "entity_update_physics")
    fn = net.store.one("SELECT * FROM functions WHERE project_id=? AND name=?", proj["id"], name)
    unit = fp.unit(fn["unit"])
    before = net.forks._m2c_plan(fp, cfg, fn, unit)
    assert before is not None and net.forks.can_draft(net.project_row(slug))
    header = fp.root / "include" / "common.h"
    text = header.read_text(encoding="utf-8")
    header.write_text(text.replace("#endif", f"typedef struct Entity {{ f32 x, y, vx, vy; }} Entity;\n"
                                             f"void {name}(Entity *e);\n#endif"), encoding="utf-8")
    try:
        after = net.forks._m2c_plan(fp, cfg, fn, unit)
        assert after[0] != before[0] and "Entity" in after[1]
        assert fn["id"] in net.forks.stale_drafts(net.project_row(slug))
        draft = net.forks.background_draft(net.project_row(slug), net.store.one("SELECT * FROM functions WHERE id=?",
                                                                                fn["id"]))
        assert draft and "Entity" in draft, draft
        said = net.forks.redraft(slug, name, "typedef struct Thing { s32 hp; } Thing;")
        assert "m2c's draft" in said and name in said
    finally:
        header.write_text(text, encoding="utf-8")


def test_the_games_own_map_names_its_functions(demo, tmp_path):
    """The demo's link wrote CodeWarrior's map (build/map/): beside a copy of the program, the import reads it."""
    import shutil

    shutil.copy(DEMO / "build" / "main.dol", tmp_path / "main.dol")
    shutil.copy(DEMO / "build" / "map" / "demoq_gc.map", tmp_path / "demoq_gc.map")
    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")  # (the same game in the first app is its first project)
    slug = net.import_rom(tmp_path / "main.dol", confirmed=True, log=lambda *_: None)
    names = {r["name"] for r in net.store.all("SELECT name FROM functions WHERE project_id=?",
                                              net.project_row(slug)["id"])}
    assert {"abs_s32", "entity_update_physics", "game_tick"} <= names
    agent = net.local_agent("map-agent")[0]
    brief = net.forks.claim(agent, slug, "abs_s32")
    assert "The game's own linker map says" in brief and "game.o" in brief, brief[-2000:]


def test_reimport_analyses_again_and_keeps_the_work(demo):
    """An older analysis (a function cut short) and a name given since: Reimport's new analysis puts the function back
    whole, and the name stays at its address."""
    from decompnet.consoles.gc_wii import recover

    net, slug, symbols = demo
    tick, absolute = _name(net, slug, symbols, "game_tick"), _name(net, slug, symbols, "abs_s32")
    version = net.forks.get(slug)[1].manifest["version"]
    start, size = GC.function_extent(net.forks.get(slug)[1], tick)

    def older(fp):
        said = recover.cut_function(fp.root, version, tick, start + 0x10)
        path = fp.root / "config" / version / "symbols.txt"
        path.write_text(path.read_text(encoding="utf-8").replace(f"{absolute} =", "abs_value ="), encoding="utf-8")
        return said
    assert net.forks.reanalyse(slug, older, log=lambda *_: None)
    said = net.forks.reimport(slug, DEMO / "build" / "main.dol", log=lambda *_: None)
    fp = net.forks.get(slug)[1]
    assert GC.function_extent(fp, tick) == (start, size), said
    assert GC.function_extent(fp, f"fn_{start + 0x10:08X}") is None
    assert GC.function_extent(fp, "abs_value") is not None


def test_struct_layouts_from_the_program(demo):
    net, slug, symbols = demo
    fp = net.forks.get(slug)[1]
    found = GC.structs(fp)
    name = _name(net, slug, symbols, "entity_update_physics")
    arg0 = found.type_of((structs.ARGUMENT, found.symbols[name], 0))
    assert arg0 is not None and found.layout(arg0).fields
    said = net.forks.guess_struct(slug, name, "arg0")
    assert f"S_{name}_arg0" in said and "unk_" in said, said
    assert re.search(r"No C\+\+ classes", net.forks.get_class(slug))  # (the demo is C: no vtables)
