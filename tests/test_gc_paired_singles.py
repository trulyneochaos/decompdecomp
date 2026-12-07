"""Paired singles in GameCube and Wii briefs: CodeWarrior's own float register saves are plain C, ps_add/sub/mul/div
come from C on its __vec2x32float__ pair type, and the rest was written in assembly (a Wii game's agents spent
thousands of attempts on it in C). The brief says which, and the guide says how
(consoles/gc_wii/guides/paired-singles.md)."""

from decompnet import arch
from decompnet.app.tools import guide_text

SAVES = ["stwu r1, -0x30(r1)", "stfd f31, 0x20(r1)", "psq_st f31, 0x28(r1), 0, qr0", "bl fn_80012340",
         "psq_l f31, 0x28(r1), 0, qr0", "lfd f31, 0x20(r1)", "blr"]
FROM_C = ["psq_lx f1, r0, r3, 0, qr0", "psq_l f0, 0x8(r4), 0, qr0", "ps_add f0, f1, f0", "ps_div f2, f1, f0",
          "ps_merge00 f1, f1, f1", "psq_stx f0, r0, r5, 0, qr0", "blr"]
BY_HAND = ["psq_l f0, 0x0(r4), 0, qr0", "ps_muls0 f0, f0, f1", "ps_merge10 f1, f0, f0", "psq_st f1, 0x0(r3), 0, qr0",
           "blr"]


def test_the_brief_tells_the_three_kinds_apart():
    note = arch.get("ppc").asm_note
    assert "plain C" in note(SAVES) and "asm" not in note(SAVES)
    assert "__vec2x32float__" in note(FROM_C) and "asm" not in note(FROM_C)
    assert 'guide("paired-singles")' in note(BY_HAND) and "#else" in note(BY_HAND) and "asm" in note(BY_HAND)
    # one instruction only assembly writes decides, wherever it is; so does a pair loaded at offset 0
    assert "no C makes" in note([*SAVES, *FROM_C, "ps_madd f0, f1, f2, f3"])
    assert "no C makes" in note(["psq_l f2, 0x0(r5), 0, qr0", "ps_add f2, f2, f2"])
    assert "no C makes" not in note(["8: psq_l f2, 0x8(r5), 1, qr0"])  # (an address before it; offset 8)
    assert note(["lwz r3, 0x4(r3)", "blr"]) is None
    assert arch.get("mips").asm_note is None


def test_agents_read_how_to_write_each_kind_and_keep_a_c_version_for_ports():
    text = guide_text("paired-singles", "wii")
    assert "nofralloc" in text and "asm {" in text and "__vec2x32float__" in text
    assert "#ifdef __MWERKS__" in text and "#else" in text and "__psq_l" in text
    mwcc = guide_text("mwcc", "wii")
    assert "paired-singles" in mwcc and "__vec2x32float__" in mwcc
    assert "paired-singles" in guide_text("")  # listed with the other guides
