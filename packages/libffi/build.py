#!/usr/bin/env python3
"""Cross-compile `libffi` 3.8.2 (`libffi.so.8`, `libffi.a`, headers, `libffi.pc`) for
`wasm64-submilli-linux-musl`.

`ffi_call` and closures go through AArch64 code that the kernel interprets (wasmos
`docs/abi.md` section 12.9): `wasm64_ffi.c` and `ffitarget.h` replace libffi's Emscripten
port in `src/wasm/`, and `aarch64_stubs.py` generates the machine code they use. Closures are
allocated by libffi's own `closures.c`, in memory mapped writable and executable.

After a change to the port, `tests/run.py` runs libffi's testsuite against the result, under
the kernel.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"


def patch_libffi_source() -> None:
    # 1. Strip Emscripten-only `-sMEMORY64=...` flag in configure
    cfg = SRC / "configure"
    cfg_text = cfg.read_text(encoding="utf-8", errors="replace")
    bad_line = '    CFLAGS="$CFLAGS -sMEMORY64=$WASM64_MEMORY64"'
    if bad_line in cfg_text:
        cfg.write_text(cfg_text.replace(bad_line, "    : # native wasm64-submilli-linux-musl", 1), encoding="utf-8")

    # 2. Ensure config.sub knows wasm64 & submilli
    config_sub = SRC / "config.sub"
    if config_sub.is_file():
        t = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in t:
            t = t.replace("wasm32", "wasm32 | wasm64")
        config_sub.write_text(t, encoding="utf-8")

    # 3. Our port in place of the Emscripten one. `src/closures.c` stays as upstream has it:
    #    it is compiled for every target but Emscripten, and allocates closures with mmap.
    wasm_dir = SRC / "src/wasm"
    shutil.copy2(PKG_DIR / "wasm64_ffi.c", wasm_dir / "ffi.c")
    shutil.copy2(PKG_DIR / "ffitarget.h", wasm_dir / "ffitarget.h")
    sys.path.insert(0, str(PKG_DIR))
    import aarch64_stubs

    aarch64_stubs.write_inc(wasm_dir / "aarch64_stubs.inc")


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    patch_libffi_source()

    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -fPIC"
    # Every call of libffi has AArch64 code on the stack, so `fork` in a function called through
    # `ffi_call`, or in a closure, needs the flag on every loaded module (wasmos `docs/abi.md`
    # section 12.6 and 12.9). Here it costs three more instrumented functions.
    env["LDFLAGS"] = "-Wl,-rpath,/usr/lib -Wl,--dyncall-may-fork"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--libdir=/usr/lib",
            "--includedir=/usr/include",
            "--enable-shared",
            "--enable-static",
            "--with-gnu-ld",
            "--disable-docs",
            "--disable-exec-static-tramp",
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()
    for extra in (DESTDIR / "usr/share/man", DESTDIR / "usr/share/info"):
        if extra.exists():
            shutil.rmtree(extra)

    so_link = DESTDIR / "usr/lib/libffi.so.8"
    if not so_link.exists():
        raise SystemExit(f"Expected shared library {so_link} was not built")
    if not (DESTDIR / "usr/include/ffi.h").is_file():
        raise SystemExit("Expected /usr/include/ffi.h was not installed")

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

    so_real = so_link.resolve()
    print(f"Built libffi 3.8.2 -> {so_real} ({so_real.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
