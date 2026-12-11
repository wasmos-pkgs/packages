#!/usr/bin/env python3
"""Cross-compile PostgreSQL 19.0 (server, clients, contrib extensions, and libpq)
for `wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/lib/postgresql/19`
with `/usr/bin/*` and `/usr/lib/libpq.so*` symlinks.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

PG_MAJOR = "19"
PG_VERSION = "19.0"
PREFIX = f"/usr/lib/postgresql/{PG_MAJOR}"
PKG_DIR = pathlib.Path(__file__).resolve().parent
PATCH_DIR = PKG_DIR / "patches"

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
SYSROOT = pathlib.Path(os.environ["WASMOS_SYSROOT"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"


def symlink_force(target: str, link: pathlib.Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    os.symlink(target, link)


def apply_patches() -> None:
    for patch_file in sorted(PATCH_DIR.glob("*.patch")):
        print(f"Applying {patch_file.name}", flush=True)
        subprocess.run(
            ["patch", "-p1", "-i", str(patch_file)],
            cwd=SRC,
            check=True,
        )


def find_host_zic() -> str:
    for cand in (
        shutil.which("zic"),
        "/usr/sbin/zic",
        "/sbin/zic",
        "/usr/bin/zic",
    ):
        if cand and pathlib.Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    raise SystemExit("Host `zic` timezone compiler not found (checked PATH, /usr/sbin/zic, /sbin/zic)")


def main() -> None:
    for required_lib in ("libz.so", "libcrypto.so", "libssl.so", "libzstd.so"):
        if not (SYSROOT / "lib" / required_lib).exists():
            raise SystemExit(
                f"Missing {SYSROOT / 'lib' / required_lib}; install build_deps first"
            )

    apply_patches()

    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    config_sub = SRC / "config/config.sub"
    if config_sub.is_file():
        text = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")

    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "config/config.guess")], text=True
    ).strip()
    cc = str(CROSS_BIN / f"{TRIPLE}-clang")
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    zic_bin = find_host_zic()

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = cc
    env["CXX"] = str(CROSS_BIN / f"{TRIPLE}-clang++")
    env["CPP"] = str(CROSS_BIN / f"{TRIPLE}-cpp")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["PKG_CONFIG_LIBDIR"] = str(SYSROOT / "lib/pkgconfig")
    env["PKG_CONFIG_PATH"] = str(SYSROOT / "lib/pkgconfig")
    env["CFLAGS"] = "-O2 -fPIC -mno-tail-call"
    env["CPPFLAGS"] = f"-I{SYSROOT / 'include'}"
    env["LDFLAGS"] = (
        f"-L{SYSROOT / 'lib'} "
        "-Wl,-z,stack-size=8388608 "
        f"-Wl,-rpath,{PREFIX}/lib "
        "-Wl,-rpath,/usr/lib"
    )
    env["ZIC"] = zic_bin

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            f"--prefix={PREFIX}",
            "--disable-rpath",
            "--with-openssl",
            "--with-zstd",
            "--without-readline",
            "--without-icu",
            "--without-ldap",
            "--without-pam",
            "--without-bonjour",
            "--without-selinux",
            "--without-systemd",
            "--without-libxml",
            "--without-libxslt",
            "--without-lz4",
            "--without-perl",
            "--without-python",
            "--without-tcl",
            "--without-llvm",
            "ac_cv_func_dlopen=yes",
            "ac_cv_search_dlopen=none required",
            "pgac_cv_prog_cc_LDFLAGS_EX_BE__Wl___export_dynamic=yes",
            "pgac_cv_prog_cc_LDFLAGS__Wl___as_needed=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )

    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"-j{JOBS}", "-C", "contrib"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)
    subprocess.run(
        ["make", f"DESTDIR={DESTDIR}", "-C", "contrib", "install"],
        cwd=BUILD,
        env=env,
        check=True,
    )

    pg_root = DESTDIR / PREFIX.lstrip("/")
    pg_bin = pg_root / "bin"
    pg_lib = pg_root / "lib"

    # Drop documentation/man pages to keep the runtime package compact.
    for extra in (pg_root / "share/doc", pg_root / "share/man"):
        if extra.is_dir() and not extra.is_symlink():
            shutil.rmtree(extra)

    # Expose binaries in /usr/bin -> ../lib/postgresql/<major>/bin/*
    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for tool in sorted(pg_bin.iterdir()):
        if tool.is_file() or tool.is_symlink():
            symlink_force(f"../lib/postgresql/{PG_MAJOR}/bin/{tool.name}", usr_bin / tool.name)

    # Expose libpq and ecpg shared libraries & pkg-config files in /usr/lib
    usr_lib = DESTDIR / "usr/lib"
    usr_lib.mkdir(parents=True, exist_ok=True)
    for lib in sorted(pg_lib.iterdir()):
        if lib.name.startswith(("libpq.so", "libecpg", "libpgtypes.so")):
            symlink_force(f"postgresql/{PG_MAJOR}/lib/{lib.name}", usr_lib / lib.name)

    pg_pc = pg_lib / "pkgconfig"
    if pg_pc.is_dir():
        usr_pc = usr_lib / "pkgconfig"
        usr_pc.mkdir(parents=True, exist_ok=True)
        for pc in sorted(pg_pc.glob("*.pc")):
            symlink_force(f"../postgresql/{PG_MAJOR}/lib/pkgconfig/{pc.name}", usr_pc / pc.name)

    # Verify expected binaries and shared modules exist and are Wasm modules.
    for rel in (
        "bin/postgres",
        "bin/initdb",
        "bin/pg_ctl",
        "bin/psql",
        "bin/pg_dump",
        "bin/pg_restore",
        "lib/libpq.so.5",
        "lib/plpgsql.so",
    ):
        target = pg_root / rel
        if not target.exists():
            raise SystemExit(f"Expected PostgreSQL artifact missing: {target}")
        real = target.resolve()
        if real.read_bytes()[:4] != b"\x00asm":
            raise SystemExit(f"Expected Wasm binary for {target}")

    # Strip debug sections while preserving WasmOS dynamic-linking and fork sections.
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

    postgres_bin = pg_bin / "postgres"
    psql_bin = pg_bin / "psql"
    print(
        f"Built PostgreSQL {PG_VERSION} -> {postgres_bin} ({postgres_bin.stat().st_size} bytes), "
        f"{psql_bin} ({psql_bin.stat().st_size} bytes), {wasm_count} Wasm modules",
        flush=True,
    )


if __name__ == "__main__":
    main()
