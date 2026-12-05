"""CodeWarrior's flags that change the code a GameCube or Wii source file compiles to, for search_flags: a file's own
flags are its Object(...)'s extra_cflags in configure.py (dtk-template adds them after the project's cflags, and
CodeWarrior takes the last of one option), so a flag here overrides the project's for that file alone.

The catalogue is every flag search_flags may set: an agent's named flags are checked against it exactly, so nothing
that names a file, a path or another program reaches the compiler's command line. Each was compiled with GC 1.0, 1.3.2,
2.6, 3.0a5 and Wii 1.0, 1.7 through wibo; -ipa is 3.0's and the Wii's only.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from ...network import NetworkError


@dataclass(frozen=True)
class Group:
    name: str  # what agents read: "inlining"
    flags: tuple[str, ...]  # its choices, the sweep's order
    since: tuple[str, ...] = ()  # the CodeWarrior versions (prefixes) that take it; () every one

    def takes(self, compiler: str) -> bool:
        return not self.since or compiler.startswith(self.since)


# the sweep's order: what most often decides a near miss on CodeWarrior first (inlining, the optimisation level and
# its size/speed choice, multiply-adds, lmw/stmw prologues), what changes a whole file's data last
CATALOGUE = (
    Group("inlining", ("-inline auto", "-inline deferred", "-inline off", "-inline noauto", "-inline all")),
    Group("optimisation", ("-O4,p", "-O4,s", "-O3", "-O2", "-O1", "-O0")),
    Group("floating-point contraction (fmadd)", ("-fp_contract on", "-fp_contract off")),
    Group("lmw/stmw in prologues", ("-use_lmw_stmw on", "-use_lmw_stmw off")),
    Group("instruction scheduling", ("-schedule on", "-schedule off")),
    Group("peephole", ("-opt peephole", "-opt nopeephole")),
    Group("small data", ("-sdata 8", "-sdata 0", "-sdata 4")),
    Group("small constant data", ("-sdata2 8", "-sdata2 0", "-sdata2 4")),
    Group("char signedness", ("-char signed", "-char unsigned")),
    Group("enum size", ("-enum int", "-enum min")),
    Group("string pooling", ("-str reuse", "-str noreuse")),
    Group("C++ exceptions", ("-Cpp_exceptions off", "-Cpp_exceptions on")),
    Group("RTTI", ("-RTTI off", "-RTTI on")),
    Group("interprocedural analysis", ("-ipa file", "-ipa function"), since=("GC/3", "Wii/")),
)
_BY_FLAG = {flag: g for g in CATALOGUE for flag in g.flags}
_TOKEN = re.compile(r"-\S+(?:\s+(?!-)\S+)?")  # an option with its argument ("-inline deferred", "-O4,s")


def group(flag: str) -> Group | None:
    return _BY_FLAG.get(" ".join(flag.split()))


def allowed_text(compiler: str) -> str:
    return "; ".join(f"{g.name}: {', '.join(g.flags)}" for g in CATALOGUE if g.takes(compiler))


def parse(text: str, compiler: str) -> list[str]:
    """The flags an agent named (`flags="-inline deferred -O4,s"`), each one of the catalogue's for the file's
    compiler, at most one of a group. Raises NetworkError saying what's allowed."""
    if not isinstance(text, str) or not text.strip():
        raise NetworkError('flags: name one or more CodeWarrior flags, e.g. flags="-inline deferred -O4,s"')
    out: list[str] = []
    groups: dict[str, str] = {}
    rest = _TOKEN.sub(" ", text).strip()
    if rest:
        raise NetworkError(f"{rest!r} isn't a flag search_flags may try. Allowed, by group: {allowed_text(compiler)}")
    for token in _TOKEN.findall(text):
        flag = " ".join(token.split())
        g = group(flag)
        if g is None or not g.takes(compiler):
            why = "isn't a flag search_flags may try" if g is None else f"isn't taken by CodeWarrior {compiler}"
            raise NetworkError(f"{flag!r} {why}. Allowed, by group: {allowed_text(compiler)}")
        if g.name in groups and groups[g.name] != flag:
            raise NetworkError(f"{groups[g.name]} and {flag} are one choice ({g.name}): name one of them")
        groups[g.name] = flag
        if flag not in out:
            out.append(flag)
    return out


def with_flag(flags: list[str], flag: str) -> list[str]:
    """`flags` with `flag` set: the others of its group gone, it last (CodeWarrior takes the last)."""
    g = group(flag)
    return [f for f in flags if group(f) is not g] + [flag]


def effective(flags: list[str], g: Group) -> str | None:
    """The choice of a group the flags make: the last of it."""
    return next((f for f in reversed([" ".join(x.split()) for x in flags]) if f in g.flags), None)


def variants(own: list[str], base: list[str], compiler: str, named: list[str] = ()) -> list[list[str]]:
    """A file's flags (first) and the variants search_flags tries. Named flags: all of them together, then each alone
    when there are several. Otherwise the sweep: each group in the catalogue's order, the file's choice of it taken
    away (the project's then), and each other choice set instead, but what the project's flags (`base`) and the
    file's give already. One change at a time: agents name combinations."""
    out = [list(own)]

    def add(new: list[str]) -> None:
        if new not in out:
            out.append(new)
    if named:
        together = list(own)
        for flag in named:
            together = with_flag(together, flag)
        add(together)
        if len(named) > 1:
            for flag in named:
                add(with_flag(list(own), flag))
        return out
    for g in CATALOGUE:
        if not g.takes(compiler):
            continue
        mine = effective(own, g)
        if mine is not None:
            add([f for f in own if group(f) is not g])
        now = effective(base + own, g)
        for flag in g.flags:
            if flag != now:
                add(with_flag(list(own), flag))
    return out


_BASE = re.compile(r"^cflags_base\s*=\s*\[(.*?)^\]", re.S | re.M)
_PLAIN = re.compile(r"""(?<![\w])("[^"\\\n]*"|'[^'\\\n]*')""")  # a string that isn't an f-string's


def base_flags(configure: str) -> list[str]:
    """The project's own cflags: configure.py's cflags_base, its plain strings (an f-string names a path)."""
    m = _BASE.search(configure)
    if not m:
        return []
    body = re.sub(r"#[^\n]*", "", m.group(1))
    return [ast.literal_eval(s) for s in _PLAIN.findall(body)]
