#!/usr/bin/env python3
"""Package `pip`, `setuptools`, `wheel`, `packaging`,
and `/etc/pip.conf` (`extra-index-url = https://wasmos-pkgs.github.io/wheels/simple/`,
`prefer-binary = true`) so `wpkg install pip` on any WasmOS base image works out of the box.
"""

from __future__ import annotations

import json
import os
import pathlib
import urllib.request
import zipfile

DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
BUILD = pathlib.Path(os.environ["WASMOS_BUILD"])
ABI_MAJOR = os.environ.get("WASMOS_ABI_MAJOR", "1")
WHEELS_INDEX_URL = f"https://wasmos-pkgs.github.io/wheels/v{ABI_MAJOR}/simple/"
BOOTSTRAP_WHEELS = ["pip", "setuptools", "wheel", "packaging"]

def fetch_pure_wheel(pypi_pkg: str) -> pathlib.Path:
    req = urllib.request.Request(
        f"https://pypi.org/pypi/{pypi_pkg}/json",
        headers={"User-Agent": "wasmos-pip-pkg/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    wheels = [u for u in data.get("urls", []) if u.get("filename", "").endswith("py3-none-any.whl")]
    if not wheels:
        raise SystemExit(f"No py3-none-any.whl found for {pypi_pkg}")
    w = wheels[0]
    dst = BUILD / w["filename"]
    print(f"Downloading {w['filename']}...", flush=True)
    wreq = urllib.request.Request(w["url"], headers={"User-Agent": "wasmos-pip-pkg/1.0"})
    with urllib.request.urlopen(wreq, timeout=120) as wresp:
        dst.write_bytes(wresp.read())
    return dst


def extract_wheel(whl_path: pathlib.Path, site_packages: pathlib.Path) -> None:
    with zipfile.ZipFile(whl_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            parts = member.filename.split("/")
            if len(parts) >= 3 and parts[0].endswith(".data"):
                if parts[1] in ("purelib", "platlib"):
                    dst = site_packages / "/".join(parts[2:])
                else:
                    continue
            else:
                dst = site_packages / member.filename
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(zf.read(member))
            dst.chmod(0o644)


def write_script(path: pathlib.Path, module: str, func: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"#!/usr/bin/python3\nimport re, sys\nfrom {module} import {func}\n"
        "if __name__ == '__main__':\n"
        "    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])\n"
        f"    sys.exit({func}())\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def main() -> None:
    site_packages = DESTDIR / "usr/lib/python3.13/site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    for bpkg in BOOTSTRAP_WHEELS:
        whl = fetch_pure_wheel(bpkg)
        extract_wheel(whl, site_packages)

    for pip_name in ("pip", "pip3", "pip3.13"):
        write_script(DESTDIR / "usr/bin" / pip_name, "pip._internal.cli.main", "main")
    write_script(DESTDIR / "usr/bin/wheel", "wheel.cli", "main")

    pip_conf = DESTDIR / "etc/pip.conf"
    pip_conf.parent.mkdir(parents=True, exist_ok=True)
    pip_conf.write_text(
        f"[global]\nextra-index-url = {WHEELS_INDEX_URL}\nprefer-binary = true\n"
        "disable-pip-version-check = true\nroot-user-action = ignore\n",
        encoding="utf-8",
    )
    pip_conf.chmod(0o644)
    print("Built pip package with /etc/pip.conf ->", DESTDIR, flush=True)


if __name__ == "__main__":
    main()
