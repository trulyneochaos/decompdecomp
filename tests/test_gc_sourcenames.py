"""GameCube/Wii imports name the program's source files after the game's own, from the file names its asserts print
(consoles/gc_wii/sourcenames.py): a small program made here, with CodeWarrior's ways of passing a string's address."""

import struct

from decompnet.arch import ppc_fields
from decompnet.consoles.gc_wii import scratch, sourcenames
from decompnet.consoles.gc_wii.program import Program

TEXT, DATA, SDA = 0x80003000, 0x80100000, 0x80108000
BLR, BL = 0x4E800020, (18 << 26) | 8 | 1


def lis(d, value):
    return (15 << 26) | (d << 21) | (value >> 16)


def addi(d, a, imm):
    return (14 << 26) | (d << 21) | (a << 16) | (imm & 0xFFFF)


def ori(a, s, imm):
    return (24 << 26) | (s << 21) | (a << 16) | imm


STRINGS = {0x60: b"D:\\proj\\src\\Foo.cpp", 0x10: b"x/Qux.c", 0x20: b"Bar.c", 0x30: b"hello world",
           0x40: b"Twin.cpp", 0x50: b"twin.cpp"}
FUNCTIONS = [  # (address, words): each file's string's address built the ways CodeWarrior builds it
    (TEXT + 0x00, [lis(3, DATA), addi(3, 3, 0x60), BLR]),  # Foo.cpp (lis/addi)
    (TEXT + 0x0C, [BLR]),  # names nothing: between Foo's two functions, so Foo's
    (TEXT + 0x10, [lis(4, DATA), ori(4, 4, 0x60), BLR]),  # Foo.cpp again (lis/ori)
    (TEXT + 0x1C, [lis(5, DATA), addi(5, 5, 0x20), BLR]),  # Bar.c
    (TEXT + 0x28, [addi(3, 13, (DATA + 0x10 - SDA)), BLR]),  # x/Qux.c, through r13's small data
    (TEXT + 0x30, [lis(3, DATA), addi(3, 3, 0x30), BLR]),  # not a file's name
    (TEXT + 0x3C, [lis(3, DATA), BL, addi(3, 3, 0x20), BLR]),  # the call clobbered r3: not Bar's
]


def program(functions=FUNCTIONS, strings=STRINGS) -> Program:
    code = bytearray(0x100)
    for addr, words in functions:
        struct.pack_into(f">{len(words)}I", code, addr - TEXT, *words)
    data = bytearray(0x100)
    for at, text in strings.items():
        data[at:at + len(text) + 1] = text + b"\0"
    dol = bytes(0x100) + bytes(code) + bytes(data)
    return Program(dol, [(TEXT, 0x100, 0x100, True), (DATA, 0x100, 0x200, False)],
                   [(addr, 4 * len(words), f"fn_{addr:08X}") for addr, words in functions], sda=(SDA, 0))


def test_the_addresses_a_function_builds():
    words = [lis(3, 0x80100000), addi(3, 3, -0x10), lis(4, 0x80110000), ori(5, 4, 0x1234), addi(6, 13, 0x20),
             lis(7, 0x80120000), BL, addi(7, 7, 4), BLR]
    code = struct.pack(f">{len(words)}I", *words)
    assert ppc_fields.built_addresses(code, (SDA, 0)) == {0x800FFFF0, 0x80111234, SDA + 0x20}
    assert ppc_fields.built_addresses(code) == {0x800FFFF0, 0x80111234}  # (r13's base unknown)


def test_a_file_is_named_by_the_functions_that_print_its_name():
    files = {f.name: f for f in sourcenames.named_files(program())}
    assert set(files) == {"Foo.cpp", "Bar.c", "Qux.c"}
    assert (files["Foo.cpp"].start, files["Foo.cpp"].end) == (TEXT, TEXT + 0x1C)
    assert files["Foo.cpp"].source == "game/Foo.c" and files["Qux.c"].source == "game/Qux.c"
    assert files["Bar.c"].functions == [TEXT + 0x1C]


STARTS = [addr for addr, _ in FUNCTIONS]


