#!/usr/bin/env python3
"""Cross-compile dynamic PIE Flex 2.7.13 (`/usr/bin/flex`, `/usr/bin/lex`,
`/usr/lib/libfl.{so,a}`, `/usr/include/FlexLexer.h`) for
`wasm64-submilli-linux-musl`.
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

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["CXX"] = str(CROSS_BIN / f"{TRIPLE}-clang++")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -fPIC -mno-tail-call"
    env["LDFLAGS"] = "-Wl,-rpath,/usr/lib"
    # Runtime m4 path inside WasmOS (flex invokes M4 at runtime)
    env["M4"] = "/usr/bin/m4"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--libdir=/usr/lib",
            "--enable-shared",
            "--enable-static",
            "--with-gnu-ld",
            "--disable-nls",
            "--disable-bootstrap",
            "ac_cv_func_malloc_0_nonnull=yes",
            "ac_cv_func_realloc_0_nonnull=yes",
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
            "HELP2MAN=true",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}", "SUBDIRS=src"], cwd=BUILD, env=env, check=True)
    subprocess.run(
        ["make", f"DESTDIR={DESTDIR}", "SUBDIRS=src", "install"],
        cwd=BUILD,
        env=env,
        check=True,
    )

    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()

    usr_bin = DESTDIR / "usr/bin"
    out_bin = usr_bin / "flex"
    if not out_bin.is_file():
        raise SystemExit(f"Expected {out_bin} was not installed")

    for alias in ("flex++", "lex"):
        link = usr_bin / alias
        if link.exists() or link.is_symlink():
            link.unlink()
        os.symlink("flex", link)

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
            else:
                p.chmod(0o644)

    print(f"Built Flex 2.7.13 -> {out_bin} ({out_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
