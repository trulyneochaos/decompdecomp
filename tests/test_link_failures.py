"""A file that didn't link isn't tried again until it changes: each try rebuilds the game with the project locked, and
a Wii game's 13 files that didn't link were tried one at a time after every match (about 95 seconds each), so every
agent's compile waited past its time limit and nothing matched."""

from types import SimpleNamespace

from decompnet.app.engine import RomNetwork


def _finished(src: str) -> dict:
    return {"name": "main/" + src, "metadata": {"source_path": src},
            "measures": {"total_code": 8, "matched_code": 8, "total_data": 0, "matched_data": 0}}


def test_a_file_that_didnt_link_waits_until_it_changes(tmp_path):
    net = RomNetwork(tmp_path / "app.db", tmp_path)
    root = tmp_path / "game"
    (root / "src").mkdir(parents=True)
    for name in ("a.c", "b.c"):
        (root / "src" / name).write_text(f"int {name[0]}(void) {{ return 0; }}\n", encoding="utf-8")
    net.forks._register("game", "Game", "", root, {"platform": "gc"}, "made")
    fp = SimpleNamespace(root=root, link_states=lambda: {"src/a.c": ("NonMatching", 0, 0),
                                                         "src/b.c": ("NonMatching", 0, 0)})
    rep = {"units": [_finished("src/a.c"), _finished("src/b.c")]}
    assert net.forks.link_candidates(net.project_row("game"), fp, rep) == ["src/a.c", "src/b.c"]

    net.forks._remember_link_failures(net.project_row("game"), [], {"src/a.c": "FAILED: build/ok"})
    assert net.forks.link_candidates(net.project_row("game"), fp, rep) == ["src/b.c"]
    assert net.cfg(net.project_row("game"))["link_failed"] == {"src/a.c": "FAILED: build/ok"}  # (still shown)

    (root / "src" / "a.c").write_text("int a(void) { return 1; }\n", encoding="utf-8")  # an agent changed it
    assert net.forks.link_candidates(net.project_row("game"), fp, rep) == ["src/a.c", "src/b.c"]

    net.forks._remember_link_failures(net.project_row("game"), ["src/a.c"], {})  # it linked: nothing kept
    cfg = net.cfg(net.project_row("game"))
    assert cfg["link_failed"] == {} and cfg["link_failed_at"] == {}
