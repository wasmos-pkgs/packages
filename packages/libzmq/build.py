#!/usr/bin/env python3
"""Cross-compile shared (`libzmq.so.5`) and static (`libzmq.a`) ZeroMQ `4.3.5`
for `wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/{include,lib,share}`.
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


def patch_ip_resolver(src_dir: pathlib.Path) -> None:
    """Allow `resolve_nic_name` to fall back to `getaddrinfo` when `getifaddrs` returns
    `EAFNOSUPPORT` (no `AF_NETLINK` socket in sandboxed Linux / WasmOS).
    """
    resolver = src_dir / "src/ip_resolver.cpp"
    text = resolver.read_text(encoding="utf-8")
    old = "if (rc != 0 && ((errno == EINVAL) || (errno == EOPNOTSUPP))) {"
    new = "if (rc != 0 && ((errno == EINVAL) || (errno == EOPNOTSUPP) || (errno == EAFNOSUPPORT))) {"
    if new in text:
        return
    if old not in text:
        raise SystemExit(f"Expected getifaddrs fallback line not found in {resolver}")
    resolver.write_text(text.replace(old, new, 1), encoding="utf-8")


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    src_copy = BUILD / "src"
    build_dir = BUILD / "cmake-build"
    shutil.copytree(SRC, src_copy)
    patch_ip_resolver(src_copy)

    tc_file = ensure_cmake_toolchain(BUILD)

    cmake_args = [
        "cmake",
        "-S", str(src_copy),
        "-B", str(build_dir),
        f"-DCMAKE_TOOLCHAIN_FILE={tc_file}",
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_INSTALL_PREFIX=/usr",
        "-DCMAKE_INSTALL_LIBDIR=lib",
        "-DCMAKE_SKIP_RPATH=ON",
        "-DBUILD_SHARED=ON",
        "-DBUILD_STATIC=ON",
        "-DBUILD_TESTS=OFF",
        "-DZMQ_BUILD_TESTS=OFF",
        "-DWITH_DOCS=OFF",
        "-DWITH_PERF_TOOL=OFF",
        "-DENABLE_CURVE=OFF",
        "-DWITH_LIBSODIUM=OFF",
        "-DWITH_LIBBSD=OFF",
    ]
    subprocess.run(cmake_args, check=True)
    subprocess.run(["cmake", "--build", str(build_dir), f"-j{JOBS}"], check=True)

    env = os.environ.copy()
    env["DESTDIR"] = str(DESTDIR)
    subprocess.run(["cmake", "--install", str(build_dir)], env=env, check=True)

    # WasmOS uses LLVM libc++/libc++abi rather than GNU libstdc++.
    pc_file = DESTDIR / "usr/lib/pkgconfig/libzmq.pc"
    if pc_file.is_file():
        pc_text = pc_file.read_text(encoding="utf-8")
        pc_file.write_text(pc_text.replace("-lstdc++", "-lc++ -lc++abi"), encoding="utf-8")

    # Normalize permissions: Wasm binaries 0755, everything else 0644.
    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            if p.read_bytes()[:4] == b"\x00asm":
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    so_real = DESTDIR / "usr/lib/libzmq.so.5.2.5"
    a_real = DESTDIR / "usr/lib/libzmq.a"
    if not so_real.is_file() or not a_real.is_file():
        raise SystemExit(f"Missing expected outputs: {so_real}, {a_real}")
    print(
        f"Built libzmq-4.3.5 -> {so_real.name} ({so_real.stat().st_size} B), "
        f"{a_real.name} ({a_real.stat().st_size} B)",
        flush=True,
    )


if __name__ == "__main__":
    main()
