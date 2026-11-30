#!/usr/bin/env python3
"""Cross-compile dynamic PIE OpenSSH 10.6p2 client utilities
(`/usr/bin/{ssh,scp,sftp,ssh-keygen,ssh-keyscan,ssh-add,ssh-agent}` and
`/etc/ssh/ssh_config`) for `wasm64-submilli-linux-musl`.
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

CLIENT_TOOLS = (
    "ssh",
    "scp",
    "sftp",
    "ssh-keygen",
    "ssh-keyscan",
    "ssh-add",
    "ssh-agent",
)


def main() -> None:
    if not (SYSROOT / "lib/libcrypto.so").exists():
        raise SystemExit(f"Missing {SYSROOT / 'lib/libcrypto.so'}; install openssl build_dep first")

    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    config_sub = SRC / "config.sub"
    if config_sub.is_file():
        text = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")

    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    cc = str(CROSS_BIN / f"{TRIPLE}-clang")
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = cc
    env["LD"] = cc
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["PKG_CONFIG_LIBDIR"] = str(SYSROOT / "lib/pkgconfig")
    env["PKG_CONFIG_PATH"] = str(SYSROOT / "lib/pkgconfig")
    env["CFLAGS"] = "-O2 -fPIC -mno-tail-call"
    env["CPPFLAGS"] = f"-I{SYSROOT / 'include'}"
    env["LDFLAGS"] = f"-L{SYSROOT / 'lib'} -Wl,-rpath,/usr/lib"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--sysconfdir=/etc/ssh",
            "--libexecdir=/usr/libexec",
            "--with-default-path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            f"--with-ssl-dir={SYSROOT}",
            f"--with-zlib={SYSROOT}",
            "--without-zlib-version-check",
            "--with-sandbox=no",
            "--disable-strip",
            "--disable-utmp",
            "--disable-utmpx",
            "--disable-wtmp",
            "--disable-wtmpx",
            "--disable-lastlog",
            "--disable-security-key",
            "--without-pam",
            "--without-selinux",
            "--without-audit",
            "--without-kerberos5",
            "--without-libedit",
            "ac_cv_func_getaddrinfo=yes",
            "ac_cv_func_arc4random=no",
            "ac_cv_func_arc4random_buf=no",
            "ac_cv_func_arc4random_uniform=no",
            "ac_cv_have_decl_O_NONBLOCK=yes",
            "ac_cv_file__dev_ptmx=yes",
            "ac_cv_file__dev_ptc=no",
            "openssh_cv_have_broken_snprintf=no",
            "openssh_cv_have_getpgrp_void=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}", *CLIENT_TOOLS], cwd=BUILD, env=env, check=True)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for tool in CLIENT_TOOLS:
        src_bin = BUILD / tool
        if not src_bin.is_file():
            raise SystemExit(f"Expected OpenSSH binary not built: {src_bin}")
        out_bin = usr_bin / tool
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
        out_bin.chmod(0o755)

    # Install default ssh_config
    etc_ssh = DESTDIR / "etc/ssh"
    etc_ssh.mkdir(parents=True, exist_ok=True)
    if (SRC / "ssh_config").is_file():
        dst_cfg = etc_ssh / "ssh_config"
        shutil.copy2(SRC / "ssh_config", dst_cfg)
        dst_cfg.chmod(0o644)

    ssh_bin = usr_bin / "ssh"
    scp_bin = usr_bin / "scp"
    print(
        f"Built OpenSSH 10.6p2 -> {ssh_bin} ({ssh_bin.stat().st_size} bytes), "
        f"{scp_bin} ({scp_bin.stat().st_size} bytes), {len(CLIENT_TOOLS)} client tools",
        flush=True,
    )


if __name__ == "__main__":
    main()
