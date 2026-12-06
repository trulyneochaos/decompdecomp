"""Editing a dtk-template project's file layout like a contributor: splits.txt round trips, configure.py gets new
files in the right library with the settings its neighbours use, or a new library made like a sibling module's."""

import struct
from pathlib import Path

import pytest

from decompnet.forks import dtksplits

SPLITS = """Sections:
\t.text       type:code align:4
\t.rodata     type:rodata align:32
\t.data       type:data align:8

REL/m656DLL/prolog.c:
\t.text       start:0x00000000 end:0x000000A0

REL/m656DLL/game.c:
\t.text       start:0x000000A0 end:0x0000961C
\t.rodata     start:0x00000000 end:0x00000220
\t.data       start:0x00000000 end:0x000006CA
"""

CONFIGURE = '''\
def Rel(lib_name, objects):
    return {"lib": lib_name, "mw_version": "GC/1.3.2", "objects": objects}


config.libs = [
    {
        "lib": "Runtime.PPCEABI.H",
        "objects": [
            Object(Matching, "Runtime.PPCEABI.H/__va_arg.c"),
            Object(NonMatching, "Runtime.PPCEABI.H/ptmf.c"),
        ],
    },
    Rel(
        "m656DLL",
        objects={
            Object(Matching, "REL/m656DLL/prolog.c", extra_cflags=["-pooldata off"]),
            Object(
                NonMatching,
                "REL/m656DLL/game.c",
                extra_cflags=["-pooldata off"],
            ),
            Object(Matching, "REL/m656DLL/runtime.c", extra_cflags=["-DRUNTIME=1", "-pooldata off"]),
        },
    ),
]
'''


def test_splits_round_trip_and_owner():
    sp = dtksplits.Splits.parse(SPLITS)
    assert sp.render() == SPLITS
    assert [f.name for f in sp.files] == ["REL/m656DLL/prolog.c", "REL/m656DLL/game.c"]
    assert sp.owner(".text", 0x100).name == "REL/m656DLL/game.c" and sp.owner(".rodata", 0x300) is None


def test_libraries_and_their_files():
    libs = dtksplits.libs(CONFIGURE)
    assert [lib.name for lib in libs] == ["Runtime.PPCEABI.H", "m656DLL"]
    assert [p for p, _, _ in libs[1].objects] == ["REL/m656DLL/prolog.c", "REL/m656DLL/game.c", "REL/m656DLL/runtime.c"]


def test_a_new_file_goes_next_to_its_neighbours_with_their_settings():
    text = dtksplits.add_objects(CONFIGURE, "m656DLL", ["REL/m656DLL/text_00001000.c"])
    assert 'Object(NonMatching, "REL/m656DLL/text_00001000.c", extra_cflags=["-pooldata off"])' in text
    assert "RUNTIME=1\", \"-pooldata off\"]),\n            Object(NonMatching" in text
    assert dtksplits.add_objects(text, "m656DLL", ["REL/m656DLL/text_00001000.c"]) == text  # listed already
    compile(text, "configure.py", "exec")


def test_a_module_without_a_library_gets_one_like_its_sibling():
    text = dtksplits.add_objects(CONFIGURE, "m657DLL", ["REL/m657DLL/text_00000000.cpp"])
    libs = dtksplits.libs(text)
    assert [lib.name for lib in libs] == ["Runtime.PPCEABI.H", "m656DLL", "m657DLL"]
    assert [p for p, _, _ in libs[2].objects] == ["REL/m657DLL/text_00000000.cpp"]
    assert 'Rel(\n        "m657DLL",\n        objects={\n            Object(NonMatching, "REL/m657DLL/text_00000000.cpp", ' \
           'extra_cflags=["-pooldata off"]),\n        },\n    ),' in text
    compile(text, "configure.py", "exec")


def test_a_program_with_two_sections_of_one_name_gets_unique_names(tmp_path):
    """Mario Kart: Double Dash!! has a section of its own (.BINARY, archives) before .rodata. dtk names both .rodata,
    writes that into splits.txt and then can't read it back ("Multiple sections with name .rodata"). The extra one
    gets a name of its own (letters and digits: dtk reads no other section names in symbols.txt), the usual name
    stays on the section where the standard layout has it, and dtk analyses the program again (its symbols start over)."""
    from decompnet.consoles.gc_wii.scratch import _unique_sections

    config = tmp_path / "config" / "GM4P01"
    config.mkdir(parents=True)
    (config / "splits.txt").write_text(
        "Sections:\n\t.init       type:code align:4\n\t.ctors      type:rodata align:32\n\t.rodata     type:rodata align:32\n"
        "\t.rodata     type:rodata align:8\n\t.data       type:data align:16\n\nauto_00_80003100_init.s:\n"
        "\t.init       start:0x80003100 end:0x80003154\n", encoding="utf-8")
    (config / "symbols.txt").write_text("lbl_802D8AA0 = .rodata:0x802D8AA0; // type:object size:0x5413A\n", encoding="utf-8")
    assert _unique_sections(tmp_path, "GM4P01") == [".rodata2"]
    assert (config / "splits.txt").read_text(encoding="utf-8") == (
        "Sections:\n\t.init       type:code align:4\n\t.ctors      type:rodata align:32\n\t.rodata2    type:rodata align:32\n"
        "\t.rodata     type:rodata align:8\n\t.data       type:data align:16\n")
    assert not (config / "symbols.txt").exists()
    assert _unique_sections(tmp_path, "GM4P01") == []  # nothing left to rename


