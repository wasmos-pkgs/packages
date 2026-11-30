#!/usr/bin/env python3
"""Cross-compile dynamic PIE GNU Awk (gawk) 5.4.2 for `wasm64-submilli-linux-musl`
-> `$WASMOS_DESTDIR/usr/bin/gawk` (with `/usr/bin/awk` symlink).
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

    for cs in SRC.rglob("config.sub"):
        if cs.is_file():
            text = cs.read_text(encoding="utf-8", errors="replace")
            if "wasm64" not in text:
                cs.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")

    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "build-aux/config.guess")], text=True
    ).strip()

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -mno-tail-call"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--disable-nls",
            "--disable-mpfr",
            "--disable-pma",
            "--without-readline",
            "--disable-extensions",
            "ac_cv_func_malloc_0_nonnull=yes",
            "ac_cv_func_realloc_0_nonnull=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    # Prune docs, versioned duplicate binary, and unused shell wrappers
    for sub in ("usr/share/info", "usr/share/man", "usr/share/locale", "usr/etc"):
        d = DESTDIR / sub
        if d.exists():
            shutil.rmtree(d)

    usr_bin = DESTDIR / "usr/bin"
    for extra in list(usr_bin.iterdir()):
        if extra.name.startswith("gawk-") or extra.name in ("gawkbug", "awk"):
            extra.unlink()

    out_bin = usr_bin / "gawk"
    if not out_bin.is_file():
        raise SystemExit(f"Expected {out_bin} was not installed")
    os.symlink("gawk", usr_bin / "awk")

    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            if p.read_bytes()[:4] == b"\x00asm":
                subprocess.run(
                    [
                        strip_bin,
                        "--strip-debug",
                        "--keep-section=dylink.0",
                        "--keep-section=submilli.target",
                        "--keep-section=submilli.fork_exports",
                        "--keep-section=name",
                        str(p),
                    ],
                    check=True,
                )
                p.chmod(0o755)
            elif p.parent == usr_bin or p.read_bytes()[:2] == b"#!":
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    print(f"Built GNU Awk 5.4.2 -> {out_bin} ({out_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
