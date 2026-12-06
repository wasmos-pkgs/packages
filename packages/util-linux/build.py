#!/usr/bin/env python3
"""Cross-compile dynamic PIE util-linux 2.41.6 process and scripting utilities
(`prlimit`, `setsid`, `setpgid`, `flock`, `getopt`, `taskset`, `ionice`,
`renice`, `choom`, `waitpid`, `fallocate`, `column`, `rev`, `mcookie`) for
`wasm64-submilli-linux-musl` -> `$WASMOS_DESTDIR/usr/bin/`.

`--disable-all-programs` cannot be undone per program for most of these (their
`UL_BUILD_INIT` default overrides `--enable-<name>`), so configure keeps its
defaults minus the libraries and optional dependencies, and `make` builds only
the programs below. libsmartcols, which `prlimit` and `column` need, is linked
in statically so the package ships executables only.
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
VERSION = "2.41.6"

# `kill` is left out: BusyBox and every shell already provide it. `chrt` is left
# out: musl's sched_getscheduler and sched_setscheduler always fail with ENOSYS.
PROGRAMS = (
    "prlimit",
    "setsid",
    "setpgid",
    "flock",
    "getopt",
    "taskset",
    "ionice",
    "renice",
    "choom",
    "waitpid",
    "fallocate",
    "column",
    "rev",
    "mcookie",
)


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    build_triplet = subprocess.check_output(
        ["sh", str(SRC / "config/config.guess")], text=True
    ).strip()

    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -mno-tail-call"
    # The build host's pkg-config must not leak host libraries (libcap-ng, libeconf...) in.
    env["PKG_CONFIG_LIBDIR"] = str(BUILD / "no-pkgconfig")
    env.pop("PKG_CONFIG_PATH", None)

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
            "--disable-asciidoc",
            "--disable-poman",
            "--disable-bash-completion",
            "--disable-makeinstall-chown",
            "--disable-makeinstall-setuid",
            "--disable-libuuid",
            "--disable-libblkid",
            "--disable-libmount",
            "--disable-libfdisk",
            "--disable-liblastlog2",
            "--disable-pam-lastlog2",
            "--without-python",
            "--without-systemd",
            "--without-udev",
            "--without-ncursesw",
            "--without-ncurses",
            "--without-tinfo",
            "--without-readline",
            "--without-cap-ng",
            "--without-libz",
            "--without-libmagic",
            "--without-econf",
            "--without-selinux",
            "--without-audit",
            "--without-user",
            "--without-btrfs",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}", *PROGRAMS], cwd=BUILD, env=env, check=True)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for prog in PROGRAMS:
        src_bin = BUILD / prog
        if not src_bin.is_file():
            raise SystemExit(f"Missing expected util-linux binary: {src_bin}")
        out_bin = usr_bin / prog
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
            raise SystemExit(f"Expected /usr/bin/{prog} to contain a dylink.0 section (dynamic PIE)")
        out_bin.chmod(0o755)
    print(f"Built util-linux {VERSION} -> /usr/bin/{{{','.join(PROGRAMS)}}}", flush=True)


if __name__ == "__main__":
    main()
