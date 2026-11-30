#!/usr/bin/env python3
"""Cross-compile `zstd` 1.6.0 CLI (`/usr/bin/zstd`) and shared/static `libzstd`
(`/usr/lib/libzstd.so.1`, `/usr/lib/libzstd.a`, headers, `libzstd.pc`) for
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


def strip_wasm(strip_bin: str, path: pathlib.Path) -> None:
    subprocess.run(
        [
            strip_bin,
            "--strip-debug",
            "--keep-section=dylink.0",
            "--keep-section=submilli.target",
            "--keep-section=submilli.fork_exports",
            "--keep-section=name",
            str(path),
        ],
        check=True,
    )


def main() -> None:
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    cc = str(CROSS_BIN / f"{TRIPLE}-clang")
    ar = str(CROSS_BIN / f"{TRIPLE}-ar")
    ranlib = str(CROSS_BIN / f"{TRIPLE}-ranlib")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = cc
    env["AR"] = ar
    env["RANLIB"] = ranlib
    env["CFLAGS"] = "-O2 -fPIC"
    env["LDFLAGS"] = "-Wl,-rpath,/usr/lib"

    common_args = [
        "UNAME_TARGET_SYSTEM=Linux",
        "PREFIX=/usr",
        "LIBDIR=/usr/lib",
        "INCLUDEDIR=/usr/include",
        "BINDIR=/usr/bin",
        f"CC={cc}",
        f"AR={ar}",
        f"RANLIB={ranlib}",
        "HAVE_ZLIB=0",
        "HAVE_LZMA=0",
        "HAVE_LZ4=0",
    ]

    # Build libzstd (shared + static + pkg-config)
    subprocess.run(
        ["make", "-C", str(SRC / "lib"), f"-j{JOBS}", *common_args, "lib-mt", "libzstd.pc"],
        env=env,
        check=True,
    )
    subprocess.run(
        ["make", "-C", str(SRC / "lib"), *common_args, f"DESTDIR={DESTDIR}", "install"],
        env=env,
        check=True,
    )

    # Build zstd CLI dynamically linked against libzstd
    subprocess.run(
        ["make", "-C", str(SRC / "programs"), f"-j{JOBS}", *common_args, "zstd-release"],
        env=env,
        check=True,
    )

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    out_bin = usr_bin / "zstd"
    shutil.copy2(SRC / "programs/zstd", out_bin)
    out_bin.chmod(0o755)

    for alias in ("unzstd", "zstdcat", "zstdmt"):
        link = usr_bin / alias
        if link.exists() or link.is_symlink():
            link.unlink()
        os.symlink("zstd", link)

    # Drop manpages if any
    man_dir = DESTDIR / "usr/share/man"
    if man_dir.exists():
        shutil.rmtree(man_dir)

    so_link = DESTDIR / "usr/lib/libzstd.so.1"
    if not out_bin.is_file() or not so_link.exists():
        raise SystemExit("Expected /usr/bin/zstd and /usr/lib/libzstd.so.1 were not built")

    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            if p.read_bytes()[:4] == b"\x00asm":
                strip_wasm(strip_bin, p)
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    so_real = so_link.resolve()
    print(
        f"Built zstd 1.6.0 -> {out_bin} ({out_bin.stat().st_size} bytes), "
        f"{so_real} ({so_real.stat().st_size} bytes)",
        flush=True,
    )


if __name__ == "__main__":
    main()
