#!/usr/bin/env python3
"""Run libffi's own tests, and the two programs beside this file, under the WasmOS kernel.

    python3 scripts/build-pkg.py libffi --toolchain build/toolchain
    python3 packages/libffi/tests/run.py --wasmos <path to wasmos>

Uses what the recipe left in `build/pkgs/libffi`. Every program is linked statically against
`libffi.a` and run with `wasmos run`. What is run:

- every program of `testsuite/libffi.{call,closures,complex,threads}`, and the `dg-output`
  patterns of those that have them. `complex_longdouble_abi.c` is for PowerPC and is left out;
- `testsuite/libffi.bhaible`: `test-call.c` and `test-callback.c`, once per `DGTEST` number;
- `aarch64_frames.c`: fork, longjmp, threads, float spill, and wrong prototypes across the
  AArch64 frames of `ffi_call` and of closures. Linked twice: with `--dyncall-may-fork` the
  forks must work, and without it the kernel must refuse them with `ENOSYS`;
- `int_results.c`: an integer result fills the whole `ffi_arg`, extended as its type says;
- `known_variadic.c`: a call to one of libc's variadic functions that was not prepared as
  variadic (as CPython's ctypes prepares them) still passes the trailing arguments as variadic.

`--libffi <libffi.a>` tests another build of the library, for example one with a deliberate
mistake, against the same programs.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import pathlib
import re
import subprocess
import sys
import tarfile
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
TRIPLE = "wasm64-submilli-linux-musl"
SUITES = ("call", "closures", "complex", "threads")
NOT_FOR_THIS_TARGET = {"complex/complex_longdouble_abi"}
BHAIBLE = {"test-call": 81, "test-callback": 80}
DG_OUTPUT = re.compile(r'dg-output\s+"((?:[^"\\]|\\.)*)"')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--wasmos", type=pathlib.Path, required=True)
    parser.add_argument("--toolchain", type=pathlib.Path, default=REPO / "build/toolchain")
    parser.add_argument("--pkg-dir", type=pathlib.Path, default=REPO / "build/pkgs/libffi")
    parser.add_argument("--libffi", type=pathlib.Path, help="default: the libffi.a the recipe built")
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()

    src, build = args.pkg_dir / "src", args.pkg_dir / "build"
    lib = args.libffi or args.pkg_dir / "destdir/usr/lib/libffi.a"
    for needed in (src / "testsuite", build / "include/ffi.h", lib):
        if not needed.exists():
            raise SystemExit(f"{needed} is missing: build the libffi package first")
    cc = [str(args.toolchain / f"bin/{TRIPLE}-clang"), "-O2", "-static", "-w",
          f"-I{build / 'include'}", f"-I{build}", f"-I{src / 'include'}"]

    with tempfile.TemporaryDirectory(prefix="libffi-tests-") as tmp:
        work = pathlib.Path(tmp)
        programs = work / "t"
        programs.mkdir()
        compiles: list[tuple[str, list[str], pathlib.Path | None]] = []
        for suite in SUITES:
            directory = src / f"testsuite/libffi.{suite}"
            for c in sorted(directory.glob("*.c")):
                if f"{suite}/{c.stem}" not in NOT_FOR_THIS_TARGET:
                    compiles.append((f"{suite}-{c.stem}", [f"-I{directory}", str(c)], c))
        bhaible = src / "testsuite/libffi.bhaible"
        for name, count in BHAIBLE.items():
            for n in range(1, count + 1):
                compiles.append((f"bhaible-{name}-{n}", [f"-DDGTEST={n}", f"-I{bhaible}", str(bhaible / f"{name}.c")], None))
        compiles.append(("own-int_results", [str(HERE / "int_results.c")], None))
        compiles.append(("own-known_variadic", [str(HERE / "known_variadic.c")], None))
        compiles.append(("own-aarch64_frames-refused", [str(HERE / "aarch64_frames.c")], None))
        compiles.append(("own-aarch64_frames-forks", ["-Wl,--dyncall-may-fork", str(HERE / "aarch64_frames.c")], None))

        def compile_one(item: tuple[str, list[str], pathlib.Path | None]) -> str | None:
            name, extra, _ = item
            proc = subprocess.run(cc + extra + [str(lib), "-lm", "-lpthread", "-o", str(programs / f"{name}.wasm")],
                                  capture_output=True, text=True, check=False)
            return None if proc.returncode == 0 else f"{name}: does not compile\n{proc.stderr[-2000:]}"

        root = work / "root.tar.gz"
        with tarfile.open(root, "w:gz") as tf:
            for d in ("t", "tmp"):
                info = tarfile.TarInfo(d)
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(info)
        run = [str(args.wasmos.resolve()), "--store-dir", str(work / "store"), "run", "--rm", "--network", "none",
               "-m", "512m", "-v", f"{programs}:/t:ro", str(root)]

        def run_one(item: tuple[str, list[str], pathlib.Path | None]) -> str | None:
            name, _, source = item
            try:
                proc = subprocess.run(run + [f"/t/{name}.wasm"], capture_output=True, text=True, errors="replace",
                                      timeout=300, check=False)
            except subprocess.TimeoutExpired:
                return f"{name}: no end after 300 s"
            if proc.returncode != 0:
                return f"{name}: status {proc.returncode}\n{(proc.stdout + proc.stderr)[-1500:]}"
            expected = expected_output(source)
            if expected and not re.search(expected, proc.stdout):
                return f"{name}: output does not match its dg-output patterns\n{proc.stdout[-1500:]}"
            if name == "own-aarch64_frames-forks" and "refused" in proc.stdout:
                return f"{name}: a fork was refused although the program has DYNCALL_MAY_FORK\n{proc.stdout}"
            if name == "own-aarch64_frames-refused" and proc.stdout.count("refused (ENOSYS)") != 3:
                return f"{name}: expected the three forks under AArch64 frames to be refused\n{proc.stdout}"
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            failures = [f for f in pool.map(compile_one, compiles) if f]
            if not failures:
                failures = [f for f in pool.map(run_one, compiles) if f]
    for failure in failures:
        print(f"FAIL {failure}\n")
    with_patterns = sum(1 for _, _, source in compiles if expected_output(source))
    print(f"{len(compiles)} programs ({with_patterns} with expected output), {len(failures)} failed")
    return 1 if failures else 0


def expected_output(source: pathlib.Path | None) -> str:
    """The `dg-output` patterns of a test as one regular expression, or "" if it has none.

    DejaGnu joins the patterns in order. Each is a Tcl string holding a regular expression.
    """
    if source is None:
        return ""
    patterns = DG_OUTPUT.findall(source.read_text(errors="replace"))
    joined = "".join(p.replace("\\n", "\n").replace("\\\\", "\\") for p in patterns)
    return joined.replace("\n", "\r?\n")


if __name__ == "__main__":
    sys.exit(main())
