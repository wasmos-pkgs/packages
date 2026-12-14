#!/usr/bin/env python3
"""Cross-compile OpenJDK 25.0.5.1 (JRE) for `wasm64-submilli-linux-musl`.

The JVM runtime, launcher tools, and JDK native libraries compile to WebAssembly (`wasm64`)
using `--openjdk-target=aarch64-unknown-linux-musl --with-jvm-variants=server`. HotSpot's
template interpreter and C1/C2 JIT emit AArch64 machine code into `PROT_EXEC` memory, which
WasmOS executes and translates into native host code via Cranelift hot regions
(`docs/abi.md` section 12.9, `docs/arch.md` section 8.16).
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import platform
import shutil
import subprocess
import sys
import urllib.request

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
SYSROOT = pathlib.Path(os.environ["WASMOS_SYSROOT"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))

CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"
MAJOR = "25"
VERSION = "25.0.5.1"
FLAVOR = "jre"
MAKE_TARGET = "legacy-jre-image"
IMAGE_SUBDIR = "jre"

BOOT_JDKS: dict[str, tuple[str, str]] = {
    "linux-x64": (
        "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_x64_linux_hotspot_25.0.5.1_2.tar.gz",
        "760f91b22c3efc9bd1b64ff950598231be82928cc807e30691a0e7a2995a62c0",
    ),
    "linux-aarch64": (
        "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_aarch64_linux_hotspot_25.0.5.1_2.tar.gz",
        "c37879e0d08eeb1baa69fcbb7758cd455b7b1c0ceab1e2a136ccb1713c530984",
    ),
    "macos-aarch64": (
        "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_aarch64_mac_hotspot_25.0.5.1_2.tar.gz",
        "248353ea41be39d5d2c1c67c7ce0ae4d1668966aacd0c5308464bc1be42f677b",
    ),
}


def run(cmd: list[str], **kw) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def host_boot_key() -> str:
    machine = platform.machine().lower()
    if sys.platform.startswith("linux"):
        if machine in ("x86_64", "amd64"):
            return "linux-x64"
        if machine in ("aarch64", "arm64"):
            return "linux-aarch64"
    elif sys.platform == "darwin" and machine in ("arm64", "aarch64"):
        return "macos-aarch64"
    raise SystemExit(f"Unsupported host platform for OpenJDK Boot JDK: {sys.platform}/{machine}")


def ensure_boot_jdk() -> pathlib.Path:
    override = os.environ.get("WASMOS_BOOT_JDK")
    if override:
        p = pathlib.Path(override).resolve()
        if (p / "Contents/Home/bin/java").is_file():
            return p / "Contents/Home"
        if (p / "bin/java").is_file():
            return p
        raise SystemExit(f"WASMOS_BOOT_JDK={p} does not contain bin/java")

    key = host_boot_key()
    url, expected_sha = BOOT_JDKS[key]
    cache_dir = BUILD.parent.parent / "_downloads"
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / f"bootjdk-{MAJOR}-{key}.tar.gz"
    if not archive.is_file() or sha256_file(archive) != expected_sha:
        print(f"Downloading Boot JDK {url} -> {archive}", flush=True)
        urllib.request.urlretrieve(url, archive)
    actual_sha = sha256_file(archive)
    if actual_sha != expected_sha:
        raise SystemExit(f"Boot JDK SHA-256 mismatch: expected {expected_sha}, got {actual_sha}")

    dest = BUILD / "bootjdk"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    run(["tar", "-xzf", str(archive), "-C", str(dest), "--strip-components=1"])
    if (dest / "Contents/Home/bin/java").is_file():
        return dest / "Contents/Home"
    if (dest / "bin/java").is_file():
        return dest
    raise SystemExit(f"Extracted Boot JDK in {dest} missing bin/java")


def patch_source() -> None:
    stamp = SRC / ".wasmos-patched"
    if stamp.exists():
        return
    for patch in sorted((PKG_DIR / "patches").glob("*.patch")):
        run(["patch", "-p1", "--forward", "--batch", "-i", str(patch)], cwd=SRC)
    stamp.write_text("ok\n", encoding="utf-8")


def find_gnu_make() -> str:
    for cand in ("gmake", "make"):
        path = shutil.which(cand)
        if path:
            out = subprocess.check_output([path, "--version"], text=True, errors="replace")
            first = out.splitlines()[0] if out else ""
            if "GNU Make" in first:
                ver = first.rsplit(" ", 1)[-1].split(".")[0]
                if ver.isdigit() and int(ver) >= 4:
                    return path
    raise SystemExit("GNU Make >= 4.0 is required to build OpenJDK")


def configure_and_build() -> pathlib.Path:
    prebuilt = os.environ.get("WASMOS_PREBUILT_IMAGE")
    if prebuilt:
        img = pathlib.Path(prebuilt).resolve()
        if not (img / "bin/java").is_file():
            raise SystemExit(f"WASMOS_PREBUILT_IMAGE={img} missing bin/java")
        return img

    patch_source()
    boot_jdk = ensure_boot_jdk()
    make_bin = find_gnu_make()
    host_cc = shutil.which("clang") or shutil.which("cc") or "/usr/bin/cc"
    host_cxx = shutil.which("clang++") or shutil.which("c++") or "/usr/bin/c++"
    host_ar = shutil.which("ar") or "/usr/bin/ar"
    host_nm = shutil.which("nm") or "/usr/bin/nm"
    host_strip = shutil.which("strip") or "/usr/bin/strip"

    out_dir = BUILD / "openjdk"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stubs = PKG_DIR / "stubs"
    bash = shutil.which("bash") or "/bin/bash"
    cmd = [
        bash,
        str(SRC / "configure"),
        "--openjdk-target=aarch64-unknown-linux-musl",
        "--with-jvm-variants=server",
        "--with-toolchain-type=clang",
        f"--with-sysroot={SYSROOT}",
        f"--with-boot-jdk={boot_jdk}",
        f"--with-build-jdk={boot_jdk}",
        "--enable-headless-only",
        "--disable-javac-server",
        "--disable-warnings-as-errors",
        "--disable-dtrace",
        "--with-version-pre=",
        "--with-version-opt=wasmos",
        "--with-native-debug-symbols=none",
        "--with-freetype=bundled",
        "--with-zlib=system",
        "--with-libpng=bundled",
        "--with-libjpeg=bundled",
        "--with-giflib=bundled",
        "--with-lcms=bundled",
        "--with-harfbuzz=bundled",
        f"--with-cups-include={stubs}",
        f"--with-fontconfig-include={stubs}",
        f"MAKE={make_bin}",
        f"CC={CROSS_BIN / f'{TRIPLE}-clang'}",
        f"CXX={CROSS_BIN / f'{TRIPLE}-clang++'}",
        f"CPP={CROSS_BIN / f'{TRIPLE}-clang'} -E",
        f"CXXCPP={CROSS_BIN / f'{TRIPLE}-clang++'} -E",
        f"AR={CROSS_BIN / f'{TRIPLE}-ar'}",
        f"NM={CROSS_BIN / f'{TRIPLE}-nm'}",
        f"OBJCOPY={CROSS_BIN / f'{TRIPLE}-objcopy'}",
        f"OBJDUMP={CROSS_BIN / f'{TRIPLE}-objdump'}",
        f"STRIP={CROSS_BIN / f'{TRIPLE}-strip'}",
        f"BUILD_CC={host_cc}",
        f"BUILD_CXX={host_cxx}",
        f"BUILD_AR={host_ar}",
        f"BUILD_NM={host_nm}",
        f"BUILD_STRIP={host_strip}",
    ]
    run(cmd, cwd=out_dir)
    run([make_bin, "-C", str(out_dir), MAKE_TARGET, f"JOBS={JOBS}"])
    return out_dir / "images" / IMAGE_SUBDIR


def stage_destdir(image_dir: pathlib.Path) -> None:
    jvm_root = DESTDIR / f"usr/lib/jvm/openjdk-{MAJOR}"
    if jvm_root.exists():
        shutil.rmtree(jvm_root)
    jvm_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(image_dir, jvm_root, symlinks=True)

    for extra in (jvm_root / "demo", jvm_root / "man", jvm_root / "lib/src.zip"):
        if extra.is_dir() and not extra.is_symlink():
            shutil.rmtree(extra)
        elif extra.exists() or extra.is_symlink():
            extra.unlink()

    default_link = DESTDIR / "usr/lib/jvm/default-jvm"
    if default_link.exists() or default_link.is_symlink():
        default_link.unlink()
    os.symlink(f"openjdk-{MAJOR}", default_link)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for tool in sorted((jvm_root / "bin").iterdir()):
        dst = usr_bin / tool.name
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        os.symlink(f"../lib/jvm/openjdk-{MAJOR}/bin/{tool.name}", dst)

    java_bin = jvm_root / "bin/java"
    libjvm_so = jvm_root / "lib/server/libjvm.so"
    if not java_bin.is_file() or java_bin.read_bytes()[:4] != b"\x00asm":
        raise SystemExit(f"Expected Wasm binary {java_bin}")
    if not libjvm_so.is_file() or libjvm_so.read_bytes()[:4] != b"\x00asm":
        raise SystemExit(f"Expected Wasm shared library {libjvm_so}")
    if FLAVOR == "jdk":
        javac_bin = jvm_root / "bin/javac"
        jni_h = jvm_root / "include/jni.h"
        if not javac_bin.is_file() or javac_bin.read_bytes()[:4] != b"\x00asm":
            raise SystemExit(f"Expected Wasm binary {javac_bin}")
        if not jni_h.is_file():
            raise SystemExit(f"Expected JNI header {jni_h}")

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    wasm_count = 0
    for p in sorted(DESTDIR.rglob("*")):
        if p.is_file() and not p.is_symlink():
            head = p.read_bytes()[:4]
            if head == b"\x00asm":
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
                wasm_count += 1
            elif head.startswith(b"#!"):
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    print(
        f"Staged OpenJDK {VERSION} ({FLAVOR}) -> {jvm_root} ({wasm_count} Wasm modules)",
        flush=True,
    )


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    image_dir = configure_and_build()
    stage_destdir(image_dir)


if __name__ == "__main__":
    main()
