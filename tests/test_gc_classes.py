"""GameCube and Wii C++ classes and struct layouts, read from the game's main program (consoles/gc_wii/program.py,
arch/ppc_fields.py): a small program made here, CodeWarrior's shapes in it (a constructor storing its vtable at
this+0x10, not at 0; the vtable's two header words; RTTI naming the class), read through the console as get_class
and guess_struct read it."""

import json
import struct
from pathlib import Path

from decompnet import arch, classes, consoles, structs
from decompnet.arch import ppc, ppc_fields
from decompnet.forks.project import ForkProject

CODE, DATA = 0x80003100, 0x80100000
CTOR = [0x9421FFF0,  # stwu r1, -0x10(r1)
        0x7C7F1B78,  # mr r31, r3
        0x3C808010,  # lis r4, 0x8010
        0x38040000,  # addi r0, r4, 0: the vtable's address
        0x901F0010,  # stw r0, 0x10(r31): the vtable pointer, at +0x10
        0x38000005,  # li r0, 5
        0x901F0004,  # stw r0, 4(r31)
        0x38210010,  # addi r1, r1, 0x10
        0x4E800020]  # blr
GET_F = [0xC0230008, 0x4E800020]  # lfs f1, 8(r3); blr
GET_H = [0xA063000C, 0x4E800020]  # lhz r3, 0xC(r3); blr
USER = [0x806D8000,  # lwz r3, -0x8000(r13): a global in small data
        0xA8630006,  # lha r3, 6(r3)
        0x4E800020]
FUNCTIONS = {CODE: CTOR, CODE + 0x100: GET_F, CODE + 0x200: GET_H, CODE + 0x300: USER}
INIT = [0x3DA08010,  # lis r13, 0x8010
        0x61AD8400]  # ori r13, r13, 0x8400: _SDA_BASE_


def _dol() -> bytes:
    text = bytearray(0x400)
    for addr, words in FUNCTIONS.items():
        text[addr - CODE:addr - CODE + 4 * len(words)] = struct.pack(f">{len(words)}I", *words)
    text[0x3F0:0x3F8] = struct.pack(">2I", *INIT)
    data = bytearray(0x800)
    data[0:16] = struct.pack(">4I", DATA + 0x100, 0, CODE + 0x100, CODE + 0x200)  # the vtable
    data[0x100:0x108] = struct.pack(">2I", DATA + 0x200, 0)  # its type information
    data[0x200:0x204] = b"Foo\0"
    header = bytearray(0x100)
    struct.pack_into(">I", header, 0, 0x100)
    struct.pack_into(">I", header, 0x48, CODE)
    struct.pack_into(">I", header, 0x90, len(text))
    struct.pack_into(">I", header, 7 * 4, 0x100 + len(text))
    struct.pack_into(">I", header, 0x48 + 7 * 4, DATA)
    struct.pack_into(">I", header, 0x90 + 7 * 4, len(data))
    struct.pack_into(">I", header, 0xE0, CODE)
    return bytes(header + text + data)


def _project(tmp_path: Path) -> ForkProject:
    (tmp_path / "orig" / "GTEST01" / "sys").mkdir(parents=True)
    (tmp_path / "orig" / "GTEST01" / "sys" / "main.dol").write_bytes(_dol())
    config = tmp_path / "config" / "GTEST01"
    config.mkdir(parents=True)
    (config / "symbols.txt").write_text("".join(
        f"fn_{a:08X} = .text:0x{a:08X}; // type:function size:0x{4 * len(w):X} scope:global\n"
        for a, w in FUNCTIONS.items()) + f"lbl_{DATA:08X} = .data:0x{DATA:08X}; // type:object size:0x10\n"
        f"gThing = .sdata:0x{DATA + 0x400:08X}; // type:object size:0x4\n", encoding="utf-8")
    (tmp_path / ".decomp.wtf.json").write_text(json.dumps({"created": "from scratch", "version": "GTEST01"}))
    return ForkProject(tmp_path, "gc")


def test_powerpc_reads_classes_and_structs():
    console = consoles.get("gc")
    assert console.reads_classes and console.reads_structs
    assert arch.get("ppc").method_draft is not None


def test_a_class_from_its_constructor_named_by_rtti(tmp_path):
    found = consoles.get("gc").classes(_project(tmp_path))
    cls = found.by_vtable[DATA]
    assert found.names[DATA] == "Foo" and "run-time type information" in found.found_from
    assert cls.vptr == 0x10 and cls.header == 8
    assert cls.slots == [CODE + 0x100, CODE + 0x200] and CODE in cls.ctors
    assert {o: f.ctype() for o, f in cls.fields.items()} == {4: "u32", 8: "float", 0xC: "u16"}
    assert found.symbols["fn_80003200"] == CODE + 0x100
    text = classes.describe(cls, found, lambda a: found.labels.get(a, hex(a)))
    assert "class Foo" in text and "+0x10: vtable pointer" in text


def test_struct_layouts_through_small_data(tmp_path):
    found = consoles.get("gc").structs(_project(tmp_path))
    user = found.symbols["fn_80003400"]
    pointed = found.type_of((structs.GLOBAL, DATA + 0x400), [0])
    assert pointed is not None
    assert [(f.offset, f.ctype()) for f in found.layout(pointed).fields] == [(6, "s16")]
    this = found.type_of((structs.ARGUMENT, CODE, 0))
    assert {f.offset for f in found.layout(this).fields} >= {4, 0x10}
    assert user == CODE + 0x300


def test_sda_bases_from_start_up_code():
    assert ppc_fields.sda_bases(struct.pack(">4I", 0x60000000, *INIT, 0x4E800020), 0) == (0x80108400, 0)


def test_a_method_draft_takes_this_from_r3():
    draft = "/* m2c */\ns32 fn_80003200(void *arg0, s32 arg1) {\n    return arg0->unk8 + arg1;\n}\n"
    made = ppc.method_draft(draft, "fn_80003200", "Foo", "fn_80003200", "virtual function 0", "the vtables")
    assert "s32 Foo::fn_80003200(s32 arg1) {" in made and "this->unk8" in made
    assert ppc.method_draft(draft.replace("void *arg0", "s32 arg0"), "fn_80003200", "Foo", "x", "r", "w") is None
