"""GameCube and Wii functions as dtk's config says them, changed where agents agree or a newer analysis finds more:
a function's end (report_boundary), two functions that are one (join_functions), and the pieces dtk's analysis cut
off (arch/ppc.py's piece rule), joined back to their function. The demo-based checks of the whole path (the rebuild
that stands behind each change) are in test_gc_features.py."""

import struct
from pathlib import Path

import pytest

from decompnet.arch import ppc
from decompnet.consoles.gc_wii import recover
from decompnet.forks.project import ForkError

STWU, MFLR, STW_R0, STW_R31 = 0x9421FFF0, 0x7C0802A6, 0x90010014, 0x93E1000C
MR_R31_R3, LWZ_R3_R31, LI_R3_0, BLR = 0x7C7F1B78, 0x807F0000, 0x38600000, 0x4E800020
LWZ_R0, MTLR, ADDI_R1, BEQ, NOP = 0x80010014, 0x7C0803A6, 0x38210010, 0x41820008, 0x60000000
LWZ_R31_FRAME = 0x83E1000C


def code(*words: int) -> bytes:
    return struct.pack(f">{len(words)}I", *words)


def test_a_function_is_no_piece():
    assert ppc.piece(code(STWU, MFLR, STW_R0, STW_R31, MR_R31_R3, LWZ_R3_R31, BLR)) is None
    assert ppc.piece(code(LI_R3_0, BLR)) is None  # a leaf


def _x(op: int, d: int, a: int, b: int, xo: int) -> int:
    return op << 26 | d << 21 | a << 16 | b << 11 | xo << 1


def test_an_aligned_frame_and_the_os_context_code_are_no_pieces():
    """What a Wii game's decomp names as functions and an earlier rule took for pieces: a prologue that aligns its
    frame saves through a copy of r1 (mr r12, r1); OSSaveContext's stmw and OSLoadContext's mtlr are a context's."""
    aligned = code(0x542B06FE,  # clrlwi r11, r1, 27
                   _x(31, 1, 12, 1, 444),  # mr r12, r1
                   0x216BFFA0,  # subfic r11, r11, -0x60
                   _x(31, 1, 1, 11, 183),  # stwux r1, r1, r11
                   MFLR, 0x900C0004,  # stw r0, 4(r12)
                   0x93ECFFFC,  # stw r31, -4(r12)
                   _x(31, 7, 31, 7, 444), BLR)  # mr r31, r7
    assert ppc.piece(aligned) is None
    assert ppc.piece(code(47 << 26 | 13 << 21 | 3 << 16 | 0x34, BLR)) is None  # stmw r13, 0x34(r3)
    assert ppc.piece(code(0x80030084, MTLR, BLR)) is None  # lwz r0, 0x84(r3); mtlr r0


@pytest.mark.parametrize("words,said", [
    ((LWZ_R0, MTLR, ADDI_R1, BLR), "link register"),  # an epilogue
    ((LWZ_R3_R31, BLR), "r31"),  # a register only the function before set
    ((BEQ, LI_R3_0, BLR), "conditional branch"),
    ((ADDI_R1, BLR), "frees a stack frame"),
    ((LWZ_R31_FRAME, BLR), "restores r31"),
])
def test_pieces_say_why(words, said):
    assert said in ppc.piece(code(*words))


SYMBOLS = """\
fn_80003100 = .text:0x80003100; // type:function size:0x1C scope:global
fn_8000311C = .text:0x8000311C; // type:function size:0x10 scope:global
fn_8000312C = .text:0x8000312C; // type:function size:0x14 scope:global
fn_80003140 = .text:0x80003140; // type:function size:0x8 scope:global
lbl_80100000 = .data:0x80100000; // type:object size:0x4 scope:global
"""
SPLITS = """\
Sections:
\t.text       type:code align:4
\t.data       type:data align:8

auto/text_80003100.c:
\t.text       start:0x80003100 end:0x80003140

auto/text_80003140.c:
\t.text       start:0x80003140 end:0x80003148
"""
# the program's bytes at 0x80003100: a function, its epilogue dtk cut off, a leaf, and a leaf in the next file
PROGRAM = {0x80003100: code(STWU, MFLR, STW_R0, STW_R31, MR_R31_R3, LWZ_R3_R31, NOP),
           0x8000311C: code(LWZ_R0, MTLR, ADDI_R1, BLR),
           0x8000312C: code(LI_R3_0, BLR, NOP, NOP, NOP),
           0x80003140: code(LI_R3_0, BLR)}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    config = tmp_path / "config" / "GTEST01"
    config.mkdir(parents=True)
    (config / "symbols.txt").write_text(SYMBOLS, encoding="utf-8")
    (config / "splits.txt").write_text(SPLITS, encoding="utf-8")
    return tmp_path


