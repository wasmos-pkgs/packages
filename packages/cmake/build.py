#!/usr/bin/env python3
"""Cross-compile dynamic PIE CMake 3.31.6 (`cmake`, `ctest`, `cpack`) for
`wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/{bin,share}`.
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


def ensure_cmake_toolchain(work_dir: pathlib.Path) -> pathlib.Path:
    installed = TOOLCHAIN / "share/cmake" / f"{TRIPLE}.cmake"
    if installed.is_file():
        return installed
    tc_file = work_dir / f"{TRIPLE}.cmake"
    llvm_bin = TOOLCHAIN / "llvm/bin"
    sysroot = TOOLCHAIN / "sysroot"
    tc_file.write_text(
        f"""set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR wasm64)
set(CMAKE_SYSROOT "{sysroot}")
set(CMAKE_C_COMPILER "{llvm_bin}/clang")
set(CMAKE_CXX_COMPILER "{llvm_bin}/clang++")
set(CMAKE_ASM_COMPILER "{llvm_bin}/clang")
set(CMAKE_C_COMPILER_TARGET "{TRIPLE}")
set(CMAKE_CXX_COMPILER_TARGET "{TRIPLE}")
set(CMAKE_ASM_COMPILER_TARGET "{TRIPLE}")
set(CMAKE_AR "{llvm_bin}/llvm-ar" CACHE FILEPATH "Archiver")
set(CMAKE_RANLIB "{llvm_bin}/llvm-ranlib" CACHE FILEPATH "Ranlib")
set(CMAKE_NM "{llvm_bin}/llvm-nm" CACHE FILEPATH "Nm")
set(CMAKE_OBJCOPY "{llvm_bin}/llvm-objcopy" CACHE FILEPATH "Objcopy")
set(CMAKE_OBJDUMP "{llvm_bin}/llvm-objdump" CACHE FILEPATH "Objdump")
set(CMAKE_STRIP "{llvm_bin}/llvm-strip" CACHE FILEPATH "Strip")
set(CMAKE_FIND_ROOT_PATH "{sysroot}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
set(CMAKE_SKIP_RPATH ON)
""",
        encoding="utf-8",
    )
    return tc_file


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)
    tc_file = ensure_cmake_toolchain(BUILD)
    build_dir = BUILD / "cmake-build"
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")

    cmake_args = [
        "cmake",
        "-S", str(SRC),
        "-B", str(build_dir),
        f"-DCMAKE_TOOLCHAIN_FILE={tc_file}",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_C_FLAGS=-mno-tail-call",
        "-DCMAKE_CXX_FLAGS=-mno-tail-call",
        "-DCMAKE_INSTALL_PREFIX=/usr",
        "-DCMAKE_SKIP_RPATH=ON",
        "-DBUILD_TESTING=OFF",
        "-DBUILD_CursesDialog=OFF",
        "-DBUILD_QtDialog=OFF",
        "-DCMake_BUILD_LTO=OFF",
        "-DCMAKE_USE_OPENSSL=OFF",
        # Cross-compile try_run answers for musl/Linux wasm64.
        "-DKWSYS_LFS_WORKS=0",
        "-DKWSYS_LFS_WORKS__TRYRUN_OUTPUT=",
        "-DHAVE_POLL_FINE_EXITCODE=0",
        "-DHAVE_POLL_FINE_EXITCODE__TRYRUN_OUTPUT=",
        "-D_POSIX_C_SOURCE=200809L",
    ]
    subprocess.run(cmake_args, check=True)
    subprocess.run(["cmake", "--build", str(build_dir), f"-j{JOBS}"], check=True)

    env = os.environ.copy()
    env["DESTDIR"] = str(DESTDIR)
    subprocess.run(["cmake", "--install", str(build_dir)], env=env, check=True)

    # Drop documentation/man pages to keep package slim.
    doc_dir = DESTDIR / "usr/doc"
    if doc_dir.exists():
        shutil.rmtree(doc_dir)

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

    cmake_bin = DESTDIR / "usr/bin/cmake"
    if not cmake_bin.is_file():
        raise SystemExit(f"Missing expected binary: {cmake_bin}")
    print(f"Built CMake 3.31.6 -> {cmake_bin} ({cmake_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