def test_hand_written_code_gets_a_function_hint(tmp_path):
    """Mario Kart Wii's copy routine has branch targets dtk takes for a function inside a function ("Overlapping
    functions"): the first is declared to end where the second starts, and the analysis runs again."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint

    (tmp_path / "config" / "RMCP01").mkdir(parents=True)
    tail = "Caused by:\n    Overlapping functions 3:0x800E9D34-3:0x800E9DA0 -> 3:0x800E9D44\nninja: error"
    assert _overlap_hint(tmp_path, "RMCP01", tail) == "0x800E9D34"
    assert (tmp_path / "config" / "RMCP01" / "symbols.txt").read_text() == \
        "fn_800E9D34 = .text:0x800E9D34; // type:function size:0x10\n"
    assert _overlap_hint(tmp_path, "RMCP01", tail) is None  # said once: no loop
    assert _overlap_hint(tmp_path, "RMCP01", "some other failure") is None


def test_a_link_failure_tries_the_next_newer_linker(monkeypatch, tmp_path):
    from decompnet.consoles.gc_wii import scratch as scratch_dtk

    for v in ("GC/1.3.2", "GC/2.7"):  # 2.6 isn't installed here: skipped
        (tmp_path / v).mkdir(parents=True)
        (tmp_path / v / "mwldeppc.exe").write_bytes(b"")
    monkeypatch.setattr(scratch_dtk.toolchains, "path", lambda tid: tmp_path)
    crash = "### mwldeppc.exe Linker Error:\n#   internal linker error: File: 'ELF_PPC_EABI.c' Line: 2687."
    assert scratch_dtk._next_linker("GC/1.3.2", crash) == "GC/2.7"
    assert scratch_dtk._next_linker("GC/2.7", crash) is None  # nothing newer installed
    assert scratch_dtk._next_linker("GC/1.3.2", "### mwldeppc.exe Linker Error:\n#   undefined: __start") is None  # not a crash
    assert scratch_dtk._next_linker("GC/1.3.2", "build/GZ2E01/main.dol: \x1b[31mFAILED\x1b[39m") == "GC/2.7"  # links, other bytes
    assert scratch_dtk.comment_version("GC/2.7") == 11


def test_hand_written_code_cut_in_two_becomes_one_function(tmp_path):
    """dtk's first analysis of Mario Kart Wii cuts DWCi_Np_CPUCopyFast (0x800E941C, 0x984 bytes) in two and then can't
    read that back ("Overlapping functions 0x800E9D34-0x800E9DA0 -> 0x800E9D44"): the two become one function again,
    as in the community's project, and dtk analyses the whole game."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint

    (tmp_path / "config" / "RMCP01").mkdir(parents=True)
    path = tmp_path / "config" / "RMCP01" / "symbols.txt"
    path.write_text("fn_800E9414 = .text:0x800E9414; // type:function size:0x8\n"
                    "fn_800E941C = .text:0x800E941C; // type:function size:0x918\n"
                    "fn_800E9D34 = .text:0x800E9D34; // type:function size:0x6C\n"
                    "fn_800E9DA0 = .text:0x800E9DA0; // type:function size:0x48\n", encoding="utf-8")
    tail = "Overlapping functions 3:0x800E9D34-3:0x800E9DA0 -> 3:0x800E9D44"
    assert _overlap_hint(tmp_path, "RMCP01", tail) == "0x800E941C"
    assert path.read_text(encoding="utf-8").splitlines() == [
        "fn_800E9414 = .text:0x800E9414; // type:function size:0x8",
        "fn_800E941C = .text:0x800E941C; // type:function size:0x984",
        "fn_800E9DA0 = .text:0x800E9DA0; // type:function size:0x48"]


def test_a_function_dtk_stops_short_of_is_declared_from_the_exception_table(tmp_path, monkeypatch):
    """RoadKill has zeroed words inside a real function at 0x8004C13C: dtk's analysis ends it there, then finds no
    function for the exception table's entry ("Failed to find function symbol"). The function is declared with the
    table's size, and the analysis runs again."""
    import struct

    from decompnet.consoles.gc_wii import scratch as scratch_dtk

    text, index = 0x80004000, 0x80008000
    entries = struct.pack(">6I", 0x8004C000, 0x13C, 0x80007000, 0x8004C13C, 0x128, 0x80007008)
    dol = bytearray(0x100)
    struct.pack_into(">II", dol, 0, 0x100, 0x100 + 0x10)  # offsets: text section 0, data section 0 (index 7)
    struct.pack_into(">I", dol, 7 * 4, 0x110)
    struct.pack_into(">I", dol, 72, text)
    struct.pack_into(">I", dol, 72 + 7 * 4, index)
    struct.pack_into(">I", dol, 144, 0x10)
    struct.pack_into(">I", dol, 144 + 7 * 4, len(entries))
    dol += bytes(0x10) + entries
    monkeypatch.setattr(scratch_dtk, "_dtk_sections", lambda _: [(".text", 0x80004000, 0x50000),
                                                                  ("extabindex", index, len(entries))])
    (tmp_path / "config" / "GOCE5D").mkdir(parents=True)
    path = tmp_path / "config" / "GOCE5D" / "symbols.txt"
    path.write_text("lbl_8004C13C = .text:0x8004C13C; // type:label\n", encoding="utf-8")
    tail = ("Failed: While processing object 'main.dol' (module ID 0)\n\nCaused by:\n"
            "    Failed to find function symbol @ 3:0x8004C13C\nninja: error: rebuilding 'build.ninja': subcommand failed")
    assert scratch_dtk._declare_function(tmp_path, "GOCE5D", bytes(dol), tail) == ("0x8004C13C", 0x128)
    assert path.read_text(encoding="utf-8") == "fn_8004C13C = .text:0x8004C13C; // type:function size:0x128\n"
    assert scratch_dtk._declare_function(tmp_path, "GOCE5D", bytes(dol), tail) is None  # said once: no loop
    assert scratch_dtk._declare_function(tmp_path, "GOCE5D", bytes(dol), tail.replace("13C", "200")) is None  # not in the table


