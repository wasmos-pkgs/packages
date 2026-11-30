#!/usr/bin/env python3
"""Cross-compile native `libffi` 3.8.2 (`libffi.so.8`, `libffi.a`, headers, `libffi.pc`)
for `wasm64-submilli-linux-musl` using our pure-Wasm64 backend (`wasm64_ffi.c` +
generated `wasm64_dispatch.inc`, zero Emscripten dependency).
"""

from __future__ import annotations

import itertools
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

C_TYPES = {0: "int32_t", 1: "int64_t", 2: "float", 3: "double"}
VAL_FIELDS = {0: "i", 1: "j", 2: "f", 3: "d"}


def encode_sig(params: tuple[int, ...]) -> int:
    key = len(params)
    for idx, p in enumerate(params):
        key |= (p & 3) << (5 + 2 * idx)
    return key


def collect_signatures() -> list[tuple[int, ...]]:
    sigs: set[tuple[int, ...]] = set()
    # All 4-type {i32, i64, f32, f64} combinations for 0..4 params
    for n in range(0, 5):
        for comb in itertools.product((0, 1, 2, 3), repeat=n):
            sigs.add(comb)
    # All integer/pointer {i32, i64} combinations for 5..7 params
    for n in range(5, 8):
        for comb in itertools.product((0, 1), repeat=n):
            sigs.add(comb)
    # Homogeneous & common high-arity signatures for 5..16 params
    for n in range(5, 17):
        sigs.add((1,) * n)  # all i64/ptr
        sigs.add((0,) * n)  # all i32
        sigs.add((1, 0) + (1,) * (n - 2))
        sigs.add((1, 1, 0) + (1,) * (n - 3))
        sigs.add((1,) * (n - 1) + (0,))
        sigs.add((0,) + (1,) * (n - 1))
    for n in range(5, 9):
        sigs.add((3,) * n)  # all f64
        sigs.add((2,) * n)  # all f32
        # Common (ptr, f64...) and (ptr, ptr, f64...) patterns (e.g. JNI / math / C APIs)
        sigs.add((1,) + (3,) * (n - 1))
        sigs.add((1, 1) + (3,) * (n - 2))
        sigs.add((1,) * (n - 1) + (3,))
        sigs.add((1,) * (n - 2) + (3, 3))
    # 8-arg integer/pointer combinations (used by POSIX / JNI / C libs)
    for comb in itertools.product((0, 1), repeat=8):
        sigs.add(comb)
    return sorted(sigs, key=lambda s: (len(s), s))


def generate_dispatch_inc(out_path: pathlib.Path) -> int:
    sigs = collect_signatures()
    lines = ["/* Auto-generated wasm64 libffi signature dispatch table. */\n"]
    ret_specs = [
        ("v", "void", ""),
        ("i", "int32_t", ", int32_t *out"),
        ("j", "int64_t", ", int64_t *out"),
        ("f", "float", ", float *out"),
        ("d", "double", ", double *out"),
    ]
    for suffix, ret_c, out_arg in ret_specs:
        lines.append(
            f"static int wasm64_dispatch_{suffix}(uint64_t key, void (*fn)(void), const WasmVal *a{out_arg}) {{"
        )
        lines.append("  switch (key) {")
        for params in sigs:
            key = encode_sig(params)
            if not params:
                c_params = "void"
                call_args = ""
            else:
                c_params = ", ".join(C_TYPES[p] for p in params)
                call_args = ", ".join(f"a[{idx}].{VAL_FIELDS[p]}" for idx, p in enumerate(params))
            call_expr = f"(({ret_c} (*)({c_params}))fn)({call_args})"
            if suffix == "v":
                lines.append(f"    case 0x{key:x}ULL: {call_expr}; return 1;")
            else:
                lines.append(f"    case 0x{key:x}ULL: *out = {call_expr}; return 1;")
        lines.append("    default: return 0;")
        lines.append("  }")
        lines.append("}\n")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return len(sigs)


def patch_libffi_source() -> None:
    # 1. Strip Emscripten-only `-sMEMORY64=...` flag in configure
    cfg = SRC / "configure"
    cfg_text = cfg.read_text(encoding="utf-8", errors="replace")
    bad_line = '    CFLAGS="$CFLAGS -sMEMORY64=$WASM64_MEMORY64"'
    if bad_line in cfg_text:
        cfg.write_text(cfg_text.replace(bad_line, "    : # native wasm64-submilli-linux-musl", 1), encoding="utf-8")

    # 2. Ensure config.sub knows wasm64 & submilli
    config_sub = SRC / "config.sub"
    if config_sub.is_file():
        t = config_sub.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in t:
            t = t.replace("wasm32", "wasm32 | wasm64")
        config_sub.write_text(t, encoding="utf-8")

    # 3. Guard src/closures.c for all __wasm__ targets (we provide closure entrypoints in src/wasm/ffi.c)
    closures_c = SRC / "src/closures.c"
    ct = closures_c.read_text(encoding="utf-8")
    if "#ifndef __EMSCRIPTEN__" in ct:
        closures_c.write_text(
            ct.replace("#ifndef __EMSCRIPTEN__", "#if !defined(__EMSCRIPTEN__) && !defined(__wasm__)", 1),
            encoding="utf-8",
        )

    # 4. Install our native wasm64 backend + generated signature dispatch table
    wasm_dir = SRC / "src/wasm"
    shutil.copy2(PKG_DIR / "wasm64_ffi.c", wasm_dir / "ffi.c")
    nsigs = generate_dispatch_inc(wasm_dir / "wasm64_dispatch.inc")
    print(f"Generated wasm64_dispatch.inc with {nsigs} unique call signatures ({nsigs * 5} cases)", flush=True)


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    patch_libffi_source()

    build_triplet = subprocess.check_output(["sh", str(SRC / "config.guess")], text=True).strip()
    strip_bin = str(CROSS_BIN / f"{TRIPLE}-strip")

    env = os.environ.copy()
    env["PATH"] = f"{CROSS_BIN}:{env.get('PATH', '')}"
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    env["STRIP"] = strip_bin
    env["CFLAGS"] = "-O2 -fPIC"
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
            "--disable-docs",
            "--disable-exec-static-tramp",
            "lt_cv_prog_gnu_ld=yes",
            "lt_cv_deplibs_check_method=pass_all",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    for la in list(DESTDIR.rglob("*.la")):
        la.unlink()
    for extra in (DESTDIR / "usr/share/man", DESTDIR / "usr/share/info"):
        if extra.exists():
            shutil.rmtree(extra)

    so_link = DESTDIR / "usr/lib/libffi.so.8"
    if not so_link.exists():
        raise SystemExit(f"Expected shared library {so_link} was not built")
    if not (DESTDIR / "usr/include/ffi.h").is_file():
        raise SystemExit("Expected /usr/include/ffi.h was not installed")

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
            else:
                p.chmod(0o644)

    so_real = so_link.resolve()
    print(f"Built libffi 3.8.2 -> {so_real} ({so_real.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
