#!/usr/bin/env python3
"""Package PCRE2's tests and `pcre2-bench` for running under the WasmOS kernel.

The `pcre2` package has the libraries, `pcre2test` and `pcre2grep`, with the JIT emitting
AArch64 code. This one adds what tests them, built against what `pcre2` installs:

- `RunTest` and `RunGrepTest` with `testdata/`, upstream's own suites, run by `run.sh`. Every
  numbered test runs with and without the JIT, in 8-, 16- and 32-bit mode.
- `pcre2_jit_test`, upstream's JIT regression tests.
- `pcre2-bench` (`bench.c`): the JIT against the interpreter, with what the kernel counts in
  `/proc/self/dyncall`. `bench.c` is installed too, so the same program can be built natively
  for reference.

`manifest.json` lists the cases, one command each.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
SYSROOT = pathlib.Path(os.environ["WASMOS_SYSROOT"])
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"
SHARE = "usr/share/pcre2-tests"
LIBEXEC = "usr/libexec/pcre2-tests"
CC = str(CROSS_BIN / f"{TRIPLE}-clang")


def strip(path: pathlib.Path) -> None:
    subprocess.run(
        [
            str(CROSS_BIN / f"{TRIPLE}-strip"),
            "--strip-debug",
            "--keep-section=dylink.0",
            "--keep-section=submilli.target",
            "--keep-section=submilli.fork_exports",
            "--keep-section=name",
            str(path),
        ],
        check=True,
    )


def main() -> None:
    if not (SYSROOT / "include/pcre2.h").is_file():
        raise SystemExit(f"Missing {SYSROOT}/include/pcre2.h: the pcre2 package must be a build_dep")
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True)

    # `config.h` for `pcre2_jit_test.c`, configured as the pcre2 package is.
    config_sub = SRC / "config.sub"
    text = config_sub.read_text(encoding="utf-8", errors="replace")
    if "wasm64" not in text:
        config_sub.write_text(text.replace("wasm32", "wasm32 | wasm64"), encoding="utf-8")
    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = CC
    subprocess.run(
        [
            "sh", str(SRC / "configure"), f"--build={build_triplet}", f"--host={TRIPLE}",
            "--prefix=/usr", "--enable-jit", "--enable-pcre2-16", "--enable-pcre2-32",
            "lt_cv_prog_gnu_ld=yes", "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )

    libexec = DESTDIR / LIBEXEC
    libexec.mkdir(parents=True)
    link = ["-Wl,-rpath,/usr/lib"]
    jit_test = libexec / "pcre2_jit_test"
    subprocess.run(
        [CC, "-O2", "-DHAVE_CONFIG_H", f"-I{BUILD / 'src'}", str(SRC / "src/pcre2_jit_test.c"),
         "-lpcre2-8", "-lpcre2-16", "-lpcre2-32", *link, "-o", str(jit_test)],
        check=True,
    )
    bench = libexec / "pcre2-bench"
    subprocess.run(
        [CC, "-O2", "-Wall", "-Wextra", "-Werror", str(PKG_DIR / "bench.c"), "-lpcre2-8", *link,
         "-o", str(bench)],
        check=True,
    )

    share = DESTDIR / SHARE
    share.mkdir(parents=True)
    for script in ("RunTest", "RunGrepTest"):
        shutil.copy2(SRC / script, share / script)
    shutil.copytree(SRC / "testdata", share / "testdata")
    shutil.copy2(PKG_DIR / "run.sh", share / "run.sh")
    shutil.copy2(PKG_DIR / "bench.c", share / "bench.c")

    numbers = sorted({int(n) for n in re.findall(r"^title(\d+)[A-Z]?=", (SRC / "RunTest").read_text(), re.M)})
    if numbers != list(range(len(numbers))):
        raise SystemExit(f"RunTest's tests are not numbered 0..n: {numbers}")
    run = f"/{SHARE}/run.sh"
    cases = [{"id": f"runtest/{n}", "argv": ["/bin/sh", run, "RunTest", str(n)]} for n in numbers]
    cases.append({"id": "rungreptest", "argv": ["/bin/sh", run, "RunGrepTest"]})
    cases.append({"id": "jit-test", "argv": [f"/{LIBEXEC}/pcre2_jit_test"]})
    # Three reps of every case, the JIT and the interpreter each, which must find the same
    # matches; the times are not looked at.
    cases.append({"id": "bench-smoke", "argv": [f"/{LIBEXEC}/pcre2-bench", "--seconds", "0"]})
    manifest = {"bench": f"/{LIBEXEC}/pcre2-bench", "bench_source": f"/{SHARE}/bench.c", "cases": cases}
    (share / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            if p.read_bytes()[:4] == b"\x00asm":
                strip(p)
                p.chmod(0o755)
            elif p.name in ("RunTest", "RunGrepTest", "run.sh"):
                p.chmod(0o755)
            else:
                p.chmod(0o644)
    print(f"Packaged {len(cases)} PCRE2 test cases and pcre2-bench", flush=True)


if __name__ == "__main__":
    main()