def _rel(module_id: int, imports: list[int]) -> bytes:
    """A minimal REL header (version 3, one section) with an import table naming `imports`."""
    imp = b"".join(struct.pack(">II", i, 0) for i in imports)
    head = struct.pack(">IIIIIIIIIIII", module_id, 0, 0, 1, 0x48, 0, 0, 3, 0, 0, 0x50, len(imp))
    return head.ljust(0x50, b"\0") + imp


def test_modules_that_need_a_module_the_disc_keeps_compressed_are_left_out_at_once(tmp_path):
    """#20: Sonic Adventure DX's event modules all import from a module the disc keeps compressed (SaCompGC), so
    decomp-toolkit stopped on one after another ("Failed to locate module 1") and the import gave up after 40
    analyses. Every module that needs the missing one goes in one step; the others stay."""
    from decompnet.consoles.gc_wii import scratch as scratch_dtk

    gid, base = "GXSP8P", tmp_path / "orig" / "GXSP8P"
    (base / "files").mkdir(parents=True)
    for name, imports in (("ev000b", [0, 1]), ("ev000c", [0, 1, 7]), ("adv00", [0])):
        (base / "files" / f"{name}.rel").write_bytes(_rel(9, imports))
    assert scratch_dtk.rel_imports(_rel(9, [0, 1])) == {0, 1}
    assert scratch_dtk.is_compressed_rel(b"\0" * 8 + b"SaCompGC" + b"\0" * 64)
    cfg = tmp_path / "config" / gid / "config.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f"object_base: orig/{gid}\nobject: sys/main.dol\nmodules:\n" + "".join(
        f"- object: files/{n}.rel\n  hash: 00\n  splits: config/{gid}/rels/{n}/splits.txt\n" for n in ("ev000b", "adv00", "ev000c")))
    tail = "Failed: Creating relocations for module ev000b\n\nCaused by:\n    Failed to locate module 1\n"
    assert scratch_dtk._drop_module(tmp_path, gid, tail) == ["ev000b", "ev000c"]
    text = cfg.read_text()
    assert "\n- object: files/adv00.rel" in text and "\n- object: files/ev000b.rel" not in text and "# - object: files/ev000c.rel" in text


def _ppc_elf(section_name: str, size: int, function: str = "f") -> bytes:
    """A minimal big-endian PowerPC ELF object: one code section of `size` bytes and a symbol table with `function`
    at its start."""
    ehdr_bytes, shdr_bytes, sym_bytes = 52, 40, 16
    shstr = b"\0" + section_name.encode() + b"\0.symtab\0.strtab\0.shstrtab\0"
    names = {n: shstr.index(n.encode() + b"\0") for n in (section_name, ".symtab", ".strtab", ".shstrtab")}
    strtab = b"\0" + function.encode() + b"\0"
    symtab = bytes(sym_bytes) + struct.pack(">IIIBBH", 1, 0, size, 0x12, 0, 1)  # GLOBAL FUNC in section 1
    body = bytes(size)
    offsets, at = [], ehdr_bytes
    for blob in (body, symtab, strtab, shstr):
        offsets.append(at)
        at += len(blob)
    shdrs = [bytes(shdr_bytes),
             struct.pack(">10I", names[section_name], 1, 6, 0, offsets[0], size, 0, 0, 4, 0),
             struct.pack(">10I", names[".symtab"], 2, 0, 0, offsets[1], len(symtab), 3, 1, 4, sym_bytes),
             struct.pack(">10I", names[".strtab"], 3, 0, 0, offsets[2], len(strtab), 0, 0, 1, 0),
             struct.pack(">10I", names[".shstrtab"], 3, 0, 0, offsets[3], len(shstr), 0, 0, 1, 0)]
    ehdr = (b"\x7fELF" + bytes([1, 2, 1]) + bytes(9)
            + struct.pack(">HHIIIIIHHHHHH", 1, 20, 1, 0, 0, at, 0, ehdr_bytes, 0, 0, shdr_bytes, len(shdrs), 4))
    return ehdr + body + symtab + strtab + shstr + b"".join(shdrs)


