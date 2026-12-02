#!/usr/bin/env python3
"""Repackage the upstream `linux/riscv64` Go release under `/usr/local/go`, unchanged.

Nothing is compiled: the release's executables (`bin/go`, `bin/gofmt` and the tools under
`pkg/tool/linux_riscv64`) are statically linked RV64GC, and the kernel translates them when
they are first run (wasmos `arch-plan.md` M4-25). `/usr/bin/go` and `/usr/bin/gofmt` link to
them; `go` finds its root from the link's target.
"""

from __future__ import annotations

import os
import pathlib
import shutil

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
ROOT = DESTDIR / "usr/local/go"


def main() -> None:
    version = (SRC / "VERSION").read_text(encoding="utf-8").splitlines()[0]
    if version != "go1.27.4":
        raise SystemExit(f"Unexpected release {version!r}")
    shutil.copytree(SRC, ROOT, symlinks=True)

    # `src/cmd/compile/profile.sh` is executable but has no `#!` line: a developer's helper
    # that nothing runs. Only binaries and scripts keep the execute bit.
    for p in ROOT.rglob("*"):
        if p.is_file() and not p.is_symlink() and os.access(p, os.X_OK):
            head = p.read_bytes()[:4]
            if head != b"\x7fELF" and not head.startswith(b"#!"):
                p.chmod(0o644)

    usr_bin = DESTDIR / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    for tool in ("go", "gofmt"):
        os.symlink(f"../local/go/bin/{tool}", usr_bin / tool)

    tools = sorted(p.name for p in (ROOT / "pkg/tool/linux_riscv64").iterdir())
    print(f"Packaged {version} under /usr/local/go; tools: {', '.join(tools)}", flush=True)


if __name__ == "__main__":
    main()