def test_a_named_file_is_cut_out_of_the_stretches_of_code_its_in():
    """decomp-toolkit's stretches hold several files: each named one becomes a piece of its own, up to the next
    function (Qux's padding is its), and the rest keeps its stand-in."""
    files = sourcenames.named_files(program())
    module = ("mod", 0x0, 0x100, ".text")
    assert sourcenames.pieces([(None, TEXT, TEXT + 0x48, ".text"), module], files, STARTS) == [
        (None, TEXT, TEXT + 0x1C, ".text", "game/Foo.c"), (None, TEXT + 0x1C, TEXT + 0x28, ".text", "game/Bar.c"),
        (None, TEXT + 0x28, TEXT + 0x30, ".text", "game/Qux.c"), (None, TEXT + 0x30, TEXT + 0x48, ".text", None),
        (*module, None)]
    # a file over two stretches that follow one another is one piece
    units = [(None, TEXT, TEXT + 0x0C, ".text"), (None, TEXT + 0x0C, TEXT + 0x20, ".text"),
             (None, TEXT + 0x20, TEXT + 0x48, ".text")]
    assert [p[1:] for p in sourcenames.pieces(units, files, STARTS)] == [
        (TEXT, TEXT + 0x1C, ".text", "game/Foo.c"), (TEXT + 0x1C, TEXT + 0x28, ".text", "game/Bar.c"),
        (TEXT + 0x28, TEXT + 0x30, ".text", "game/Qux.c"), (TEXT + 0x30, TEXT + 0x48, ".text", None)]
    # not over a gap (code decomp-toolkit split out already, between them): Foo keeps its stand-ins
    gap = [(None, TEXT, TEXT + 0x0C, ".text"), (None, TEXT + 0x10, TEXT + 0x48, ".text")]
    assert [p[1:] for p in sourcenames.pieces(gap, files, STARTS)] == [
        (TEXT, TEXT + 0x0C, ".text", None), (TEXT + 0x10, TEXT + 0x1C, ".text", None),
        (TEXT + 0x1C, TEXT + 0x28, ".text", "game/Bar.c"), (TEXT + 0x28, TEXT + 0x30, ".text", "game/Qux.c"),
        (TEXT + 0x30, TEXT + 0x48, ".text", None)]


def test_files_that_share_a_function_or_differ_only_in_case_arent_split_wrongly():
    functions = [
        (TEXT + 0x00, [lis(3, DATA), addi(3, 3, 0x60), lis(4, DATA), addi(4, 4, 0x20), BLR]),  # Foo and Bar
        (TEXT + 0x14, [lis(3, DATA), addi(3, 3, 0x40), BLR]),  # Twin.cpp
        (TEXT + 0x20, [lis(3, DATA), addi(3, 3, 0x50), BLR]),  # twin.cpp
    ]
    files = sourcenames.named_files(program(functions))
    assert [p[1:] for p in sourcenames.pieces([(None, TEXT, TEXT + 0x2C, ".text")], files, [a for a, _ in functions])] \
        == [(TEXT, TEXT + 0x14, ".text", None), (TEXT + 0x14, TEXT + 0x20, ".text", "game/Twin.c"),
            (TEXT + 0x20, TEXT + 0x2C, ".text", None)]


def test_the_import_writes_a_named_file_in_place_of_its_stand_ins(tmp_path):
    (tmp_path / "config" / "GAME01" / "rels" / "mod").mkdir(parents=True)
    cut = [(None, TEXT, TEXT + 0x1C, ".text", "game/Foo.c"), (None, TEXT + 0x1C, TEXT + 0x28, ".text", None),
           ("mod", 0x0, 0x100, ".text", None)]
    splits = {None: "Sections:\n\t.text type:code\n", "mod": "Sections:\n\t.text type:code\n"}
    assert scratch._write_sources(tmp_path, "GAME01", cut, splits) == [
        "game/Foo.c", "auto/text_8000301C.c", "auto/mod/text_00000000.c"]
    text = (tmp_path / "config" / "GAME01" / "splits.txt").read_text(encoding="utf-8")
    assert text.startswith(splits[None])
    assert "game/Foo.c:\n\t.text       start:0x80003000 end:0x8000301C\n" in text
    assert "auto/text_8000301C.c:\n\t.text       start:0x8000301C end:0x80003028\n" in text
    assert "game's Foo source file" in (tmp_path / "src" / "game" / "Foo.c").read_text(encoding="utf-8")
    assert "auto/mod/text_00000000.c:" in (tmp_path / "config" / "GAME01" / "rels" / "mod" / "splits.txt").read_text(
        encoding="utf-8")