def test_overlap_hint_uses_renamed_section_when_program_has_multiple_text_sections(tmp_path):
    """#316: a GameCube program with multiple .text sections has earlier ones renamed (e.g. .text3) in splits.txt
    while the last keeps .text. When dtk stops on overlapping functions in section 3, _overlap_hint must emit
    .text3 (from splits.txt), not hardcoded .text (which points at the later .text range)."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint, _unique_sections

    gid = "GABC01"
    config = tmp_path / "config" / gid
    config.mkdir(parents=True)
    (config / "splits.txt").write_text(
        "Sections:\n"
        "\t.init       type:code align:4\n"
        "\textab       type:rodata align:4\n"
        "\textabindex  type:rodata align:4\n"
        "\t.text       type:code align:4\n"
        "\t.rodata     type:rodata align:32\n"
        "\t.text       type:code align:4\n"
        "\t.rodata     type:rodata align:8\n\n"
        "auto_03_80005E40_text:\n"
        "\t.text       start:0x80005E40 end:0x80057968\n",
        encoding="utf-8",
    )
    (config / "symbols.txt").write_text("fn_80057968 = .text:0x80057968; // type:function size:0x8\n", encoding="utf-8")

    assert _unique_sections(tmp_path, gid) == [".text3", ".rodata4"]
    assert not (config / "symbols.txt").exists()

    tail = "Caused by:\n    Overlapping functions 3:0x80057968-3:0x8005937C -> 3:0x80057970\nninja: error"
    assert _overlap_hint(tmp_path, gid, tail) == "0x80057968"
    assert (config / "symbols.txt").read_text(encoding="utf-8") == \
        "fn_80057968 = .text3:0x80057968; // type:function size:0x8\n"
    assert _overlap_hint(tmp_path, gid, tail) is None  # said once: no loop

    # Merging into a preceding function in .text3 also keeps the .text3 section name.
    (config / "symbols.txt").write_text(
        "fn_80057900 = .text3:0x80057900; // type:function size:0x68\n"
        "fn_80057968 = .text3:0x80057968; // type:function size:0x8\n",
        encoding="utf-8",
    )
    assert _overlap_hint(tmp_path, gid, tail) == "0x80057900"
    assert (config / "symbols.txt").read_text(encoding="utf-8").splitlines() == [
        "fn_80057900 = .text3:0x80057900; // type:function size:0x1A7C",
    ]


def test_declare_function_uses_renamed_section_from_splits(tmp_path, monkeypatch):
    """#316: _declare_function also honours the renamed section name in splits.txt (e.g. .text3) instead of the
    unrenamed duplicate .text from dtk dol info."""
    from decompnet.consoles.gc_wii import scratch as scratch_dtk

    index = 0x80008000
    entries = struct.pack(">3I", 0x8004C13C, 0x128, 0x80007008)
    dol = bytearray(0x100)
    struct.pack_into(">I", dol, 7 * 4, 0x100)
    struct.pack_into(">I", dol, 72 + 7 * 4, index)
    struct.pack_into(">I", dol, 144 + 7 * 4, len(entries))
    dol += entries
    monkeypatch.setattr(scratch_dtk, "_dtk_sections", lambda _: [
        (".init", 0x80003100, 0x100),
        ("extab", 0x80003200, 0x100),
        ("extabindex", index, len(entries)),
        (".text", 0x80009000, 0x50000),
        (".rodata", 0x80060000, 0x1000),
        (".text", 0x80100000, 0x20000),
    ])
    config = tmp_path / "config" / "GABC01"
    config.mkdir(parents=True)
    (config / "splits.txt").write_text(
        "Sections:\n\t.init       type:code align:4\n\textab       type:rodata align:4\n"
        "\textabindex  type:rodata align:4\n\t.text3      type:code align:4\n"
        "\t.rodata4    type:rodata align:32\n\t.text       type:code align:4\n",
        encoding="utf-8",
    )
    tail = ("Failed: While processing object 'main.dol' (module ID 0)\n\nCaused by:\n"
            "    Failed to find function symbol @ 3:0x8004C13C\nninja: error")
    assert scratch_dtk._declare_function(tmp_path, "GABC01", bytes(dol), tail) == ("0x8004C13C", 0x128)
    assert (config / "symbols.txt").read_text(encoding="utf-8") == \
        "fn_8004C13C = .text3:0x8004C13C; // type:function size:0x128\n"


def test_units_dtk_names_after_their_first_symbol_get_source_files_too(tmp_path):
    """dtk names a unit after its first symbol when it starts at one (auto_fn_8004AF50_text): a Wii game had 9,811 of
    them to 2,177 named by address, and only those got source files, so most of its functions had none. Its address
    is the symbol's, from symbols.txt (a module's its own), or the one its made-up name says (fn_80200000) when
    the SDK's names have replaced it there."""
    import json

    from decompnet.consoles.gc_wii.scratch import _code_units

    gid = "RABC01"
    (tmp_path / "build" / gid / "obj").mkdir(parents=True)
    (tmp_path / "config" / gid / "rels" / "mod").mkdir(parents=True)
    for name, size in (("a", 0x20), ("b", 0x10), ("c", 0x8), ("m", 0x30)):
        (tmp_path / "build" / gid / "obj" / f"{name}.o").write_bytes(_ppc_elf(".text", size))
    (tmp_path / "config" / gid / "symbols.txt").write_text(
        "fn_80100020 = .text:0x80100020; // type:function size:0x10\n"
        "OSInit = .text:0x80100030; // type:function size:0x8\n"
        "__pformatter = .text:0x80300000; // type:function size:0x8\n", encoding="utf-8")
    (tmp_path / "config" / gid / "rels" / "mod" / "symbols.txt").write_text(
        "fn_1_40 = .text:0x00000040; // type:function size:0x30\n", encoding="utf-8")
    obj = f"build/{gid}/obj"
    (tmp_path / "build" / gid / "config.json").write_text(json.dumps({
        "units": [{"name": "auto_05_80100000_text", "object": f"{obj}/a.o"},
                  {"name": "auto_fn_80100020_text", "object": f"{obj}/b.o"},
                  {"name": "auto_OSInit_text", "object": f"{obj}/c.o"},
                  {"name": "auto_fn_80200000_text", "object": f"{obj}/c.o"},  # renamed since: its name says
                  {"name": "auto_pformatter_text", "object": f"{obj}/c.o"},  # (dtk drops __)
                  {"name": "auto_mystery_text", "object": f"{obj}/c.o"}],  # (nothing says where it is)
        "modules": [{"name": "mod", "units": [{"name": "auto_fn_1_40_text", "object": f"{obj}/m.o"}]}],
    }), encoding="utf-8")
    assert _code_units(tmp_path, gid) == [
        (None, 0x80100000, 0x80100020, ".text"), (None, 0x80100020, 0x80100030, ".text"),
        (None, 0x80100030, 0x80100038, ".text"), (None, 0x80200000, 0x80200008, ".text"),
        (None, 0x80300000, 0x80300008, ".text"), ("mod", 0x40, 0x70, ".text")]


