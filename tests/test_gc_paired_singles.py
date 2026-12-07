"""Paired singles in GameCube and Wii briefs: CodeWarrior's own float register saves are plain C, any other ps_*/psq_*
was written in assembly (a Wii game's agents spent thousands of attempts on it in C). The brief says which, and the
guide says how (consoles/gc_wii/guides/paired-singles.md)."""

from decompnet import arch
from decompnet.app.tools import guide_text

SAVES = ["stwu r1, -0x30(r1)", "stfd f31, 0x20(r1)", "psq_st f31, 0x28(r1), 0, qr0", "bl fn_80012340",
         "psq_l f31, 0x28(r1), 0, qr0", "lfd f31, 0x20(r1)", "blr"]
MATH = ["psq_l f0, 0x0(r4), 0, qr0", "ps_muls0 f0, f0, f1", "ps_merge10 f1, f0, f0", "psq_st f1, 0x0(r3), 0, qr0",
        "blr"]


def test_the_brief_tells_register_saves_from_paired_single_math():
    note = arch.get("ppc").asm_note
    assert "plain C" in note(SAVES) and "asm" not in note(SAVES)
    assert 'guide("paired-singles")' in note(MATH) and "#else" in note(MATH)
    assert 'guide("paired-singles")' in note([*SAVES, "ps_add f0, f1, f2"])  # math anywhere decides
    assert note(["lwz r3, 0x4(r3)", "blr"]) is None
    assert 'guide("paired-singles")' in note(["8: psq_l f2, 0x8(r5), 1, qr0"])  # (an address before it)
    assert arch.get("mips").asm_note is None


def test_agents_read_how_to_write_it_and_keep_a_c_version_for_ports():
    text = guide_text("paired-singles", "wii")
    assert "nofralloc" in text and "asm {" in text and "#ifdef __MWERKS__" in text and "#else" in text
    assert "paired-singles" in guide_text("mwcc", "wii")
    assert "paired-singles" in guide_text("")  # listed with the other guides
