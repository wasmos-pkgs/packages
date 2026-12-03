#!/usr/bin/env python3
"""Package CPython's `test_ctypes` for running under the WasmOS kernel.

The `python` package leaves out the standard library's tests and the test extension
modules. This one adds what `test_ctypes` needs: the tests, `test.support`, and
`_ctypes_test`, the C functions the tests call, compiled against the headers `python`
installs. `run.py` runs one test module; `manifest.json` lists the modules and the tests
that are left out, each with its reason.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
SYSROOT = pathlib.Path(os.environ["WASMOS_SYSROOT"])
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"
PY_MINOR = "3.13"
SOABI = "cpython-313-wasm64-linux-musl"
SHARE = "usr/share/python-ctypes-tests"

NEEDS_COMPILER = "runs gcc, which the test image does not have"
STRUCT_AS_DOUBLES = (
    "passes a struct of two doubles to atan2(double, double), which works only where the C ABI "
    "passes such a struct in two float registers; the WebAssembly C ABI passes it by pointer"
)
# Tests that cannot pass here, whatever the kernel and libffi do.
SKIP = {
    "test.test_ctypes.test_dlerror.TestNullDlsym.test_null_dlsym": NEEDS_COMPILER,
    "test.test_ctypes.test_structures.StructureTestCase.test_packed_c_limits": (
        "needs _testcapi, which the python package does not build"
    ),
    "test.test_ctypes.test_structures.StructureTestCase.test_issue18060_a": STRUCT_AS_DOUBLES,
    "test.test_ctypes.test_structures.StructureTestCase.test_issue18060_b": STRUCT_AS_DOUBLES,
    "test.test_ctypes.test_structures.StructureTestCase.test_issue18060_c": STRUCT_AS_DOUBLES,
}


def main() -> None:
    py_lib = DESTDIR / f"usr/lib/python{PY_MINOR}"
    test_dir = py_lib / "test"
    test_dir.mkdir(parents=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copy2(SRC / "Lib/test/__init__.py", test_dir / "__init__.py")
    shutil.copytree(SRC / "Lib/test/support", test_dir / "support", ignore=ignore)
    shutil.copytree(SRC / "Lib/test/test_ctypes", test_dir / "test_ctypes", ignore=ignore)

    include = SYSROOT / f"include/python{PY_MINOR}"
    if not (include / "Python.h").is_file():
        raise SystemExit(f"Missing {include}/Python.h: the python package must be a build_dep")
    dynload = py_lib / "lib-dynload"
    dynload.mkdir(parents=True)
    module = dynload / f"_ctypes_test.{SOABI}.so"
    # Linked like the extension modules of the python package, `--dyncall-may-fork` included.
    subprocess.run(
        [
            str(CROSS_BIN / f"{TRIPLE}-clang"),
            "-shared", "-fPIC", "-O2", "-fvisibility=hidden",
            f"-I{include}",
            str(SRC / "Modules/_ctypes/_ctypes_test.c"),
            "-Wl,-rpath,/usr/lib", "-Wl,--dyncall-may-fork", "-lm",
            "-o", str(module),
        ],
        check=True,
    )
    subprocess.run(
        [
            str(CROSS_BIN / f"{TRIPLE}-strip"),
            "--strip-debug",
            "--keep-section=dylink.0",
            "--keep-section=submilli.target",
            "--keep-section=submilli.fork_exports",
            "--keep-section=name",
            str(module),
        ],
        check=True,
    )

    modules = sorted(p.stem for p in (test_dir / "test_ctypes").glob("test_*.py"))
    for test in SKIP:
        if test.split(".")[2] not in modules:
            raise SystemExit(f"SKIP names a module that is not in test_ctypes: {test}")
    share = DESTDIR / SHARE
    share.mkdir(parents=True)
    shutil.copy2(PKG_DIR / "run.py", share / "run.py")
    manifest = {
        "python": f"/usr/bin/python{PY_MINOR}",
        "runner": f"/{SHARE}/run.py",
        "modules": modules,
        "skip": SKIP,
    }
    (share / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    for p in DESTDIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            p.chmod(0o755 if p == module else 0o644)
    print(f"Packaged {len(modules)} test_ctypes modules and {module.name} ({module.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
