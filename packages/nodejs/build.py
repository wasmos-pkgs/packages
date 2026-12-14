#!/usr/bin/env python3
"""Cross-compile Node.js for `wasm64-submilli-linux-musl`, with V8's JIT emitting AArch64 code.

Node and V8 are WebAssembly. V8 is built for `target_cpu=arm64` without its simulator: the
code it generates, the builtins included, is A64 in memory mapped executable, and the kernel
runs it (wasmos `docs/abi.md` section 12.9). C++ calls generated code through the gates `postlink`
writes; generated code calls C++ through function-table indices. `--jitless` is a run-time
flag, so this one binary runs either way.

The patches (`patches/*.patch`, applied in name order) say what differs from an arm64 Linux
build; each hunk carries a `wasmos:` comment. In short:

- V8 takes the host to be arm64 when compiling for wasm64 (`V8_HOST_WASMOS`), so there is no
  simulator and no AArch64 inline assembly; `V8_TARGET_WASMOS` marks the calling conventions of
  the target in the code generator, which also runs in mksnapshot on the build machine.
- mksnapshot's embedded builtins are AArch64 code; they are linked as data and copied into
  executable memory at start, after switching the process's dynamic-code architecture to
  `EM_AARCH64` (`prctl(PR_SET_DYNCODE_ARCH, 183)`).
- Instruction-cache flushing (`CpuFeatures::FlushICache`) runs a small AArch64 `ic ivau` stub
  mapped executable once per process.
- libuv, llhttp and abseil: thread start through a typed trampoline, no undici-only Wasm hooks,
  no host `ucontext` PC extraction.
- gyp: no `-mbranch-protection=standard`, `-pie` or `-latomic` for the target, and
  `--with-arm-fpu=vfp` so bundled zlib does not compile ARM NEON C intrinsics; a macOS build
  machine builds the host tools with Apple's sources (`host_os=mac`).
- V8 gives `mmap` no random address hints (patch 0011): under a large task size random hints
  scatter heap pages until no gap is left for a 4 GiB reservation.
- V8's WebAssembly trap handler is on (patch 0012), as on arm64 Linux: the kernel gives a
  `SIGSEGV` handler the registers of the AArch64 code that faulted (`struct user_pt_regs` via
  `__reserved[1]`), and takes back the pc the handler sets. Without it, Wasm code checks bounds
  against a per-isolate copy of the memory size, which another isolate's `memory.grow` of a
  shared memory updates only at its next interrupt check, so a thread could trap on memory
  another thread had just grown.
- `memory.copy`, `memory.fill` and `memory.init` still check bounds in C++ against that copy, so
  they ask the backing store of a shared memory for its size now before they trap (patch 0013).
  Native Linux has the same race, but its interrupt comes within microseconds; on wasmos a
  thread that is not running sees it only when it runs again.
- Addons that node-gyp builds get `NAPI_HAS_THREADS=1` (patch 0014): node-addon-api takes any
  `__wasm__` build without Emscripten's pthreads for one without threads, and leaves out
  `Napi::ThreadSafeFunction` and `Napi::AsyncWorker`; wasmos has threads.

`node` is a position-independent executable, the compiler's default, so it exports its symbols
and `process.dlopen` loads addons: a `.node` file is a WebAssembly side module (wasmos
`docs/abi.md` section 13) that binds N-API, libuv and V8 against `node`. `config.gypi` records
`node_wasmos`, so node-gyp, which reads it from `/usr/include/node`
(`--use-prefix-to-find-headers`), builds addons for this target and not for native arm64.

The inspector (`node:inspector`, `--inspect`) is built. Its CPU profiler samples on `SIGPROF`;
a wasmos signal frame holds no AArch64 registers, so a sample walks the JS stack from the last
exit frame, bounded below by the handler's own stack (patch 0010).

Not yet: Node's startup snapshot and code cache (they
need the target `node` to run at build time), the bundled libffi (`node:ffi`), Temporal (Rust),
npm and corepack.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

PKG_DIR = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
TOOLCHAIN = pathlib.Path(os.environ["WASMOS_TOOLCHAIN"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))
CROSS_BIN = TOOLCHAIN / "bin"
TRIPLE = "wasm64-submilli-linux-musl"
VERSION = "26.14.0"

CONFIGURE_FLAGS = [
    "--dest-os=linux",
    "--dest-cpu=arm64",
    # Bundled zlib enables ARM NEON / CRC32 C intrinsics when arm_fpu=="neon" (the arm64 default).
    "--with-arm-fpu=vfp",
    "--cross-compiling",
    "--without-node-snapshot",
    "--without-node-code-cache",
    "--without-npm",
    "--without-lief",
    "--without-ffi",
    "--openssl-no-asm",
    "--v8-disable-temporal-support",
    "--prefix=/usr",
    # node-gyp builds addons against `/usr/include/node` (this package's headers and
    # `config.gypi`) instead of downloading upstream's, made for another target.
    "--use-prefix-to-find-headers",
    "-Dnode_wasmos=1",
]

# A macOS build machine compiles the host tools (mksnapshot, torque, node_js2c) with Apple's
# toolchain under gyp's "linux" flavour: drop the GNU linker flags it does not know, link
# CoreFoundation for abseil, and make full archives (ld64 reads no thin ones).
HOST_CC_MAC = """#!/bin/sh
for a do
  shift
  case "$a" in
    -Wl,--start-group|-Wl,--end-group|-rdynamic|-Wl,-z,*|-Wl,--whole-archive|-Wl,--no-whole-archive|-Wl,--as-needed|-Wl,--no-as-needed|-lrt|-ldl|-Wl,-Bsymbolic*|-Wl,--export-dynamic) continue ;;
  esac
  set -- "$@" "$a"
