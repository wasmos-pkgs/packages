#!/usr/bin/env python3
"""Cross-compile Perl 5.40.1 using `perl-cross 1.6.1` for `wasm64-submilli-linux-musl`
-> `$WASMOS_DESTDIR/usr/{bin/perl,lib/perl5}`.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import subprocess
import urllib.request

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"

PERL_CROSS_URL = "https://github.com/arsv/perl-cross/releases/download/1.6.1/perl-cross-1.6.1.tar.gz"
PERL_CROSS_SHA256 = "b5f4b4457bbd7be37adac8ee423beedbcdba8963a85f79770f5e701dabc5550f"


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch_perl_cross(cache_dir: pathlib.Path) -> pathlib.Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / "perl-cross-1.6.1.tar.gz"
    if not archive.is_file() or sha256_file(archive) != PERL_CROSS_SHA256:
        print(f"Downloading {PERL_CROSS_URL} -> {archive}", flush=True)
        urllib.request.urlretrieve(PERL_CROSS_URL, archive)
    actual = sha256_file(archive)
    if actual != PERL_CROSS_SHA256:
        raise SystemExit(f"SHA-256 mismatch for perl-cross: expected {PERL_CROSS_SHA256}, got {actual}")
    return archive


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    work_src = BUILD / "src"
    shutil.copytree(SRC, work_src)

    cache_dir = BUILD.parents[1] / "_downloads"
    pc_archive = fetch_perl_cross(cache_dir)
    subprocess.run(
        ["tar", "-xzf", str(pc_archive), "-C", str(work_src), "--strip-components=1"],
        check=True,
    )

    # Teach perl-cross's cnf/config.sub about wasm64, make BSD sed happy on macOS,
    # and use pure C compile-time sizeof probing instead of ELF-only `readelf`.
    config_sub = work_src / "cnf/config.sub"
    if config_sub.is_file():
        text = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")
    for sh_file in (work_src / "cnf").glob("*.sh"):
        sh_text = sh_file.read_text(encoding="utf-8", errors="replace")
        if r"\s" in sh_text:
            sh_file.write_text(sh_text.replace(r"\s", "[[:space:]]"), encoding="utf-8")
    tool_sh = work_src / "cnf/configure_tool.sh"
    if tool_sh.is_file():
        tool_sh.write_text(
            tool_sh.read_text(encoding="utf-8").replace(
                'whichprog readelf READELF readelf || die "Cannot find readelf"',
                'whichprog readelf READELF readelf || true',
            ),
            encoding="utf-8",
        )
    type_sh = work_src / "cnf/configure_type.sh"
    if type_sh.is_file():
        t_text = type_sh.read_text(encoding="utf-8")
        old_fn = """\tif not try_readelf --syms > try.out 2>>$cfglog; then
\t\tresult 'unknown'
\t\tdie "Cannot determine sizeof($2), use -D${1}size="
\t\treturn
\tfi

\tresult=`grep foo try.out | sed -r -e 's/.*: [0-9]+ +//' -e 's/ .*//' -e 's/^0+//g'`"""
        new_fn = """\tresult=''
