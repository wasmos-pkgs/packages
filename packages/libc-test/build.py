#!/usr/bin/env python3
"""Cross-compile musl `libc-test` for `wasm64-submilli-linux-musl`.

Installs compiled test executables into `$WASMOS_DESTDIR/usr/libexec/libc-test/`
and writes a machine-readable manifest to `$WASMOS_DESTDIR/usr/share/libc-test/manifest.json`.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import pathlib
import shutil
import subprocess
import sys

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = int(os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4)))

CC = str(TOOLCHAIN / "bin/wasm64-submilli-linux-musl-clang")
AR = str(TOOLCHAIN / "bin/wasm64-submilli-linux-musl-ar")
RANLIB = str(TOOLCHAIN / "bin/wasm64-submilli-linux-musl-ranlib")
STRIP = str(TOOLCHAIN / "bin/wasm64-submilli-linux-musl-strip")

BASE_CFLAGS = [
    "-std=c99",
    "-D_POSIX_C_SOURCE=200809L",
    "-D_FILE_OFFSET_BITS=64",
    "-Wall",
    "-Wno-unused-function",
    "-Wno-missing-braces",
    "-Wno-unused",
    "-Wno-overflow",
    "-Wno-unknown-pragmas",
    "-Wno-ignored-optimization-argument",
    "-fno-builtin",
    "-O2",
]

BASE_LDLIBS = ["-lpthread", "-lm", "-lrt", "-lcrypt", "-ldl"]

# Helper DSOs (not standalone executables)
DSO_HELPERS: dict[str, str] = {
    "functional/dlopen_dso": "functional/dlopen_dso.so",
    "functional/tls_align_dso": "functional/tls_align_dso.so",
    "functional/tls_init_dso": "functional/tls_init_dso.so",
    "regression/tls_get_new-dtv_dso": "regression/tls_get_new-dtv_dso.so",
}

# Tests that must be linked dynamically (because they call dlopen)
DYNAMIC_ONLY: set[str] = {
    "functional/dlopen",
    "functional/tls_align_dlopen",
    "functional/tls_init_dlopen",
    "regression/tls_get_new-dtv",
}

EXTRA_LDFLAGS: dict[str, list[str]] = {
    "functional/dlopen": ["-rdynamic"],
}


def run_cmd(cmd: list[str], *, cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)


def strip_binary(path: pathlib.Path) -> None:
    res = run_cmd([STRIP, "--strip-debug", "--keep-section=submilli.target", "--keep-section=name", str(path)])
    if res.returncode != 0:
        # Leave unstripped if strip fails on a particular binary.
        pass


def build_common(common_build: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    common_src = SRC / "src/common"
    common_build.mkdir(parents=True, exist_ok=True)

    # Generate common/options.h using the same logic as upstream Makefile.
    options_in = (common_src / "options.h.in").read_bytes()
    pre = subprocess.run(
        [CC, "-E", "-"],
        input=options_in,
        capture_output=True,
        check=True,
    )
    in_section = False
    pending_name: str | None = None
    out_lines: list[str] = []
    for raw in pre.stdout.decode("utf-8", errors="replace").splitlines():
        line = raw.strip()
        if "optiongroups_unistd_end" in line:
            in_section = True
            continue
        if not in_section or not line or line.startswith("#"):
            continue
        toks = line.split()
        if pending_name is None:
            pending_name = toks[0]
            if len(toks) == 1:
                continue
        out_lines.append(f"#define {pending_name} {toks[-1]}")
        pending_name = None
    (common_build / "options.h").write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    # Compile libtest.a objects (all common/*.c except runtest.c).
    objs: list[pathlib.Path] = []
    for c_file in sorted(common_src.glob("*.c")):
        if c_file.name == "runtest.c":
            continue
        obj = common_build / f"{c_file.stem}.o"
        cmd = [CC, *BASE_CFLAGS, f"-I{common_build}", f"-I{common_src}", "-c", str(c_file), "-o", str(obj)]
        res = run_cmd(cmd)
        if res.returncode != 0:
            raise SystemExit(f"Failed compiling common/{c_file.name}:\n{res.stderr}")
        objs.append(obj)

    libtest_a = common_build / "libtest.a"
    subprocess.run([AR, "rc", str(libtest_a), *[str(o) for o in objs]], check=True)
    subprocess.run([RANLIB, str(libtest_a)], check=True)

    # Also compile PIC version of libtest.a for DSOs/dynamic tests.
    lobjs: list[pathlib.Path] = []
    for c_file in sorted(common_src.glob("*.c")):
        if c_file.name == "runtest.c":
            continue
        lobj = common_build / f"{c_file.stem}.lo"
        cmd = [
            CC,
            *BASE_CFLAGS,
            "-fPIC",
            "-DSHARED",
            f"-I{common_build}",
            f"-I{common_src}",
            "-c",
            str(c_file),
            "-o",
            str(lobj),
        ]
        res = run_cmd(cmd)
        if res.returncode != 0:
            raise SystemExit(f"Failed compiling PIC common/{c_file.name}:\n{res.stderr}")
        lobjs.append(lobj)

    libtest_pic_a = common_build / "libtest_pic.a"
    subprocess.run([AR, "rc", str(libtest_pic_a), *[str(o) for o in lobjs]], check=True)
    subprocess.run([RANLIB, str(libtest_pic_a)], check=True)

    return libtest_a, libtest_pic_a


def build_dso_helpers(
    common_build: pathlib.Path,
    libtest_pic_a: pathlib.Path,
    libexec: pathlib.Path,
) -> tuple[dict[str, pathlib.Path], list[dict[str, str]]]:
    common_src = SRC / "src/common"
    built_dsos: dict[str, pathlib.Path] = {}
    failures: list[dict[str, str]] = []

    for test_id, rel_so in sorted(DSO_HELPERS.items()):
        c_file = SRC / "src" / f"{test_id}.c"
        out_so = libexec / rel_so
        out_so.parent.mkdir(parents=True, exist_ok=True)
        lobj = BUILD / f"{test_id}.lo"
        lobj.parent.mkdir(parents=True, exist_ok=True)

        # Also compile a non-PIC .o for static tls_align.
        if test_id == "functional/tls_align_dso":
            obj = BUILD / f"{test_id}.o"
            r_obj = run_cmd([CC, *BASE_CFLAGS, f"-I{common_build}", f"-I{common_src}", "-c", str(c_file), "-o", str(obj)])
            if r_obj.returncode != 0:
                failures.append({"id": test_id, "category": "dso", "error": r_obj.stderr.strip()})

        r1 = run_cmd(
            [
                CC,
                *BASE_CFLAGS,
                "-fPIC",
                "-DSHARED",
                f"-I{common_build}",
                f"-I{common_src}",
                "-c",
                str(c_file),
                "-o",
                str(lobj),
            ]
        )
        if r1.returncode != 0:
            failures.append({"id": test_id, "category": "dso", "error": r1.stderr.strip()})
            continue

        r2 = run_cmd([CC, "-shared", "-o", str(out_so), str(lobj), str(libtest_pic_a), *BASE_LDLIBS])
        if r2.returncode != 0:
            failures.append({"id": test_id, "category": "dso", "error": r2.stderr.strip()})
            continue

        strip_binary(out_so)
        out_so.chmod(0o644)
        built_dsos[test_id] = out_so

    return built_dsos, failures


def build_single_test(
    category: str,
    c_file: pathlib.Path,
    common_build: pathlib.Path,
    libtest_a: pathlib.Path,
    libtest_pic_a: pathlib.Path,
    libexec: pathlib.Path,
) -> tuple[dict[str, object] | None, dict[str, str] | None]:
    common_src = SRC / "src/common"
    test_id = f"{category}/{c_file.stem}"
    is_dynamic = test_id in DYNAMIC_ONLY

    out_bin = libexec / category / c_file.stem
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    obj = BUILD / category / f"{c_file.stem}.o"
    obj.parent.mkdir(parents=True, exist_ok=True)

    cflags = [*BASE_CFLAGS, f"-I{common_build}", f"-I{common_src}"]
    if is_dynamic:
        cflags.append("-fPIC")
    if category == "api":
        cflags.extend(["-pedantic-errors", "-Werror", "-Wno-unused", "-D_XOPEN_SOURCE=700"])

    r1 = run_cmd([CC, *cflags, "-c", str(c_file), "-o", str(obj)])
    if r1.returncode != 0:
        err = (r1.stderr or r1.stdout).strip()
        return None, {"id": test_id, "category": category, "stage": "compile", "error": err[:1000]}

    extra_inputs: list[str] = []
    if test_id == "functional/tls_align":
        dso_o = BUILD / "functional/tls_align_dso.o"
        if dso_o.is_file():
            extra_inputs.append(str(dso_o))

    link_cmd = [CC]
    if not is_dynamic:
        link_cmd.append("-static")
    link_cmd.extend(EXTRA_LDFLAGS.get(test_id, []))
    link_cmd.extend(["-o", str(out_bin), str(obj), *extra_inputs, str(libtest_pic_a if is_dynamic else libtest_a), *BASE_LDLIBS])

    r2 = run_cmd(link_cmd)
    if r2.returncode != 0:
        err = (r2.stderr or r2.stdout).strip()
        return None, {"id": test_id, "category": category, "stage": "link", "error": err[:1000]}

    strip_binary(out_bin)
    out_bin.chmod(0o755)
    return {
        "id": test_id,
        "category": category,
        "binary": f"/usr/libexec/libc-test/{category}/{c_file.stem}",
        "dynamic": is_dynamic,
    }, None


def build_api_suite(
    common_build: pathlib.Path,
    libtest_a: pathlib.Path,
    libexec: pathlib.Path,
) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
    """Compile all src/api/*.c POSIX header/type conformance files into api/main."""
    common_src = SRC / "src/common"
    api_src = SRC / "src/api"
    api_build = BUILD / "api"
    api_build.mkdir(parents=True, exist_ok=True)

    c_files = sorted(api_src.glob("*.c"))
    objs: list[pathlib.Path] = []
    failures: list[dict[str, str]] = []

    def compile_one(c_file: pathlib.Path) -> tuple[pathlib.Path | None, dict[str, str] | None]:
        obj = api_build / f"{c_file.stem}.o"
        cmd = [
            CC,
            *BASE_CFLAGS,
            "-pedantic-errors",
            "-Werror",
            "-Wno-unused",
            "-Wno-strict-prototypes",
            "-Wno-switch-bool",
            "-Wno-c23-extensions",
            "-Wno-gnu-zero-variadic-macro-arguments",
            "-D_XOPEN_SOURCE=700",
            f"-I{common_build}",
            f"-I{common_src}",
            "-c",
            str(c_file),
            "-o",
            str(obj),
        ]
        res = run_cmd(cmd)
        if res.returncode != 0:
            return None, {
                "id": f"api/{c_file.stem}",
                "category": "api",
                "stage": "compile",
                "error": (res.stderr or res.stdout).strip()[:1000],
            }
        return obj, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, JOBS)) as pool:
        for obj, fail in pool.map(compile_one, c_files):
            if fail is not None:
                failures.append(fail)
            elif obj is not None:
                objs.append(obj)

    tests: list[dict[str, object]] = []
    if objs and not failures:
        out_bin = libexec / "api/main"
        out_bin.parent.mkdir(parents=True, exist_ok=True)
        res = run_cmd([CC, "-static", "-o", str(out_bin), *[str(o) for o in sorted(objs)], str(libtest_a), *BASE_LDLIBS])
        if res.returncode == 0:
            strip_binary(out_bin)
            out_bin.chmod(0o755)
            tests.append({"id": "api/main", "category": "api", "binary": "/usr/libexec/libc-test/api/main", "dynamic": False})
        else:
            failures.append({"id": "api/main", "category": "api", "stage": "link", "error": (res.stderr or res.stdout).strip()[:1000]})
    return tests, failures


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    libexec = DESTDIR / "usr/libexec/libc-test"
    share = DESTDIR / "usr/share/libc-test"
    libexec.mkdir(parents=True, exist_ok=True)
    share.mkdir(parents=True, exist_ok=True)

    common_build = BUILD / "common"
    libtest_a, libtest_pic_a = build_common(common_build)

    # Also build runtest helper binary (optional convenience inside guest).
    runtest_bin = libexec / "common/runtest"
    runtest_bin.parent.mkdir(parents=True, exist_ok=True)
    r_rt = run_cmd(
        [
            CC,
            *BASE_CFLAGS,
            "-static",
            f"-I{common_build}",
            f"-I{SRC / 'src/common'}",
            str(SRC / "src/common/runtest.c"),
            str(libtest_a),
            "-o",
            str(runtest_bin),
            *BASE_LDLIBS,
        ]
    )
    if r_rt.returncode == 0:
        strip_binary(runtest_bin)
        runtest_bin.chmod(0o755)

    built_dsos, build_failures = build_dso_helpers(common_build, libtest_pic_a, libexec)
    src_link = libexec / "src"
    if src_link.exists() or src_link.is_symlink():
        src_link.unlink()
    src_link.symlink_to(".")

    # Build functional, regression, and math tests in parallel.
    tasks: list[tuple[str, pathlib.Path]] = []
    for category in ("functional", "regression", "math"):
        for c_file in sorted((SRC / "src" / category).glob("*.c")):
            test_id = f"{category}/{c_file.stem}"
            if test_id in DSO_HELPERS:
                continue
            tasks.append((category, c_file))

    tests: list[dict[str, object]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, JOBS)) as pool:
        futs = [
            pool.submit(build_single_test, cat, cf, common_build, libtest_a, libtest_pic_a, libexec)
            for cat, cf in tasks
        ]
        for fut in futs:
            entry, fail = fut.result()
            if entry is not None:
                tests.append(entry)
            if fail is not None:
                build_failures.append(fail)

    api_tests, api_failures = build_api_suite(common_build, libtest_a, libexec)
    tests.extend(api_tests)
    build_failures.extend(api_failures)

    tests.sort(key=lambda e: str(e["id"]))
    build_failures.sort(key=lambda e: str(e["id"]))

    manifest = {
        "schema_version": 1,
        "upstream": "https://repo.or.cz/libc-test.git",
        "rev": "63e36e934e8f2bedf645303a90b64098e2af6c8f",
        "built_count": len(tests),
        "build_failure_count": len(build_failures),
        "dsos": sorted(f"/usr/libexec/libc-test/{rel}" for rel in DSO_HELPERS.values() if (libexec / rel).is_file()),
        "tests": tests,
        "build_failures": build_failures,
    }
    (share / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(
        f"Built libc-test: {len(tests)} test binaries, {len(built_dsos)} DSOs, "
        f"{len(build_failures)} build failures -> {libexec}",
        flush=True,
    )
    if build_failures:
        for bf in build_failures:
            print(f"  [BUILD-FAIL] {bf['id']} ({bf.get('stage', '?')}): {bf['error'].splitlines()[0] if bf['error'] else ''}", flush=True)


if __name__ == "__main__":
    main()
