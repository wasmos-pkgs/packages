#!/usr/bin/env python3
"""Cross-compile GNU Libtool 2.5.4 (`libtool`, `libtoolize`, `libltdl`, M4 macros)
for native self-hosted builds inside WasmOS -> `$WASMOS_DESTDIR/usr/{bin,lib,include,share}`.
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


def patch_config_guess_sub(root: pathlib.Path) -> None:
    for cg in root.rglob("config.guess"):
        if not cg.is_file() or cg.is_symlink():
            continue
        text = cg.read_text(encoding="utf-8", errors="replace")
        if "wasm64:Linux:*:*" not in text:
            anchor = '    x86_64:Linux:*:*)'
            snippet = (
                '    wasm64:Linux:*:*)\n'
                '\tGUESS=wasm64-submilli-linux-musl\n'
                '\t;;\n'
            )
            if anchor in text:
                cg.write_text(text.replace(anchor, snippet + anchor, 1), encoding="utf-8")

    for cs in root.rglob("config.sub"):
        if not cs.is_file() or cs.is_symlink():
            continue
        text = cs.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            text = text.replace("wasm32", "wasm32 | wasm64")
        if "submilli" not in text:
            text = text.replace("| pc |", "| pc | submilli |")
        cs.write_text(text, encoding="utf-8")


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    patch_config_guess_sub(SRC)
    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "build-aux/config.guess")], text=True
    ).strip()

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    cc_bin = str(CROSS_BIN / f"{TRIPLE}-clang")
    cxx_bin = str(CROSS_BIN / f"{TRIPLE}-clang++")
    ar_bin = str(CROSS_BIN / f"{TRIPLE}-ar")
    ranlib_bin = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    nm_bin = str(CROSS_BIN / f"{TRIPLE}-nm")
    ld_bin = str(CROSS_BIN / f"{TRIPLE}-ld")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = cc_bin
    env["CXX"] = cxx_bin
    env["AR"] = ar_bin
    env["RANLIB"] = ranlib_bin
    env["NM"] = nm_bin
    env["STRIP"] = strip_bin
    env["LD"] = ld_bin
    env["CFLAGS"] = "-O2 -fPIC -mno-tail-call"
    env["CXXFLAGS"] = "-O2 -fPIC -mno-tail-call"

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
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    for sub in ("usr/share/info", "usr/share/man"):
        d = DESTDIR / sub
        if d.exists():
            shutil.rmtree(d)
    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()

    patch_config_guess_sub(DESTDIR)

    # Patch libtool.m4 so LLD / wasm-ld (`LLD 21.1.8`) is recognized as GNU-compatible ld
    # during native `autoreconf -fi && ./configure` runs inside WasmOS.
    for lt_m4 in DESTDIR.rglob("libtool.m4"):
        if lt_m4.is_file() and not lt_m4.is_symlink():
            t = lt_m4.read_text(encoding="utf-8", errors="replace")
            if "*GNU* | *'with BFD'*)" in t and "*LLD*" not in t:
                lt_m4.write_text(
                    t.replace(
                        "*GNU* | *'with BFD'*)",
                        "*GNU* | *'with BFD'* | *LLD*)",
                    ),
                    encoding="utf-8",
                )

    # Rewrite cross-toolchain paths baked into `/usr/bin/libtool` & `libtoolize`
    # to native WasmOS `/usr/bin/*` paths.
    build_os = build_triplet.split("-", 2)[2] if build_triplet.count("-") >= 2 else ""
    path_rewrites = [
        (cc_bin, "/usr/bin/clang"),
        (cxx_bin, "/usr/bin/clang++"),
        (ar_bin, "/usr/bin/ar"),
        (ranlib_bin, "/usr/bin/ranlib"),
        (nm_bin, "/usr/bin/nm"),
        (strip_bin, "/usr/bin/strip"),
        (ld_bin, "/usr/bin/ld"),
        (f"{TRIPLE}-objdump", "/usr/bin/llvm-objdump"),
        (f"build_alias={build_triplet}", f"build_alias={TRIPLE}"),
        (f"build={build_triplet}", f"build={TRIPLE}"),
        (f"build_os={build_os}", "build_os=linux-musl") if build_os else ("", ""),
        (str(TOOLCHAIN / "llvm/bin/wasm-ld"), "/usr/bin/wasm-ld"),
        (str(TOOLCHAIN / "llvm/bin/lld"), "/usr/bin/lld"),
        (str(TOOLCHAIN / "llvm/lib/clang"), "/usr/lib/clang"),
        (str(TOOLCHAIN / "sysroot"), "/usr"),
        (str(TOOLCHAIN), "/usr"),
        ("#! /usr/bin/env sh", "#!/bin/sh"),
        ("#!/usr/bin/env sh", "#!/bin/sh"),
        ("#! /bin/sh", "#!/bin/sh"),
        ("/opt/homebrew/bin/gsed", "/bin/sed"),
        ("/usr/bin/sed", "/bin/sed"),
        ("/usr/bin/grep", "/bin/grep"),
        ("/usr/bin/dd", "/bin/dd"),
        ("/usr/bin/gm4", "/usr/bin/m4"),
    ]

    for p in DESTDIR.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        raw = p.read_bytes()
        if raw[:4] == b"\x00asm":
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
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            p.chmod(0o644)
            continue
        orig = text
        for old, new in path_rewrites:
            if old and old != new:
                text = text.replace(old, new)
        if text != orig:
            p.write_text(text, encoding="utf-8")
        if p.parent == DESTDIR / "usr/bin" or text.startswith("#!"):
            p.chmod(0o755)
        else:
            p.chmod(0o644)

    for tool in ("libtool", "libtoolize"):
        if not (DESTDIR / "usr/bin" / tool).is_file():
            raise SystemExit(f"Missing expected libtool script: {tool}")
    print("Built GNU Libtool 2.5.4 -> /usr/bin/{libtool,libtoolize} + libltdl", flush=True)


if __name__ == "__main__":
    main()