def test_code_units_and_file_ranges_include_renamed_text_sections(tmp_path):
    """#316: a GameCube program with multiple .text sections produces auto_..._text3 units alongside auto_..._text;
    both get source files and appear in file_ranges."""
    import json

    from decompnet.consoles.gc_wii.scratch import _code_units, file_ranges

    gid = "GABC01"
    (tmp_path / "build" / gid / "obj").mkdir(parents=True)
    (tmp_path / "build" / gid / "obj" / "init.o").write_bytes(_ppc_elf(".init", 0x10))
    (tmp_path / "build" / gid / "obj" / "text3.o").write_bytes(_ppc_elf(".text3", 0x40))
    (tmp_path / "build" / gid / "obj" / "text.o").write_bytes(_ppc_elf(".text", 0x20))
    (tmp_path / "build" / gid / "config.json").write_text(json.dumps({
        "units": [
            {"name": "auto_00_80003100_init", "object": f"build/{gid}/obj/init.o"},
            {"name": "auto_03_80005E40_text3", "object": f"build/{gid}/obj/text3.o"},
            {"name": "auto_05_80100000_text", "object": f"build/{gid}/obj/text.o"},
        ],
    }), encoding="utf-8")
    assert _code_units(tmp_path, gid) == [
        (None, 0x80005E40, 0x80005E80, ".text3"),
        (None, 0x80100000, 0x80100020, ".text"),
    ]

    (tmp_path / "config" / gid).mkdir(parents=True)
    (tmp_path / "config" / gid / "splits.txt").write_text(
        "Sections:\n\t.text3      type:code align:4\n\t.text       type:code align:4\n\n"
        "auto/text_80005E40.c:\n\t.text3      start:0x80005E40 end:0x80005E80\n\n"
        "auto/text_80100000.c:\n\t.text       start:0x80100000 end:0x80100020\n",
        encoding="utf-8",
    )
    assert file_ranges(tmp_path, gid, "src") == {
        "src/auto/text_80005E40.c": [(0x80005E40, 0x80005E80)],
        "src/auto/text_80100000.c": [(0x80100000, 0x80100020)],
    }


def test_the_entry_point_is_named_in_a_renamed_code_section(tmp_path):
    """#316: the entry point may sit in .init0 or .text3 once _unique_sections renamed a duplicate."""
    from decompnet.consoles.gc_wii.scratch import DOL_ENTRY_AT, _name_entry

    for section in (".init0", ".text3"):
        config = tmp_path / section / "config" / "GABC01"
        config.mkdir(parents=True)
        (config / "symbols.txt").write_text(f"fn_80003100 = {section}:0x80003100; // type:function size:0x10\n",
                                            encoding="utf-8")
        dol = bytearray(0x100)
        struct.pack_into(">I", dol, DOL_ENTRY_AT, 0x80003100)
        assert _name_entry(tmp_path / section, "GABC01", bytes(dol))
        assert (config / "symbols.txt").read_text(encoding="utf-8").startswith(f"__start = {section}:0x80003100;")


def _overlap_project(tmp_path, symbols: str) -> Path:
    config = tmp_path / "config" / "GABC01"
    config.mkdir(parents=True, exist_ok=True)
    (config / "splits.txt").write_text("Sections:\n\t.init       type:code align:4\n\textab       type:rodata align:4\n"
                                       "\textabindex  type:rodata align:4\n\t.text3      type:code align:4\n",
                                       encoding="utf-8")
    (config / "symbols.txt").write_text(symbols, encoding="utf-8")
    return config


TAIL = "Failed: While loading object 'main.dol'\n\nCaused by:\n    Overlapping functions 3:0x80057968-3:0x8005937C -> 3:0x80057970\n"


def test_overlap_hint_updates_an_existing_function_and_replaces_a_label(tmp_path):
    """The function at A gets its end at C (its size line updated in place, even when the old size starts with the new
    one: size:0x80 isn't size:0x8); a label at A is replaced by the function."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint

    config = _overlap_project(tmp_path, "fn_80057968 = .text3:0x80057968; // type:function size:0x80 scope:global\n")
    assert _overlap_hint(tmp_path, "GABC01", TAIL) == "0x80057968"
    assert (config / "symbols.txt").read_text(encoding="utf-8") == \
        "fn_80057968 = .text3:0x80057968; // type:function size:0x8 scope:global\n"
    config = _overlap_project(tmp_path, "lbl_80057968 = .text3:0x80057968; // type:label scope:local\n")
    assert _overlap_hint(tmp_path, "GABC01", TAIL) == "0x80057968"
    assert (config / "symbols.txt").read_text(encoding="utf-8") == \
        "fn_80057968 = .text3:0x80057968; // type:function size:0x8\n"


def _module_project(tmp_path, *modules: str):
    config = _overlap_project(tmp_path, "")
    blocks = ""
    for i, path in enumerate(modules):
        from decompnet.consoles.gc_wii.scratch import _module_file

        name = _module_file(path).split(".")[0] + (str(i) if i else "")
        (config / "rels" / name).mkdir(parents=True)
        (config / "rels" / name / "splits.txt").write_text(
            "Sections:\n\t.text       type:code align:4\n\t.rodata     type:rodata align:8\n", encoding="utf-8")
        blocks += (f"- object: {path}\n  hash: 0\n  symbols: config/GABC01/rels/{name}/symbols.txt\n"
                   f"  splits: config/GABC01/rels/{name}/splits.txt\n")
    (config / "config.yml").write_text(f"object_base: orig/GABC01\nobject: sys/main.dol\nmodules:\n{blocks}",
                                       encoding="utf-8")
    return config


# what dtk says of a module on a Wii game's disc (its REL in RELS.arc): the file's name, and in processing its module
LOADING = "Failed: While loading object 'd_a_bg.rel'\n\nCaused by:\n"
PROCESSING = "Failed: While processing object 'd_a_bg.rel' (module d_a_bg ID 3)\n\nCaused by:\n"
MODULE_OVERLAP = "    Overlapping functions 0:0x00000100-0:0x00000200 -> 0:0x00000140\n"


def test_a_modules_overlap_goes_in_its_own_symbols(tmp_path):
    """A REL module's overlap (its .text is its section 0, its addresses offsets in it) is said in the module's own
    symbols.txt, with its own section's name, never in the program's: dtk names the module's file, as it does on a
    real disc ("While loading object 'd_a_bg.rel'"), whatever path config.yml reads it from."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint

    for n, context in enumerate((LOADING, PROCESSING)):
        config = _module_project(tmp_path / str(n), "files/RELS.arc:rels/mmem/d_a_bg.rel")
        root = config.parent.parent
        assert _overlap_hint(root, "GABC01", context + MODULE_OVERLAP) == "0x00000100"
        assert (config / "rels" / "d_a_bg" / "symbols.txt").read_text(encoding="utf-8") == \
            "fn_00000100 = .text:0x00000100; // type:function size:0x40\n"
        assert (config / "symbols.txt").read_text(encoding="utf-8") == ""


