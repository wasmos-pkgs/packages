#!/usr/bin/env python3
"""Stage pure-Python Meson 1.12.1 (`/usr/bin/meson` + `/usr/share/meson/mesonbuild`
+ site-packages `.pth` hook) for native execution inside WasmOS.
"""

from __future__ import annotations

import os
import pathlib
import shutil

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])


def main() -> None:
    src_pkg = SRC / "mesonbuild"
    if not src_pkg.is_dir():
        raise SystemExit(f"Missing mesonbuild/ directory in {SRC}")

    share_meson = DESTDIR / "usr/share/meson"
    dst_pkg = share_meson / "mesonbuild"
    shutil.copytree(src_pkg, dst_pkg, dirs_exist_ok=True)

    # Clean any bytecode caches
    for pycache in list(dst_pkg.rglob("__pycache__")):
        shutil.rmtree(pycache, ignore_errors=True)
    for p in dst_pkg.rglob("*"):
        if p.is_file() and not p.is_symlink():
            p.chmod(0o644)

    # Install /usr/bin/meson launcher (works with any installed Python 3.x)
    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    meson_bin = usr_bin / "meson"
    meson_bin.write_text(
        "#!/usr/bin/python3\n"
        "import sys\n"
        "sys.path.insert(0, '/usr/share/meson')\n"
        "from mesonbuild import mesonmain\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(mesonmain.main())\n",
        encoding="utf-8",
    )
    meson_bin.chmod(0o755)

    # Also expose `mesonbuild` on Python 3.13's sys.path (`python3 -m mesonbuild`)
    for py_minor in ("3.12", "3.13", "3.14"):
        sp = DESTDIR / f"usr/lib/python{py_minor}/site-packages"
        sp.mkdir(parents=True, exist_ok=True)
        pth = sp / "meson.pth"
        pth.write_text("/usr/share/meson\n", encoding="utf-8")
        pth.chmod(0o644)

    print(f"Packaged Meson 1.12.1 -> {meson_bin} and {dst_pkg}", flush=True)


if __name__ == "__main__":
    main()
