"""The rows of ROADMAP.md's table a GameCube game started from scratch has, run on the demo game (projects/demo-gc)
through the same engine and network calls the app and agents use: each change to the project's functions is kept only
while the game rebuilds byte for byte. Needs CodeWarrior, dtk and the rest of the demo's tools (wibo off Windows);
skipped without them, as in CI."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import consoles, toolchains
from decompnet.app.engine import RomNetwork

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
