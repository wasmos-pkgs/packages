#!/usr/bin/env python3
"""Package BusyBox's `testsuite/` and matching `.config` for WasmOS conformance testing.

Reuses `ENABLED_OPTIONS` from `packages/busybox/build.py` so `OPTIONFLAGS` in
`testsuite/runtest` matches the shipped `busybox` binary exactly.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
HOSTCC = shutil.which("cc") or shutil.which("gcc") or "/usr/bin/cc"
BUSY_BUILD_PY = pathlib.Path(__file__).resolve().parents[1] / "busybox/build.py"


def load_busybox_config_helpers():
    # Set dummy env vars only if absent so importing busybox/build.py works cleanly.
    spec = importlib.util.spec_from_file_location("busybox_build", BUSY_BUILD_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parse_enabled_config(cfg_path: pathlib.Path) -> set[str]:
    enabled: set[str] = set()
    for line in cfg_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("CONFIG_") and line.endswith("=y"):
            enabled.add(line[len("CONFIG_") : -len("=y")])
    return enabled


def main() -> None:
    bb = load_busybox_config_helpers()
    BUILD.mkdir(parents=True, exist_ok=True)

    # Generate the exact .config matching packages/busybox.
    def run_make(*args: str, stdin_text: str | None = None) -> None:
        subprocess.run(
            ["make", "-C", str(SRC), f"O={BUILD}", f"HOSTCC={HOSTCC}", *args],
            input=stdin_text,
            text=True,
            check=True,
        )

    run_make("allnoconfig")
    cfg = BUILD / ".config"
    bb.set_config_options(cfg, bb.ENABLED_OPTIONS)
    run_make("oldconfig", stdin_text="\n" * 512)

    out_root = DESTDIR / "usr/share/busybox-tests"
    out_ts = out_root / "testsuite"
    out_root.mkdir(parents=True, exist_ok=True)

    shutil.copy2(cfg, out_root / ".config")
    shutil.copytree(SRC / "testsuite", out_ts, symlinks=True)

    # Normalize permissions so verify_outputs in build-pkg.py accepts every file:
    # executable files must start with a `#!` shebang; data/helper files are 0o644.
    for p in sorted(out_ts.rglob("*")):
        if p.is_symlink() or p.is_dir():
            continue
        head = p.read_bytes()[:2]
        if head == b"#!" and (p.name in ("runtest",) or p.suffix == ".tests"):
            p.chmod(0o755)
        else:
            p.chmod(0o644)

    # Compute the deterministic list of enabled applet tests (deduplicated).
    enabled = parse_enabled_config(cfg)
    by_applet: dict[str, dict[str, object]] = {}

    for entry in sorted(out_ts.iterdir()):
        if entry.is_file() and entry.name.endswith(".tests"):
            applet = entry.name[: -len(".tests")]
            if applet == "all_sourcecode":
                continue
            cfg_key = applet.upper().replace("-", "_")
            if cfg_key in enabled:
                by_applet[applet] = {
                    "applet": applet,
                    "style": "new",
                    "path": f"/usr/share/busybox-tests/testsuite/{entry.name}",
                }

    for entry in sorted(out_ts.iterdir()):
        if entry.is_dir() and not entry.name.startswith("."):
            applet = entry.name
            cfg_key = applet.upper().replace("-", "_")
            if cfg_key not in enabled:
                continue
            cases = [f for f in entry.iterdir() if f.is_file() and not f.name.startswith(".")]
            if not cases:
                continue
            if applet in by_applet:
                by_applet[applet]["style"] = "both"
            else:
                by_applet[applet] = {
                    "applet": applet,
                    "style": "old",
                    "path": f"/usr/share/busybox-tests/testsuite/{applet}",
                }

    applet_tests = [by_applet[k] for k in sorted(by_applet)]

    manifest = {
        "schema_version": 1,
        "upstream": "https://github.com/mirror/busybox.git",
        "rev": "371fe9f71d445d18be28c82a2a6d82115c8af19d",
        "applet_count": len(applet_tests),
        "applets": sorted(applet_tests, key=lambda x: str(x["applet"])),
    }
    (out_root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Packaged busybox-tests: {len(applet_tests)} enabled applet suites -> {out_root}", flush=True)


if __name__ == "__main__":
    main()
