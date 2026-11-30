#!/usr/bin/env python3
"""Build and stage GNU Autoconf 2.72 (Perl + M4 scripts and frozen `.m4f` files)
for native execution inside WasmOS -> `$WASMOS_DESTDIR/usr/{bin,share}`.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
JOBS = os.environ.get("WASMOS_JOBS", str(os.cpu_count() or 4))


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    host_m4 = shutil.which("gm4") or shutil.which("m4") or "/usr/bin/m4"
    host_perl = shutil.which("perl") or "/usr/bin/perl"

    env = os.environ.copy()
    env["M4"] = host_m4
    env["PERL"] = host_perl

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            "--prefix=/usr",
            f"M4={host_m4}",
            f"PERL={host_perl}",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    # Drop info/man docs to keep the package slim.
    for sub in ("usr/share/info", "usr/share/man"):
        d = DESTDIR / sub
        if d.exists():
            shutil.rmtree(d)

    for cg in DESTDIR.rglob("config.guess"):
        if cg.is_file() and not cg.is_symlink():
            t = cg.read_text(encoding="utf-8", errors="replace")
            if "wasm64:Linux:*:*" not in t and "    x86_64:Linux:*:*)" in t:
                cg.write_text(
                    t.replace(
                        "    x86_64:Linux:*:*)",
                        "    wasm64:Linux:*:*)\n\tGUESS=wasm64-submilli-linux-musl\n\t;;\n    x86_64:Linux:*:*)",
                        1,
                    ),
                    encoding="utf-8",
                )
    for cs in DESTDIR.rglob("config.sub"):
        if cs.is_file() and not cs.is_symlink():
            t = cs.read_text(encoding="utf-8", errors="replace")
            if "wasm64" not in t:
                t = t.replace("wasm32", "wasm32 | wasm64")
            if "submilli" not in t:
                t = t.replace("| pc |", "| pc | submilli |")
            cs.write_text(t, encoding="utf-8")

    # Rewrite any baked host tool paths (e.g. /opt/homebrew/bin/gm4, /usr/local/bin/perl)
    # to target WasmOS `/usr/bin/{m4,perl,sh}` paths.
    replacements = [
        (host_m4, "/usr/bin/m4"),
        (host_perl, "/usr/bin/perl"),
        ("/bin/bash", "/bin/sh"),
    ]
    for p in DESTDIR.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        if p.suffix == ".m4f":
            p.chmod(0o644)
            continue
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        orig = text
        # Normalize shebangs to `/usr/bin/perl` or `/bin/sh`.
        text = re.sub(r"^#![ \t]*\S*perl\S*", "#!/usr/bin/perl", text)
        for old, new in replacements:
            if old and old != new:
                text = text.replace(old, new)
        if text != orig:
            p.write_text(text, encoding="utf-8")
        if p.parent == DESTDIR / "usr/bin" or text.startswith("#!"):
            p.chmod(0o755)
        else:
            p.chmod(0o644)

    for tool in ("autoconf", "autoheader", "autom4te", "autoreconf"):
        if not (DESTDIR / "usr/bin" / tool).is_file():
            raise SystemExit(f"Missing expected autoconf script: {tool}")
    print("Built GNU Autoconf 2.72 -> /usr/bin/{autoconf,autoheader,autom4te,autoreconf}", flush=True)


if __name__ == "__main__":
    main()
