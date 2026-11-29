#!/usr/bin/env python3
"""Cross-compile dynamic PIE Ninja 1.12.1 for `wasm64-submilli-linux-musl`
-> `$WASMOS_DESTDIR/usr/bin/ninja`.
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

    subprocess.run(
        [
            "cmake",
            "-S", str(SRC),
            "-B", str(build_dir),
            f"-DCMAKE_TOOLCHAIN_FILE={tc_file}",
            "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_CXX_FLAGS=-mno-tail-call",
            "-DCMAKE_INSTALL_PREFIX=/usr",
            "-DCMAKE_SKIP_RPATH=ON",
            "-DBUILD_TESTING=OFF",
        ],
        check=True,
    )
    subprocess.run(["cmake", "--build", str(build_dir), f"-j{JOBS}"], check=True)

    out_bin = DESTDIR / "usr/bin/ninja"
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(build_dir / "ninja", out_bin)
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
    print(f"Built Ninja 1.12.1 -> {out_bin} ({out_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
