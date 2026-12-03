#!/usr/bin/env python3
"""Cross-compile PCRE2 10.49 for `wasm64-submilli-linux-musl`, with its JIT.

`libpcre2-8`, `-16`, `-32` and `-posix` (shared and static), headers, `pcre2-config`, the
`.pc` files, `pcre2grep` and `pcre2test`.

The library is WebAssembly. Its JIT, sljit, is a code generator that can target any CPU it
has a backend for: here it emits RV64GC into memory mapped executable, and the kernel runs
that code with its interpreter (wasmos `docs/abi.md` section 12). `pcre2_jit_match` enters
it through a gate; the code calls PCRE2's C helpers through their function-table indices.
`sljitConfigPre.h` names the target; sljit itself is not changed.

Not linked with `--dyncall-may-fork`: nothing under generated code forks unless a callout
the program installs does, and that program can link with the flag itself.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"
VERSION = "10.49"
LIBS = ("libpcre2-8.so.0", "libpcre2-16.so.0", "libpcre2-32.so.0", "libpcre2-posix.so.3")


# pcre2grep runs the program of a callout script (`(?C"/bin/echo|...")`) with `fork` and
# `execv`. The callout is called from the pattern's code, which under the JIT is RV64 code,
# and a `fork` under RV64 code needs every loaded module linked with `--dyncall-may-fork`,
# libc included (wasmos `docs/abi.md` section 12.6), which the published libc is not. Starting
# a program needs no copy of the process: `posix_spawn` does the same with `SYS_spawn`
# (section 9). `execv` does not search PATH and neither does `posix_spawn`; a program that
# cannot be started fails the callout either way.
#
# Temporary: the `fork` should work. Linear SUB-2622 tracks making it work and reverting
# this patch: drop GREP_* and the pcre2grep.c step of patch_source, and bump the revision.
GREP_FORK = """pid = fork();
if (pid == 0)
  {
  (void)execv(argsvector[0], argsvector);
  /* Control gets here if there is an error, e.g. a non-existent program */
  exit(1);
  }
else if (pid > 0)
  {
  (void)waitpid(pid, &result, 0);
  }
"""
GREP_SPAWN = """/* wasmos: posix_spawn, not fork, so that a callout under JIT code can run it (SUB-2622). */
if (posix_spawn(&pid, argsvector[0], NULL, NULL, argsvector, environ) != 0)
  result = 1;
else
  (void)waitpid(pid, &result, 0);
"""
GREP_INCLUDE = "#include <sys/wait.h>\n"
GREP_INCLUDES = "#include <sys/wait.h>\n#include <spawn.h>\nextern char **environ;\n"


def patch_source() -> None:
    config_sub = SRC / "config.sub"
    text = config_sub.read_text(encoding="utf-8", errors="replace")
    if "wasm64" not in text:
        config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")
    shutil.copy2(PKG_DIR / "sljitConfigPre.h", SRC / "deps/sljit/sljit_src/sljitConfigPre.h")

    grep = SRC / "src/pcre2grep.c"
    text = grep.read_text(encoding="utf-8")
    if "posix_spawn(" not in text:
        for old, new in ((GREP_FORK, GREP_SPAWN), (GREP_INCLUDE, GREP_INCLUDES)):
            if text.count(old) != 1:
                raise SystemExit(f"pcre2grep.c: expected one {old.splitlines()[0]!r}")
            text = text.replace(old, new)
        grep.write_text(text, encoding="utf-8")


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)
    patch_source()

    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -fPIC -DSLJIT_HAVE_CONFIG_PRE=1"
    env["LDFLAGS"] = "-Wl,-rpath,/usr/lib"

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            f"--build={build_triplet}",
            f"--host={TRIPLE}",
            "--prefix=/usr",
            "--libdir=/usr/lib",
            "--includedir=/usr/include",
            "--enable-shared",
            "--enable-static",
            "--with-gnu-ld",
            # `yes`, not `auto`: the check for `auto` asks sljit about the build machine.
            "--enable-jit",
            "--enable-pcre2-16",
            "--enable-pcre2-32",
            "--disable-pcre2grep-libz",
            "--disable-pcre2grep-libbz2",
            "--disable-pcre2test-libedit",
            "--disable-pcre2test-libreadline",
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    config_h = (BUILD / "src/config.h").read_text(encoding="utf-8")
    if "#define SUPPORT_JIT" not in config_h:
        raise SystemExit("configure did not enable the JIT")
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()
    for extra in (DESTDIR / "usr/share/man", DESTDIR / "usr/share/doc"):
        if extra.exists():
            shutil.rmtree(extra)
    for lib in LIBS:
        if not (DESTDIR / "usr/lib" / lib).exists():
            raise SystemExit(f"Expected shared library /usr/lib/{lib} was not built")
    for tool in ("pcre2grep", "pcre2test"):
        if not (DESTDIR / "usr/bin" / tool).is_file():
            raise SystemExit(f"Expected /usr/bin/{tool} was not built")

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
            elif p.name == "pcre2-config":
                p.chmod(0o755)
            else:
                p.chmod(0o644)

    so = (DESTDIR / "usr/lib/libpcre2-8.so.0").resolve()
    print(f"Built pcre2-{VERSION} with the RV64 JIT -> {so} ({so.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
