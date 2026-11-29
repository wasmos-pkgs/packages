#!/usr/bin/env python3
"""Cross-compile dynamic PIE GNU Make 4.4.1 for `wasm64-submilli-linux-musl`
-> `$WASMOS_DESTDIR/usr/bin/make`.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    config_sub = SRC / "build-aux/config.sub"
    if config_sub.is_file():
        text = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")

    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "build-aux/config.guess")], text=True
    ).strip()

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = str(CROSS_BIN / f"{TRIPLE}-strip")
    env["CFLAGS"] = "-O2 -mno-tail-call"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--disable-nls",
            "--without-guile",
            "--disable-load",
            # Avoid posix_spawn edge cases across musl/wasm64 if needed; fork+exec is native.
            "ac_cv_func_working_mktime=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)

    out_bin = DESTDIR / "usr/bin/make"
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(BUILD / "make", out_bin)
    subprocess.run(
        [
            str(CROSS_BIN / f"{TRIPLE}-strip"),
            "--strip-debug",
            "--keep-section=dylink.0",
            "--keep-section=submilli.target",
            "--keep-section=submilli.fork_exports",
            "--keep-section=name",
            str(out_bin),
        ],
        check=True,
    )
    out_bin.chmod(0o755)

    gmake = DESTDIR / "usr/bin/gmake"
    if gmake.is_symlink() or gmake.exists():
        gmake.unlink()
    os.symlink("make", gmake)

    print(f"Built GNU Make 4.4.1 -> {out_bin} ({out_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
