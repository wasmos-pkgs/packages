#!/usr/bin/env python3
"""Cross-compile dynamic PIE procps-ng 4.0.7 (`ps`, `pgrep`, `pkill`, `pidof`,
`pidwait`, `top`, `free`, `uptime`, `vmstat`, `watch`, `pmap`, `pwdx`) for
`wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/bin/`.

libproc2 is linked in statically so the package ships executables only; `top`
and `watch` link the shared `libncursesw.so.6` from the `ncurses` package.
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
VERSION = "4.0.7"

# Installed name -> make target. `kill` (BusyBox and every shell have one), `w`
# (musl keeps no utmp), `sysctl`, `tload`, `slabtop` and `hugetop` are left out.
PROGRAMS = {
    "ps": "src/ps/pscommand",
    "pgrep": "src/pgrep",
    "pkill": "src/pkill",
    "pidof": "src/pidof",
    "pidwait": "src/pidwait",
    "top": "src/top/top",
    "free": "src/free",
    "uptime": "src/uptime",
    "vmstat": "src/vmstat",
    "watch": "src/watch",
    "pmap": "src/pmap",
    "pwdx": "src/pwdx",
}


def main() -> None:
    if not (SYSROOT / "lib/libncursesw.so").exists():
        raise SystemExit(f"Missing {SYSROOT / 'lib/libncursesw.so'}; install ncurses build_dep first")

    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    # ps keeps its option style in a global `unsigned personality`, which an ELF link
    # lets shadow libc's personality(); wasm-ld refuses a data symbol of a function's
    # name, so rename the variable (nothing in procps calls personality()).
    env["CFLAGS"] = "-O2 -mno-tail-call -Dpersonality=ps_personality"
    env["LDFLAGS"] = f"-L{SYSROOT / 'lib'} -Wl,-rpath,/usr/lib"
    # Skip pkg-config: the build host's must not answer for the wasm64 sysroot.
    env["PKG_CONFIG_LIBDIR"] = str(BUILD / "no-pkgconfig")
    env.pop("PKG_CONFIG_PATH", None)
    env["NCURSES_CFLAGS"] = f"-I{SYSROOT / 'include/ncursesw'}"
    env["NCURSES_LIBS"] = "-lncursesw"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--bindir=/usr/bin",
            "--sbindir=/usr/bin",
            "--disable-shared",
            "--enable-static",
            "--disable-nls",
            "--disable-rpath",
            "--disable-kill",
            "--disable-w",
            "--disable-numa",
            "--disable-harden-flags",
            "--without-systemd",
            "--without-elogind",
            "--with-ncurses",
            "ac_cv_func_malloc_0_nonnull=yes",
            "ac_cv_func_realloc_0_nonnull=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}", *PROGRAMS.values()], cwd=BUILD, env=env, check=True)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for name, target in PROGRAMS.items():
        src_bin = BUILD / target
        if not src_bin.is_file():
            raise SystemExit(f"Missing expected procps-ng binary: {src_bin}")
        out_bin = usr_bin / name
        shutil.copy2(src_bin, out_bin)
        subprocess.run(
            [
                strip_bin,
                "--strip-debug",
                "--keep-section=dylink.0",
                "--keep-section=submilli.target",
                "--keep-section=submilli.fork_exports",
                "--keep-section=name",
                str(out_bin),
            ],
            check=True,
        )
        if b"dylink.0" not in out_bin.read_bytes()[:256]:
            raise SystemExit(f"Expected /usr/bin/{name} to contain a dylink.0 section (dynamic PIE)")
        out_bin.chmod(0o755)
    print(f"Built procps-ng {VERSION} -> /usr/bin/{{{','.join(PROGRAMS)}}}", flush=True)


if __name__ == "__main__":
    main()
