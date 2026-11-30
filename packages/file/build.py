#!/usr/bin/env python3
"""Cross-compile `file` 5.48 (`/usr/bin/file`, `/usr/lib/libmagic.so.1`,
`/usr/lib/libmagic.a`, `/usr/include/magic.h`, `/usr/share/misc/magic.mgc`)
for `wasm64-submilli-linux-musl`.

Bootstraps a matching host `file` binary first so `magic.mgc` compiles cleanly
regardless of the host OS's installed `file` version.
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
SYSROOT = pathlib.Path(os.environ["WASMOS_SYSROOT"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"


def build_host_file(host_bdir: pathlib.Path) -> pathlib.Path:
    host_bdir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for k in (
        "CC", "CXX", "CPP", "AR", "RANLIB", "NM", "STRIP",
        "CFLAGS", "CPPFLAGS", "LDFLAGS", "LIBS",
        "PKG_CONFIG_LIBDIR", "PKG_CONFIG_PATH",
    ):
        env.pop(k, None)
    env["CC"] = shutil.which("cc") or shutil.which("gcc") or "/usr/bin/cc"
    env["CFLAGS"] = "-O2"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            "--disable-shared",
            "--enable-static",
            "--disable-bzlib",
            "--disable-xzlib",
            "--disable-zstdlib",
            "--disable-lzlib",
            "--disable-zlib",
            "--disable-libseccomp",
        ],
        cwd=host_bdir,
        env=env,
        check=True,
    )
    subprocess.run(["make", "-C", "src", "magic.h"], cwd=host_bdir, env=env, check=True)
    subprocess.run(["make", f"-j{JOBS}", "-C", "src", "file"], cwd=host_bdir, env=env, check=True)
    host_bin = host_bdir / "src/file"
    if not host_bin.is_file():
        raise SystemExit(f"Host file binary not found at {host_bin}")
    return host_bin


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    config_sub = SRC / "config.sub"
    if config_sub.is_file():
        text = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")

    host_file = build_host_file(BUILD / "host")

    wasm_bdir = BUILD / "wasm"
    wasm_bdir.mkdir(parents=True, exist_ok=True)
    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["PKG_CONFIG_LIBDIR"] = str(SYSROOT / "lib/pkgconfig")
    env["PKG_CONFIG_PATH"] = str(SYSROOT / "lib/pkgconfig")
    env["CFLAGS"] = "-O2 -fPIC"
    env["CPPFLAGS"] = f"-I{SYSROOT / 'include'}"
    env["LDFLAGS"] = f"-L{SYSROOT / 'lib'} -Wl,-rpath,/usr/lib"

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
            "--enable-zlib",
            "--disable-bzlib",
            "--disable-xzlib",
            "--disable-zstdlib",
            "--disable-lzlib",
            "--disable-libseccomp",
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=wasm_bdir,
        env=env,
        check=True,
    )
    subprocess.run(
        ["make", f"-j{JOBS}", f"FILE_COMPILE={host_file}"],
        cwd=wasm_bdir,
        env=env,
        check=True,
    )
    subprocess.run(
        ["make", f"DESTDIR={DESTDIR}", f"FILE_COMPILE={host_file}", "install"],
        cwd=wasm_bdir,
        env=env,
        check=True,
    )

    for extra in (DESTDIR / "usr/share/man",):
        if extra.is_dir():
            shutil.rmtree(extra)
    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()

    out_bin = DESTDIR / "usr/bin/file"
    so_link = DESTDIR / "usr/lib/libmagic.so.1"
    magic_mgc = DESTDIR / "usr/share/misc/magic.mgc"
    if not out_bin.is_file() or not so_link.exists() or not magic_mgc.is_file():
        raise SystemExit("Expected /usr/bin/file, /usr/lib/libmagic.so.1, and /usr/share/misc/magic.mgc")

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

    print(
        f"Built file 5.48 -> {out_bin} ({out_bin.stat().st_size} bytes), "
        f"{so_link.resolve()} ({so_link.resolve().stat().st_size} bytes), "
        f"{magic_mgc} ({magic_mgc.stat().st_size} bytes)",
        flush=True,
    )


if __name__ == "__main__":
    main()