def test_an_overlap_nothing_says_the_object_of_is_left_alone(tmp_path):
    """No hint goes where it can't belong: a module the config doesn't list, two modules of one file name, and a
    module's offset (or no context at all) said of the program: its addresses start at 0x80000000."""
    from decompnet.consoles.gc_wii.scratch import _overlap_hint

    config = _module_project(tmp_path / "a", "files/RELS.arc:rels/mmem/d_a_bg.rel")
    root = config.parent.parent
    assert _overlap_hint(root, "GABC01", LOADING.replace("d_a_bg", "d_a_xx") + MODULE_OVERLAP) is None
    assert _overlap_hint(root, "GABC01", "Caused by:\n" + MODULE_OVERLAP) is None
    assert _overlap_hint(root, "GABC01", "Failed: While loading object 'main.dol'\n" + MODULE_OVERLAP) is None
    config = _module_project(tmp_path / "b", "files/a/d_a_bg.rel", "files/b/d_a_bg.rel")
    assert _overlap_hint(config.parent.parent, "GABC01", LOADING + MODULE_OVERLAP) is None
    assert not list((config / "rels").rglob("symbols.txt"))


def test_a_modules_two_code_sections_get_files_of_their_own():
    """A module's .text and .text1 both start at offset 0: their source files are named apart; the program's .text
    keeps its usual name."""
    from decompnet.consoles.gc_wii.scratch import _source_name

    assert _source_name("m400Dll", ".text", 0) != _source_name("m400Dll", ".text1", 0)
    assert _source_name("m400Dll", ".text1", 0) == "auto/m400Dll/text1_00000000.c"
    assert _source_name(None, ".text", 0x80005E40) == "auto/text_80005E40.c"
    assert _source_name(None, ".text3", 0x80005E40) == "auto/text3_80005E40.c"


def test_project_tools_read_renamed_code_sections(tmp_path):
    """#316, past the import: an auto unit of .text3 counts as code no file covers, its extent is read from its own
    section, and a split moves only the functions of the section it divides."""
    from types import SimpleNamespace

    from decompnet.app.forkengine import ForkEngine

    rep = {"units": [{"name": "main/auto_03_80005E40_text3", "metadata": {"auto_generated": True},
                      "functions": [{"name": "fn_80005E40"}]},
                     {"name": "main/auto_04_80060000_rodata4", "metadata": {"auto_generated": True},
                      "functions": [{"name": "x"}]}]}
    assert ForkEngine._count_uncovered(rep) == {"stretches": 1, "functions": 1}
    obj = tmp_path / "text3.o"
    obj.write_bytes(_ppc_elf(".text3", 0x40, "fn_80005E40"))
    syms = {"fn_80005E40": (".text3", 0x80005E40, 0x40)}
    assert ForkEngine._text_extent(SimpleNamespace(target=obj), syms, ".text3") == (0x80005E40, 0x80005E80)
    assert ForkEngine._text_extent(SimpleNamespace(target=obj), syms) is None  # (no .text in it)
    rows = [{"meta": '{"symbol": "a"}'}, {"meta": '{"symbol": "b"}'}]
    both = {"a": (".text", 0x100, 4), "b": (".text1", 0x100, 4)}
    assert ForkEngine._going_symbols(rows, both, 0x100, 0x200, ".text1") == {"b"}


def test_split_file_is_told_which_code_section_an_offset_is_in():
    """A module's file can hold code of two sections at the same offsets (.text and .text1 both start at 0): an offset
    in both is refused until the agent says which (.text1:0x40); a symbol or a section's offset says it already."""
    from decompnet.app.forkengine import ForkEngine
    from decompnet.network import NetworkError

    sections = {".text": (0, 0x100), ".text1": (0, 0x80), ".data": (0, 0x20)}
    codes = [".text", ".text1"]
    syms = {"fn_3_40": (".text1", 0x40, 8), "lbl_3_10": (".data", 0x10, 4)}
    point = ForkEngine._split_point
    assert point("a.c", sections, codes, syms, ".text1:0x40") == (".text1", 0x40)
    assert point("a.c", sections, codes, syms, "fn_3_40") == (".text1", 0x40)
    assert point("a.c", sections, codes, syms, "0xC0") == (".text", 0xC0)  # only .text holds it
    assert point("a.c", sections, codes, syms, "lbl_3_10") is None  # not code: looked up as a function
    with pytest.raises(NetworkError, match="say which, as .text:0x40"):
        point("a.c", sections, codes, syms, "0x40")
    with pytest.raises(NetworkError, match="has no .data code"):
        point("a.c", sections, codes, syms, ".data:0x10")


def _module_sections(tmp_path, name: str, sections: str) -> Path:
    path = tmp_path / "config" / "GABC01" / "rels" / name / "splits.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Sections:\n" + sections, encoding="utf-8")
    (path.parent / "symbols.txt").write_text("", encoding="utf-8")
    return path