done
case " $* " in
  *" -c "*) exec {cc} "$@" ;;
  *) exec {cc} "$@" -framework CoreFoundation ;;
esac
"""
HOST_AR_MAC = """#!/bin/sh
op="$1"; shift
case "$op" in *T*) op=$(printf %s "$op" | tr -d T) ;; esac
exec {ar} "$op" "$@"
"""


def run(cmd: list[str], **kw) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def patch_source() -> None:
    stamp = SRC / ".wasmos-patched"
    if stamp.exists():
        return
    for patch in sorted((PKG_DIR / "patches").glob("*.patch")):
        run(["patch", "-p1", "--forward", "--batch", "-i", str(patch)], cwd=SRC)
    stamp.write_text("ok\n", encoding="utf-8")


def host_env(env: dict[str, str]) -> list[str]:
    """Set the host compilers; returns extra configure arguments."""
    if sys.platform != "darwin":
        env.setdefault("CC_host", "cc")
        env.setdefault("CXX_host", "c++")
        env.setdefault("AR_host", "ar")
        # The patched gyp files test `host_os`, which configure leaves unset.
        return ["-Dhost_os=linux"]
    wrap = BUILD / "hostwrap"
    wrap.mkdir(parents=True, exist_ok=True)
    for name, text in (
        ("host-cc", HOST_CC_MAC.format(cc="clang")),
        ("host-cxx", HOST_CC_MAC.format(cc="clang++")),
        ("host-ar", HOST_AR_MAC.format(ar=TOOLCHAIN / "llvm/bin/llvm-ar")),
    ):
        path = wrap / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    env["CC_host"] = str(wrap / "host-cc")
    env["CXX_host"] = str(wrap / "host-cxx")
    env["AR_host"] = str(wrap / "host-ar")
    return ["-Dhost_os=mac"]


def record_wasmos_variable() -> None:
    """Put `node_wasmos` in `config.gypi`: `-D` reaches only this build, and `config.gypi` is
    what addons are built with (installed in `/usr/include/node`, and `process.config`).

    The Makefiles configure generated already have the variable. They are remade when
    `config.gypi` is newer, by a command that fails (it runs `configure.py` with gyp's
    arguments), so the file keeps its time."""
    config = SRC / "config.gypi"
    text = config.read_text(encoding="utf-8")
    if '"node_wasmos"' in text:
        return
    head = '"variables": {'
    if head not in text:
        raise SystemExit(f"{config}: no variables block")
    stat = config.stat()
    config.write_text(text.replace(head, head + '\n    "node_wasmos": 1,', 1), encoding="utf-8")
    os.utime(config, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    patch_source()

    env = os.environ.copy()
    env["CC"] = str(CROSS_BIN / f"{TRIPLE}-clang")
    env["CXX"] = str(CROSS_BIN / f"{TRIPLE}-clang++")
    env["AR"] = str(CROSS_BIN / f"{TRIPLE}-ar")
    env["RANLIB"] = str(CROSS_BIN / f"{TRIPLE}-ranlib")
    extra = host_env(env)

    # Node builds in its source tree (out/).
    run([sys.executable, "configure.py", *CONFIGURE_FLAGS, *extra], cwd=SRC, env=env)
    record_wasmos_variable()

    run(["make", "-C", "out", f"-j{JOBS}", "node"], cwd=SRC, env=env)

    node = SRC / "out/Release/node"
    if node.read_bytes()[:4] != b"\x00asm":
        raise SystemExit(f"{node} is not a WebAssembly module")
    run(
        [sys.executable, "tools/install.py", "install", "--dest-dir", str(DESTDIR), "--prefix", "/usr"],
        cwd=SRC,
        env=env,
    )
    for extra_dir in (DESTDIR / "usr/share/doc", DESTDIR / "usr/share/man", DESTDIR / "usr/share/systemtap"):
        if extra_dir.exists():
            shutil.rmtree(extra_dir)

    installed = DESTDIR / "usr/bin/node"
    if not installed.is_file():
        raise SystemExit("Expected /usr/bin/node was not installed")
    run(
        [
            str(CROSS_BIN / f"{TRIPLE}-strip"),
            "--strip-debug",
            "--keep-section=submilli.target",
            "--keep-section=submilli.fork_exports",
            "--keep-section=name",
            str(installed),
        ]
    )
    installed.chmod(0o755)
    print(f"Built node-{VERSION} -> {installed} ({installed.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    main()