\tfor _sz in 1 2 4 8 16 12; do
\t\ttry_start
\t\ttry_includes $3
\t\ttry_add "typedef char _check_sz[(sizeof($2) == $_sz) ? 1 : -1];"
\t\tif try_compile; then
\t\t\tresult="$_sz"
\t\t\tbreak
\t\tfi
\tdone"""
        if old_fn not in t_text:
            raise SystemExit(f"Expected checksize readelf block not found in {type_sh}")
        type_sh.write_text(t_text.replace(old_fn, new_fn, 1), encoding="utf-8")

    # Fix perl-cross 1.6.1 `--all-static` bug: `$(static_modules)` invoked
    # `LINKTYPE=static static` without `pm_to_blib`, skipping `.pm` installation
    # for all statically linked XS modules (POSIX, Fcntl, Cwd, Data::Dumper, ...).
    makefile = work_src / "Makefile"
    if makefile.is_file():
        m_text = makefile.read_text(encoding="utf-8")
        if "LINKTYPE=static static\n" in m_text:
            makefile.write_text(
                m_text.replace("LINKTYPE=static static\n", "LINKTYPE=static static pm_to_blib\n", 1),
                encoding="utf-8",
            )

    # Build a clean static-extensions Perl (all standard extensions linked into
    # /usr/bin/perl so zero .so DynaLoader quirks and fast startup!).
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    host_cc = shutil.which("cc") or shutil.which("gcc") or "/usr/bin/cc"
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"

    configure_cmd = [
        "sh",
        "./configure",
        f"--target={TRIPLE}",
        "--prefix=/usr",
        f"--host-cc={host_cc}",
        "--host-set-byteorder=12345678",
        "--host-set-d_nanosleep=define",
        f"--with-cc={CROSS_BIN / f'{TRIPLE}-clang'}",
        f"--with-cpp={CROSS_BIN / f'{TRIPLE}-clang'} -E",
        f"--with-ranlib={CROSS_BIN / f'{TRIPLE}-ranlib'}",
        f"--with-objdump={CROSS_BIN / f'{TRIPLE}-objdump'}",
        f"-Dar={CROSS_BIN / f'{TRIPLE}-ar'}",
        f"-Dcpprun={CROSS_BIN / f'{TRIPLE}-clang'} -E",
        f"-Dcppstdin={CROSS_BIN / f'{TRIPLE}-clang'} -E",
        f"-Dusrinc={TOOLCHAIN / 'sysroot/include'}",
        "-Dbyteorder=12345678",
        "-Dd_perl_lc_all_uses_name_value_pairs=undef",
        "-Dd_perl_lc_all_separator=define",
        '-Dperl_lc_all_separator=";"',
        "-Dd_perl_lc_all_category_positions_init=define",
        "-Dperl_lc_all_category_positions_init={ LC_CTYPE, LC_NUMERIC, LC_TIME, LC_COLLATE, LC_MONETARY, LC_MESSAGES }",
        "--all-static",
        "-Dosname=linux",
        "-Dmyhostname=wasmos",
        "-Dmydomain=.local",
        "-Dcf_by=wasmos",
        "-Dccflags=-O2 -fno-strict-aliasing -fwrapv -mno-tail-call -D_GNU_SOURCE",
        "-Dldflags=-Wl,--allow-multiple-definition",
        "-Dlddlflags=-shared",
        "--disable-mod=ext/ODBM_File,ext/NDBM_File,ext/GDBM_File,cpan/DB_File,ext/Sys-Syslog,ext/IPC-SysV,ext/XS-APItest,ext/XS-Typemap",
    ]
    subprocess.run(configure_cmd, cwd=work_src, env=env, check=True)
    subprocess.run(["make", f"-j{JOBS}"], cwd=work_src, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install.perl"], cwd=work_src, env=env, check=True)

    # Drop POD docs/manpages to keep the package slim.
    for pod in list(DESTDIR.rglob("*.pod")):
        pod.unlink()

    # Replace hardlinks (e.g. perlthanks -> perlbug) with symlinks because
    # WasmOS tmpfs does not implement link(2) hardlinks.
    seen_inodes: dict[tuple[int, int], pathlib.Path] = {}
    for p in sorted(DESTDIR.rglob("*"), key=lambda x: (len(x.name), str(x))):
        if p.is_file() and not p.is_symlink():
            st = p.lstat()
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in seen_inodes:
                    target = os.path.relpath(seen_inodes[key], p.parent)
                    p.unlink()
                    p.symlink_to(target)
                else:
                    seen_inodes[key] = p

    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            magic = p.read_bytes()[:4]
            if magic == b"\x00asm":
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
            elif magic.startswith(b"#!"):
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    perl_bin = DESTDIR / "usr/bin/perl"
    if not perl_bin.is_file():
        raise SystemExit(f"Missing expected binary: {perl_bin}")
    print(f"Built Perl 5.40.1 -> {perl_bin} ({perl_bin.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