def test_a_modules_sections_named_alike_get_codewarriors_names(tmp_path):
    """dtk's own reading of a Wii game's module (d_a_obj_eff, in RELS.arc): its 4-byte .ctors, .dtors and .rodata all
    named .rodata, its .data .section5. Named as CodeWarrior names a module's sections by index, as the game's public
    decomp has them, before _unique_sections would make .rodata1 and .rodata2 of them (CodeWarrior's linker crashed on
    those: "internal linker error: File: 'ELF_gen.c' Line: 978")."""
    from decompnet.consoles.gc_wii.scratch import _standard_module_sections, _unique_sections

    path = _module_sections(tmp_path, "d_a_obj_eff", "\t.text       type:code align:4\n\t.rodata     type:rodata align:8\n"
                            "\t.rodata     type:rodata align:4\n\t.rodata     type:rodata align:8\n"
                            "\t.section5   type:data align:8\n")
    assert _standard_module_sections(tmp_path, "GABC01") == [
        "d_a_obj_eff .ctors", "d_a_obj_eff .dtors", "d_a_obj_eff .data"]
    assert path.read_text(encoding="utf-8") == (
        "Sections:\n\t.text       type:code align:4\n\t.ctors      type:rodata align:8\n"
        "\t.dtors      type:rodata align:4\n\t.rodata     type:rodata align:8\n\t.data       type:data align:8\n")
    assert not (path.parent / "symbols.txt").exists()  # (analysed again with the names)
    assert _unique_sections(tmp_path, "GABC01") == [] and _standard_module_sections(tmp_path, "GABC01") == []


def test_a_modules_unnamed_section_is_named_by_its_index(tmp_path):
    """A section dtk couldn't name (.section4: 16 bytes of constants) gets its index's name; where the list isn't in
    index order (a section left out before it), only the unnamed ones are named, by the index dtk gave them."""
    from decompnet.consoles.gc_wii.scratch import _standard_module_sections

    _module_sections(tmp_path, "nisDll", "\t.text       type:code align:4\n\t.ctors      type:rodata align:4\n"
                     "\t.dtors      type:rodata align:4\n\t.section4   type:data align:8\n")
    path = _module_sections(tmp_path, "gapDll", "\t.text       type:code align:4\n\t.rodata     type:rodata align:8\n"
                            "\t.rodata     type:rodata align:8\n\t.section5   type:data align:8\n\t.section4   type:data align:8\n")
    assert _standard_module_sections(tmp_path, "GABC01") == ["gapDll .data", "nisDll .rodata"]
    assert "\t.rodata     type:rodata align:8\n\t.rodata     type:rodata align:8\n\t.data" in path.read_text(encoding="utf-8")

def _rel_head(module_id: int) -> bytes:
    """The first bytes of a REL module (version 3, two sections), enough for is_rel."""
    head = bytearray(0x60)
    struct.pack_into(">IIIII", head, 0, module_id, 0, 0, 2, 0x40)
    struct.pack_into(">I", head, 0x1C, 3)
    return bytes(head)


def test_a_discs_compressed_modules_are_read_unpacked(tmp_path, monkeypatch):
    """A Wii game keeps its modules compressed with Nintendo's LZ (files/rels/d_profileNP.rel.LZ): the import reads
    them through dtk's :nlzss, which unpacks them (copied out under their file's name), names them without .rel.LZ,
    and keeps the unpacked module's sha1, which the build makes."""
    import hashlib

    from decompnet.consoles.gc_wii import scratch

    files = ["sys/main.dol", "files/rels/d_profileNP.rel.LZ", "files/rels/d_basesNP.rel.LZ", "files/Message/a.arc"]
    copied = []

    def copy(disc, inner, dest):
        dest.mkdir(parents=True, exist_ok=True)
        for k, path in enumerate(inner):
            copied.append(path)
            (dest / scratch._module_file(path)).write_bytes(_rel_head(k + 1))
    monkeypatch.setattr(scratch, "vfs_list", lambda disc: files)
    monkeypatch.setattr(scratch, "vfs_copy", copy)
    found = scratch.disc_modules(tmp_path / "game.rvz")
    assert copied == ["files/rels/d_profileNP.rel.LZ:nlzss", "files/rels/d_basesNP.rel.LZ:nlzss"]
    assert [(name, path, module) for name, path, _, module in found] == [
        ("d_profileNP", "files/rels/d_profileNP.rel.LZ:nlzss", 1), ("d_basesNP", "files/rels/d_basesNP.rel.LZ:nlzss", 2)]
    assert found[0][2] == hashlib.sha1(_rel_head(1)).hexdigest()


def test_a_compressed_modules_errors_are_its_own(tmp_path):
    """dtk names a compressed module by its file (d_profileNP.rel.LZ): an overlap goes in its own symbols.txt, and a
    module dtk can't analyse is left out by its config block."""
    from decompnet.consoles.gc_wii.scratch import _drop_module, _overlap_hint

    config = _module_project(tmp_path, "files/rels/d_profileNP.rel.LZ:nlzss")
    root = config.parent.parent
    tail = "Failed: While loading object 'd_profileNP.rel.LZ'\n\nCaused by:\n" + MODULE_OVERLAP
    assert _overlap_hint(root, "GABC01", tail) == "0x00000100"
    assert (config / "rels" / "d_profileNP" / "symbols.txt").is_file()
    tail = "Failed: While processing object 'd_profileNP.rel.LZ' (module d_profileNP ID 1)\n\nCaused by:\n    oops\n"
    assert _drop_module(root, "GABC01", tail) == ["d_profileNP"]
    assert "# - object: files/rels/d_profileNP.rel.LZ:nlzss" in (config / "config.yml").read_text(encoding="utf-8")


UNALIGNED = ("Failed: While processing object 'main.dol' (module ID 0)\n\nCaused by:\n"
             "    0: Failed to write build/RMGE01/asm/auto_07_8054EE20_data.s\n"
             "    1: Unaligned symbol entry @ 0x805668DE:\n"
             '       \t[ObjSymbol { name: "lbl_80566898", demangled_name: None, address: 96888, section: Some(0), size: 70 }]\n')


