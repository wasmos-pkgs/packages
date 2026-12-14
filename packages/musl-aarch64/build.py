#!/usr/bin/env python3
"""Package unmodified upstream Alpine 3.22 `musl 1.2.5` for `aarch64`
(`/lib/ld-musl-aarch64.so.1` and `/lib/libc.musl-aarch64.so.1 -> ld-musl-aarch64.so.1`).

Nothing is compiled: stock upstream musl 1.2.5 runs directly under `aarch64-aot`
so dynamically linked `linux/aarch64` musl binaries work out of the box.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import shutil

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
EXPECTED_SHA256 = "da9c2d18642cf67ade0947b88b6859385c085fdbc6a022f5a8b518d7677e55df"


def symlink_force(target: str, link: pathlib.Path) -> None:
    if link.is_symlink() or link.exists():
        link.unlink()
    os.symlink(target, link)


def main() -> None:
    src_ld = SRC / "lib/ld-musl-aarch64.so.1"
    if not src_ld.is_file() or src_ld.is_symlink():
        raise SystemExit(f"Missing regular file {src_ld} in Alpine minirootfs")

    actual_sha = hashlib.sha256(src_ld.read_bytes()).hexdigest()
    if actual_sha != EXPECTED_SHA256:
        raise SystemExit(
            f"SHA-256 mismatch for {src_ld}: expected {EXPECTED_SHA256}, got {actual_sha}"
        )

    lib_dir = DESTDIR / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)

    dst_ld = lib_dir / "ld-musl-aarch64.so.1"
    shutil.copy2(src_ld, dst_ld)
    dst_ld.chmod(0o755)
    symlink_force("ld-musl-aarch64.so.1", lib_dir / "libc.musl-aarch64.so.1")

    print(
        f"Packaged musl-aarch64 1.2.5 -> {dst_ld} ({dst_ld.stat().st_size} bytes)",
        flush=True,
    )


if __name__ == "__main__":
    main()