def read(module: str, addr: int, size: int) -> bytes:
    for start, data in PROGRAM.items():
        if start <= addr and addr + size <= start + len(data):
            return data[addr - start:addr - start + size]
    return b""


def lines(root: Path) -> list[str]:
    return (root / "config" / "GTEST01" / "symbols.txt").read_text(encoding="utf-8").splitlines()


def test_extent_and_cut(project):
    assert recover.function_extent(project, "GTEST01", "fn_8000312C") == (0x8000312C, 0x14)
    said = recover.cut_function(project, "GTEST01", "fn_8000312C", 0x80003130, code=read("", 0x80003130, 0x10))
    assert "a function of its own" in said
    assert recover.function_extent(project, "GTEST01", "fn_8000312C") == (0x8000312C, 0x4)
    assert recover.function_extent(project, "GTEST01", "fn_80003130") == (0x80003130, 0x10)


def test_a_cut_refuses_padding_matched_and_misaligned(project):
    with pytest.raises(ForkError, match="padding"):
        recover.cut_function(project, "GTEST01", "fn_8000312C", 0x80003134, code=code(NOP, NOP, NOP))
    with pytest.raises(ForkError, match="matched"):
        recover.cut_function(project, "GTEST01", "fn_8000312C", 0x80003134, keep={"fn_8000312C"})
    with pytest.raises(ForkError, match="instructions"):
        recover.cut_function(project, "GTEST01", "fn_8000312C", 0x80003136)
    assert lines(project) == SYMBOLS.splitlines()


def test_a_cut_off_tail_that_isnt_code_is_set_aside(project):
    import json

    said = recover.cut_function(project, "GTEST01", "fn_80003100", 0x80003110, why="a float table",
                                code=b"\xff\xff\xff\xff" * 3)
    assert "set aside" in said
    aside = json.loads((project / "config" / "GTEST01" / "set_aside.json").read_text(encoding="utf-8"))
    assert "a float table" in aside["fn_80003110"]


def test_join(project):
    said = recover.join_functions(project, "GTEST01", "fn_8000311C", "fn_80003100")
    assert "fn_8000311C" in said
    assert recover.function_extent(project, "GTEST01", "fn_80003100") == (0x80003100, 0x2C)
    assert recover.function_extent(project, "GTEST01", "fn_8000311C") is None
    with pytest.raises(ForkError, match="source files"):
        recover.join_functions(project, "GTEST01", "fn_8000312C", "fn_80003140")
    with pytest.raises(ForkError, match="matched"):
        recover.join_functions(project, "GTEST01", "fn_80003100", "fn_8000312C", keep={"fn_8000312C"})


def test_pieces_are_joined_to_their_function(project):
    joined = recover.merge_pieces(project, "GTEST01", read, log=lambda *_: None)
    assert joined == {"fn_80003100": ["fn_8000311C"]}
    assert recover.function_extent(project, "GTEST01", "fn_80003100") == (0x80003100, 0x2C)
    assert recover.function_extent(project, "GTEST01", "fn_8000312C") == (0x8000312C, 0x14)  # a leaf: its own
    assert recover.merge_pieces(project, "GTEST01", read, log=lambda *_: None) == {}  # once


def test_no_piece_joins_a_matched_function(project):
    assert recover.merge_pieces(project, "GTEST01", read, keep={"fn_80003100"}, log=lambda *_: None) == {}


def test_crlf_symbols_stay_crlf(project):
    path = project / "config" / "GTEST01" / "symbols.txt"
    path.write_bytes(SYMBOLS.replace("\n", "\r\n").encode())
    recover.join_functions(project, "GTEST01", "fn_80003100", "fn_8000311C")
    assert b"\r\n" in path.read_bytes() and b"\n\n" not in path.read_bytes().replace(b"\r\n", b"")
