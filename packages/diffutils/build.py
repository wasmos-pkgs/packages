#!/usr/bin/env python3
"""Cross-compile dynamic PIE GNU Diffutils 3.12 (`diff`, `cmp`, `diff3`, `sdiff`)
for `wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/bin/`.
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
            "--without-libsigsegv",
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
            "gl_cv_func_strcasecmp_works=yes",
            "PR_PROGRAM=/usr/bin/pr",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    tools = ("diff", "cmp", "diff3", "sdiff")
    for tool in tools:
        src_bin = BUILD / "src" / tool
        if not src_bin.is_file():
            raise SystemExit(f"Missing expected diffutils binary: {src_bin}")
        out_bin = usr_bin / tool
        shutil.copy2(src_bin, out_bin)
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
    print(f"Built GNU Diffutils 3.12 -> /usr/bin/{{{','.join(tools)}}}", flush=True)


if __name__ == "__main__":
    main()