def test_a_relocation_dtk_found_in_strings_is_blocked(tmp_path, monkeypatch):
    """What dtk said of a Wii game's .data (its import stopped there): a word it took for an address at 0x805668DC
    runs across a string's start at 0x805668DE. The relocation is blocked in config.yml, as the game's public decomp
    blocks it (block_relocations: - source: .data:0x805668DC), once; a module's error, or an aligned one, isn't."""
    from decompnet.consoles.gc_wii import scratch

    config = tmp_path / "config" / "RMGE01"
    config.mkdir(parents=True)
    (config / "config.yml").write_text("object_base: orig/RMGE01\nobject: sys/main.dol\n", encoding="utf-8")
    (config / "splits.txt").write_text("Sections:\n\t.init       type:code align:4\n\t.data       type:data align:32\n",
                                       encoding="utf-8")
    monkeypatch.setattr(scratch, "_dtk_sections", lambda dol: [(".init", 0x80004000, 0x2000),
                                                               (".data", 0x8054EE20, 0x30000)])
    assert scratch._block_relocation(tmp_path, "RMGE01", b"", UNALIGNED) == ".data:0x805668DC"
    assert (config / "config.yml").read_text(encoding="utf-8").endswith(
        "block_relocations:\n- source: .data:0x805668DC\n")
    assert scratch._block_relocation(tmp_path, "RMGE01", b"", UNALIGNED) is None  # said once: no loop
    second = UNALIGNED.replace("0x805668DE", "0x80560002")
    assert scratch._block_relocation(tmp_path, "RMGE01", b"", second) == ".data:0x80560000"
    assert "block_relocations:\n- source: .data:0x80560000\n- source: .data:0x805668DC\n" in \
        (config / "config.yml").read_text(encoding="utf-8")
    assert scratch._block_relocation(tmp_path, "RMGE01", b"", UNALIGNED.replace("0x805668DE", "0x805668E0")) is None
    module = UNALIGNED.replace("(module ID 0)", "(module d_a_bg ID 3)")
    assert scratch._block_relocation(tmp_path, "RMGE01", b"", module) is None


def test_the_runtimes_table_entries_are_kept_by_the_link(tmp_path):
    """CodeWarrior's linker stripped the runtime's constructor and destructor table entries from a Wii game's split
    objects (nothing refers to them): its .ctors came out 0x20 short and its main.dol differed. Kept through
    config.yml's force_active (the linker script's FORCEACTIVE), it rebuilt byte for byte. Only the entries the
    program has, once, after a list the config has already."""
    from decompnet.consoles.gc_wii.scratch import _keep_runtime_entries

    config = tmp_path / "config" / "RMGE01"
    config.mkdir(parents=True)
    (config / "symbols.txt").write_text(
        "__init_cpp_exceptions_reference = .ctors:0x8052D280; // type:object size:0x4 scope:global\n"
        "_ctors = .ctors:0x8052D280; // type:label scope:global data:4byte\n"
        "__destroy_global_chain_reference = .dtors:0x8052DEE0; // type:object size:0x4 scope:global\n"
        "__fini_cpp_exceptions_reference = .dtors:0x8052DEE4; // type:object size:0x4 scope:global\n",
        encoding="utf-8")
    (config / "config.yml").write_text("object_base: orig/RMGE01\nobject: sys/main.dol\n", encoding="utf-8")
    assert _keep_runtime_entries(tmp_path, "RMGE01") == [
        "__init_cpp_exceptions_reference", "__fini_cpp_exceptions_reference", "__destroy_global_chain_reference"]
    assert (config / "config.yml").read_text(encoding="utf-8").endswith(
        "force_active:\n- __init_cpp_exceptions_reference\n- __fini_cpp_exceptions_reference\n"
        "- __destroy_global_chain_reference\n")
    assert _keep_runtime_entries(tmp_path, "RMGE01") == []  # said once: no loop

    (config / "symbols.txt").write_text(
        "__init_cpp_exceptions_reference = .ctors:0x80300000; // type:object size:0x4 scope:global\n", encoding="utf-8")
    (config / "config.yml").write_text("object: sys/main.dol\nforce_active:\n- _MetroTRK_Has_Framing\nmodules:\n"
                                       "- object: files/a.rel\n  hash: 0\n", encoding="utf-8")
    assert _keep_runtime_entries(tmp_path, "RMGE01") == ["__init_cpp_exceptions_reference"]
    assert "force_active:\n- _MetroTRK_Has_Framing\n- __init_cpp_exceptions_reference\nmodules:\n" in \
        (config / "config.yml").read_text(encoding="utf-8")


def test_a_files_exception_tables_are_its_sections():
    """A C++ file's extab and extabindex ranges (no dot in their names, as dtk writes them for a Wii game's code) are
    sections of the file like its .text, not attributes, and come back out in the file's order."""
    text = ("Sections:\n\textab       type:rodata align:32\n\textabindex  type:rodata align:32\n"
            "\t.text       type:code align:32\n\nauto/text_801BA0C4.c:\n\textab       start:0x80019FA8 end:0x80019FB0\n"
            "\textabindex  start:0x8003C798 end:0x8003C7A4\n\t.text       start:0x801BA0C4 end:0x801BA108\n")
    splits = dtksplits.Splits.parse(text)
    f = splits.files[0]
    assert f.sections == {"extab": (0x80019FA8, 0x80019FB0), "extabindex": (0x8003C798, 0x8003C7A4),
                          ".text": (0x801BA0C4, 0x801BA108)}
    assert f.attrs == []
    assert splits.render().rstrip("\n") == text.rstrip("\n")
