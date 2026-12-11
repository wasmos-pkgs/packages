#!/usr/bin/env python3
"""Repackage the pinned `rustc-*-linux-wasm64.tar.zst` release from
`wasmos-pkgs/toolchain` into `$WASMOS_DESTDIR/usr/{bin,lib/rustlib,share/wasmos}`
and stage patched foundational crates (`libc`, `linux-raw-sys`, `rustix`, `cc`)
under `/usr/share/wasmos/crates/` for zero-config self-hosted `cargo` builds.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import toml_loader as tomllib  # noqa: E402

BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TRIPLE = "wasm64-submilli-linux-musl"


def load_fetch_module():
    spec = importlib.util.spec_from_file_location(
        "fetch_toolchain", REPO_ROOT / "scripts/fetch-toolchain.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def extract_local_zst(archive: pathlib.Path, dest: pathlib.Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    zstd_proc = subprocess.Popen(["zstd", "-dc", str(archive)], stdout=subprocess.PIPE)
    assert zstd_proc.stdout is not None
    tar_proc = subprocess.Popen(["tar", "-xf", "-", "-C", str(dest)], stdin=zstd_proc.stdout)
    zstd_proc.stdout.close()
    if tar_proc.wait() != 0 or zstd_proc.wait() != 0:
        raise SystemExit(f"Failed to extract {archive}")


def fetch_crate(name: str, version: str, work_dir: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
    if dst.exists():
        shutil.rmtree(dst)
    work_dir.mkdir(parents=True, exist_ok=True)
    archive = work_dir / f"{name}-{version}.crate"
    if not archive.is_file():
        url = f"https://static.crates.io/crates/{name}/{name}-{version}.crate"
        print(f"Downloading {url}", flush=True)
        urllib.request.urlretrieve(url, archive)
    extract_tmp = work_dir / f"_extract-{name}-{version}"
    if extract_tmp.exists():
        shutil.rmtree(extract_tmp)
    extract_tmp.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tf:
        tf.extractall(extract_tmp)
    extracted = extract_tmp / f"{name}-{version}"
    if not extracted.is_dir():
        raise SystemExit(f"Expected crate directory {extracted}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(extracted), str(dst))
    shutil.rmtree(extract_tmp, ignore_errors=True)
    return dst


def replace_once(path: pathlib.Path, old: str, new: str, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    if new in text:
        return
    if old not in text:
        raise SystemExit(f"Patch pattern not found for {label} in {path}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def patch_libc_0_2_191(crate_dir: pathlib.Path) -> None:
    replace_once(
        crate_dir / "build.rs",
        '    let only_v1_2_on_musl = target_arch == "loongarch64"\n'
        '        || target_arch == "hexagon"\n',
        '    let only_v1_2_on_musl = target_arch == "loongarch64"\n'
        '        || target_arch == "hexagon"\n'
        '        || target_arch == "wasm64"\n',
        "libc build.rs only_v1_2_on_musl",
    )
    replace_once(
        crate_dir / "src/primitives.rs",
        'if #[cfg(all(target_arch = "aarch64", not(target_os = "windows")))] {',
        'if #[cfg(all(any(target_arch = "aarch64", target_arch = "wasm64"), not(target_os = "windows")))] {',
        "libc primitives.rs __int128",
    )
    linux_mod = crate_dir / "src/unix/linux_like/linux/mod.rs"
    ltext = linux_mod.read_text(encoding="utf-8")
    old_block = (
        '            target_arch = "aarch64",\n'
        '            target_arch = "riscv64",\n'
        '            target_arch = "riscv32",\n'
        '            target_arch = "loongarch64"\n'
    )
    new_block = (
        '            target_arch = "aarch64",\n'
        '            target_arch = "riscv64",\n'
        '            target_arch = "riscv32",\n'
        '            target_arch = "loongarch64",\n'
        '            target_arch = "wasm64"\n'
    )
    if ltext.count(old_block) < 2:
        raise SystemExit(f"Expected >= 2 arch align blocks in {linux_mod}, found {ltext.count(old_block)}")
    linux_mod.write_text(ltext.replace(old_block, new_block), encoding="utf-8")

    aarch64_mod = crate_dir / "src/unix/linux_like/linux/musl/b64/aarch64/mod.rs"
    replace_once(
        aarch64_mod,
        "    #[repr(align(16))]\n    pub struct mcontext_t {\n",
        "    #[cfg(not(target_arch = \"wasm64\"))]\n"
        "    #[repr(align(16))]\n"
        "    pub struct mcontext_t {\n",
        "libc aarch64 mcontext_t cfg",
    )
    replace_once(
        aarch64_mod,
        "        __reserved: Padding<[u64; 512]>,\n    }\n",
        "        __reserved: Padding<[u64; 512]>,\n"
        "    }\n\n"
        "    #[cfg(target_arch = \"wasm64\")]\n"
        "    pub struct mcontext_t {\n"
        "        pub sp: c_ulong,\n"
        "        pub pc: c_ulong,\n"
        "        pub fault_address: c_ulong,\n"
        "        __reserved: Padding<[c_ulong; 5]>,\n"
        "    }\n",
        "libc wasm64 mcontext_t",
    )
    replace_once(
        aarch64_mod,
        "pub const MINSIGSTKSZ: size_t = 6144;\npub const SIGSTKSZ: size_t = 12288;\n",
        "#[cfg(not(target_arch = \"wasm64\"))]\n"
        "pub const MINSIGSTKSZ: size_t = 6144;\n"
        "#[cfg(not(target_arch = \"wasm64\"))]\n"
        "pub const SIGSTKSZ: size_t = 12288;\n"
        "#[cfg(target_arch = \"wasm64\")]\n"
        "pub const MINSIGSTKSZ: size_t = 2048;\n"
        "#[cfg(target_arch = \"wasm64\")]\n"
        "pub const SIGSTKSZ: size_t = 8192;\n",
        "libc wasm64 sigstksz",
    )
    replace_once(
        aarch64_mod,
        "pub const SYS_process_vm_writev: c_long = 271;\n",
        "pub const SYS_process_vm_writev: c_long = 271;\n"
        "#[cfg(target_arch = \"wasm64\")]\n"
        "pub const SYS_riscv_hwprobe: c_long = 258;\n"
        "#[cfg(target_arch = \"wasm64\")]\n"
        "pub const SYS_riscv_flush_icache: c_long = 259;\n",
        "libc wasm64 riscv syscalls",
    )
    replace_once(
        crate_dir / "src/unix/linux_like/linux/musl/b64/mod.rs",
        'if #[cfg(target_arch = "aarch64")] {',
        'if #[cfg(any(target_arch = "aarch64", target_arch = "wasm64"))] {',
        "libc musl b64 mod.rs",
    )
    replace_once(
        crate_dir / "src/unix/linux_like/linux/musl/mod.rs",
        '        target_arch = "loongarch64",\n',
        '        target_arch = "loongarch64",\n        target_arch = "wasm64",\n',
        "libc musl mod.rs b64",
    )


def patch_linux_raw_sys(crate_dir: pathlib.Path) -> None:
    lib_rs = crate_dir / "src/lib.rs"
    text = lib_rs.read_text(encoding="utf-8")
    if 'target_arch = "wasm64"' not in text:
        new_text = text.replace(
            'target_arch = "aarch64"',
            'any(target_arch = "aarch64", target_arch = "wasm64")',
        )
        if new_text == text:
            raise SystemExit(f"Failed to patch linux-raw-sys at {lib_rs}")
        lib_rs.write_text(new_text, encoding="utf-8")


def patch_rustix(crate_dir: pathlib.Path) -> None:
    replace_once(
        crate_dir / "src/ioctl/linux.rs",
        '    target_arch = "csky"\n',
        '    target_arch = "csky",\n    target_arch = "wasm64"\n',
        f"rustix ioctl ({crate_dir.name})",
    )
    c_rs = crate_dir / "src/backend/libc/c.rs"
    if c_rs.is_file():
        ctext = c_rs.read_text(encoding="utf-8")
        old_c = 'all(target_arch = "loongarch64", target_env = "musl")'
        if old_c in ctext and 'target_arch = "wasm64"' not in ctext:
            c_rs.write_text(
                ctext.replace(
                    old_c,
                    f'{old_c},\n        all(target_arch = "wasm64", target_env = "musl")',
                ),
                encoding="utf-8",
            )
    build_rs = crate_dir / "build.rs"
    if build_rs.is_file():
        replace_once(
            build_rs,
            "        || miri\n",
            '        || miri\n        || arch == "wasm64"\n',
            f"rustix build.rs ({crate_dir.name})",
        )


def patch_cc(crate_dir: pathlib.Path) -> None:
    replace_once(
        crate_dir / "src/lib.rs",
        '                        && target.arch != "wasm64",\n',
        '                        && (target.arch != "wasm64" || target.os == "linux"),\n',
        "cc PIC on wasm64-linux",
    )
    replace_once(
        crate_dir / "src/target/generated.rs",
        '    ("wasm64-unknown-emscripten", "wasm64-unknown-emscripten"),\n',
        '    ("wasm64-submilli-linux-musl", "wasm64-submilli-linux-musl"),\n'
        '    ("wasm64-unknown-emscripten", "wasm64-unknown-emscripten"),\n',
        "cc generated.rs wasm64-submilli-linux-musl",
    )


def normalize_crate_perms(root: pathlib.Path) -> None:
    for p in root.rglob("*"):
        if p.is_symlink():
            continue
        if p.is_dir():
            p.chmod(0o755)
        elif p.is_file():
            p.chmod(0o644)


def stage_compat_crates(crates_root: pathlib.Path, dl_dir: pathlib.Path) -> None:
    crates_root.mkdir(parents=True, exist_ok=True)

    libc_dir = fetch_crate("libc", "0.2.191", dl_dir, crates_root / "libc")
    patch_libc_0_2_191(libc_dir)

    for suffix, ver in (("0.4", "0.4.15"), ("0.11", "0.11.0"), ("0.12", "0.12.1")):
        lrs_dir = fetch_crate("linux-raw-sys", ver, dl_dir, crates_root / f"linux-raw-sys-{suffix}")
        patch_linux_raw_sys(lrs_dir)

    for suffix, ver in (("0.38", "0.38.44"), ("1", "1.1.6")):
        rx_dir = fetch_crate("rustix", ver, dl_dir, crates_root / f"rustix-{suffix}")
        patch_rustix(rx_dir)

    cc_dir = fetch_crate("cc", "1.13.0", dl_dir, crates_root / "cc")
    patch_cc(cc_dir)

    normalize_crate_perms(crates_root)


def main() -> None:
    cfg = tomllib.loads((REPO_ROOT / "toolchain.toml").read_text(encoding="utf-8"))["toolchain"]
    repo = str(cfg["repo"])
    tag = str(cfg["rustc"])
    release = str(cfg.get("release") or tag)
    asset = f"{tag}-linux-wasm64.tar.zst"

    unpacked = BUILD / "unpacked"
    if unpacked.exists():
        shutil.rmtree(unpacked)

    local_dir = os.environ.get("WASMOS_LOCAL_TC_DIST", "").strip()
    if local_dir and (pathlib.Path(local_dir) / asset).is_file():
        extract_local_zst(pathlib.Path(local_dir) / asset, unpacked)
    else:
        fetch_tc = load_fetch_module()
        cache_dir = REPO_ROOT / "build/_toolchain-cache"
        fetch_tc.fetch_and_extract(repo, release, asset, cache_dir, unpacked)

    src_rustc = unpacked / "bin/rustc"
    src_rustlib = unpacked / "lib/rustlib" / TRIPLE / "lib"
    if not src_rustc.is_file() or src_rustc.read_bytes()[:4] != b"\x00asm":
        raise SystemExit(f"Invalid wasm64 rustc binary at {src_rustc}")
    if not src_rustlib.is_dir():
        raise SystemExit(f"Missing target stdlib at {src_rustlib}")

    dst_rustc = DESTDIR / "usr/bin/rustc"
    dst_rustc.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_rustc, dst_rustc)
    dst_rustc.chmod(0o755)

    dst_rustlib = DESTDIR / "usr/lib/rustlib" / TRIPLE / "lib"
    shutil.copytree(src_rustlib, dst_rustlib, symlinks=True, dirs_exist_ok=True)

    src_libc = unpacked / "share/wasmos/libc"
    if src_libc.is_dir():
        dst_libc = DESTDIR / "usr/share/wasmos/libc"
        shutil.copytree(src_libc, dst_libc, symlinks=True, dirs_exist_ok=True)
        normalize_crate_perms(dst_libc)

    stage_compat_crates(DESTDIR / "usr/share/wasmos/crates", BUILD / "crate-downloads")

    print(f"Packaged rustc ({tag}) -> {dst_rustc} ({dst_rustc.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
