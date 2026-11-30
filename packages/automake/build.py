#!/usr/bin/env python3
"""Build and stage GNU Automake 1.17 for native execution inside WasmOS
-> `$WASMOS_DESTDIR/usr/{bin,share}`, with `config.guess`/`config.sub` patched
for `wasm64-submilli-linux-musl`.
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


def patch_config_guess_sub(root: pathlib.Path) -> None:
    for cg in root.rglob("config.guess"):
        if not cg.is_file() or cg.is_symlink():
            continue
        text = cg.read_text(encoding="utf-8", errors="replace")
        marker = "wasm64:Linux:*:*"
        if marker not in text:
            anchor = '    x86_64:Linux:*:*)'
            snippet = (
                '    wasm64:Linux:*:*)\n'
                '\tGUESS=wasm64-submilli-linux-musl\n'
                '\t;;\n'
            )
            if anchor in text:
                cg.write_text(text.replace(anchor, snippet + anchor, 1), encoding="utf-8")

    for cs in root.rglob("config.sub"):
        if not cs.is_file() or cs.is_symlink():
            continue
        text = cs.read_text(encoding="utf-8", errors="replace")
        if "wasm64" not in text:
            text = text.replace("wasm32", "wasm32 | wasm64")
        if "submilli" not in text:
            text = text.replace("| pc |", "| pc | submilli |")
        cs.write_text(text, encoding="utf-8")


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    host_perl = shutil.which("perl") or "/usr/bin/perl"
    env = os.environ.copy()
    env["PERL"] = host_perl

    subprocess.run(
        [
            "sh",
            str(SRC / "configure"),
            "--prefix=/usr",
            f"PERL={host_perl}",
            "am_cv_autoconf_installed=yes",
            "am_cv_autoconf_works=yes",
            "am_cv_autoconf_version=yes",
        ],
        cwd=BUILD,
        env=env,
        check=True,
    )
    subprocess.run(["make", f"-j{JOBS}"], cwd=BUILD, env=env, check=True)
    subprocess.run(["make", f"DESTDIR={DESTDIR}", "install"], cwd=BUILD, env=env, check=True)

    for sub in ("usr/share/info", "usr/share/man", "usr/share/doc"):
        d = DESTDIR / sub
        if d.exists():
            shutil.rmtree(d)

    patch_config_guess_sub(DESTDIR)

    for p in DESTDIR.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        orig = text
        text = re.sub(r"^#![ \t]*\S*perl\S*", "#!/usr/bin/perl", text)
        if host_perl and host_perl != "/usr/bin/perl":
            text = text.replace(host_perl, "/usr/bin/perl")
        if text != orig:
            p.write_text(text, encoding="utf-8")
        if p.parent == DESTDIR / "usr/bin" or text.startswith("#!"):
            p.chmod(0o755)
        else:
            p.chmod(0o644)

    # Replace hardlinks (aclocal -> aclocal-1.17, automake -> automake-1.17)
    # with symlinks because WasmOS tmpfs does not implement link(2) hardlinks.
    seen_inodes: dict[tuple[int, int], pathlib.Path] = {}
    for p in sorted(DESTDIR.rglob("*"), key=lambda x: (-len(x.name), str(x))):
        if p.is_file() and not p.is_symlink():
            st = p.lstat()
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in seen_inodes:
                    target = os.path.relpath(seen_inodes[key], p.parent)
                    p.unlink()
                    p.symlink_to(target)
                else:
                    seen_inodes[key] = p

    for tool in ("automake", "aclocal"):
        if not (DESTDIR / "usr/bin" / tool).exists():
            raise SystemExit(f"Missing expected automake script: {tool}")
    print("Built GNU Automake 1.17 -> /usr/bin/{automake,aclocal}", flush=True)


if __name__ == "__main__":
    main()
