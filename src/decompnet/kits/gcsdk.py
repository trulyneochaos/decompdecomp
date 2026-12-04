"""Nintendo's GameCube and Wii SDK, the user's own copy: the libraries every game of theirs linked, which find the
SDK's code in a game (consoles/gc_wii/sdklib.py). Nothing is downloaded: the SDK is proprietary, so the user points
Setup at the folder of their copy (the one holding include/ and libs/ or lib/), and decompdecomp reads its archives
where they are, never copying or bundling them.

Only the libraries are used: the CodeWarrior compilers the projects build with come from the mwcc pack (toolchains),
which the community's archive pins. A copy's headers are not read either (the project brings its own).
"""

from __future__ import annotations

from pathlib import Path

from . import Kit

LIB_DIRS = ("libs", "lib", "Lib", "LIBS", "LIB")
ARCHIVES = (".a", ".lib")  # CodeWarrior's libraries for these consoles are ar archives of ELF objects
OBJECTS = (".o",)


class GcSdk(Kit):
    id = "gcsdk"
    name = "Nintendo GameCube/Wii SDK (your own copy)"
    platform = "GameCube / Wii"
    description = ("The libraries GameCube and Wii games linked (OS, GX, DVD, MSL, Runtime...). Give the folder of "
                   "your own copy (the one holding include/ and libs/): their code is found in your game, named and "
                   "set aside. Nothing is downloaded or copied.")
    files = ("include",)
    places = ("Wii", "GameCube", "wii", "gamecube", "Dolphin", "dolphin", "rvl_sdk", "RVL")

    def locate(self, folder: Path) -> Path | None:
        """The copy's folder: `folder` or one of `places` inside it, holding include/ and at least one library."""
        for base in (folder, *(folder / p for p in self.places)):
            try:
                if (base / "include").is_dir() and self.libraries(base):
                    return base.resolve()
            except OSError:
                continue
        return None

    def libraries(self, folder: Path) -> list[Path]:
        """The archives of the copy's libraries (its loose objects where it keeps no archives), under libs/ or lib/."""
        found: list[Path] = []
        for name in LIB_DIRS:
            base = folder / name
            if not base.is_dir():
                continue
            for pattern in ("*.a", "*.lib"):
                found += [p for p in base.rglob(pattern) if p.is_file()]
        if not found:  # a copy that keeps its objects loose
            for name in LIB_DIRS:
                base = folder / name
                if base.is_dir():
                    found += [p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in OBJECTS]
        try:  # a copy whose archives sit beside include/
            found += [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ARCHIVES]
        except OSError:
            pass
        return sorted(set(found))


GCSDK = GcSdk()
