#!/usr/bin/env python3
"""Cross-compile dynamic PIE GNU Bison 3.8.2 (`/usr/bin/bison`, `/usr/bin/yacc`,
`/usr/share/bison/...`) for `wasm64-submilli-linux-musl`.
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

    # Teach gnulib's stack-direction table that wasm64's shadow stack grows downward (-1).
    configure_sh = SRC / "configure"
    cfg_text = configure_sh.read_text(encoding="utf-8", errors="replace")
    if "wasm64 | xtensa)" not in cfg_text and "      xtensa)\n" in cfg_text:
        configure_sh.write_text(
            cfg_text.replace("      xtensa)\n", "      wasm64 | xtensa)\n", 1),
            encoding="utf-8",
        )

    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "build-aux/config.guess")], text=True
    ).strip()

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["CXX"] = str(CROSS_BIN / f"{TRIPLE}-clang++")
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
            "--disable-yacc",
            "--without-libtextstyle-prefix",
            "M4=/usr/bin/m4",
            "ac_cv_path_M4=/usr/bin/m4",
            "ac_cv_prog_gnu_m4_gnu=yes",
            "ac_cv_prog_gnu_m4_debugfile=--debugfile",
            "ac_cv_c_stack_direction=-1",
            "sv_cv_stack_direction=-1",
            "ac_cv_func_sigaltstack=no",
            "gl_cv_lib_sigsegv=no",
            "ac_cv_func_malloc_0_nonnull=yes",
            "ac_cv_func_realloc_0_nonnull=yes",
            "ac_cv_func_calloc_0_nonnull=yes",
            "gl_cv_func_working_mkstemp=yes",
            "gl_cv_func_working_strerror=yes",
            "gl_cv_func_strerror_0_works=yes",
            "HELP2MAN=true",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    # Build gnulib headers + src/bison without invoking the cross-compiled bison on docs/examples
    subprocess.run(
        [
            "make",
            f"-j{JOBS}",
            "mfcalc_sources=",
            "rpcalc_sources=",
            "simple_sources=",
            "dist_man_MANS=",
            "INFO_DEPS=",
            "all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    out_bin = usr_bin / "bison"
    shutil.copy2(BUILD / "src/bison", out_bin)
    subprocess.run(
        [
            strip_bin,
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

    # POSIX yacc wrapper script
    yacc_bin = usr_bin / "yacc"
    yacc_bin.write_text('#!/bin/sh\nexec /usr/bin/bison -y "$@"\n', encoding="utf-8")
    yacc_bin.chmod(0o755)

    # Install Bison skeletons and m4sugar data into /usr/share/bison
    share_bison = DESTDIR / "usr/share/bison"
    shutil.copytree(SRC / "data", share_bison, dirs_exist_ok=True)
    for unwanted in list(share_bison.rglob("local.mk")):
        unwanted.unlink()
    for p in share_bison.rglob("*"):
        if p.is_file() and not p.is_symlink():
            p.chmod(0o644)

    # Also install aclocal yacc/bison macros if present
    bison_m4 = SRC / "m4/bison-i18n.m4"
    if bison_m4.is_file():
        aclocal_dir = DESTDIR / "usr/share/aclocal"
        aclocal_dir.mkdir(parents=True, exist_ok=True)
        dst_m4 = aclocal_dir / "bison-i18n.m4"
        shutil.copy2(bison_m4, dst_m4)
        dst_m4.chmod(0o644)

    print(f"Built GNU Bison 3.8.2 -> {out_bin} ({out_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
