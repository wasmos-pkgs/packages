#!/usr/bin/env python3
"""Build, verify, package, and optionally publish a single `wasmos-pkgs` package."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import oci  # noqa: E402
import toml_loader as tomllib  # noqa: E402


def _load_fetch_toolchain():
    spec = importlib.util.spec_from_file_location("fetch_toolchain", SCRIPTS_DIR / "fetch-toolchain.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch_source(pkg_name: str, src_cfg: dict[str, object], src_dir: pathlib.Path, cache_dir: pathlib.Path) -> None:
    if src_dir.exists():
        shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    if "url" in src_cfg:
        url = str(src_cfg["url"])
        expected_sha = str(src_cfg["sha256"])
        filename = url.rsplit("/", 1)[-1]
        archive = cache_dir / filename
        if not archive.exists() or sha256_file(archive) != expected_sha:
            print(f"Downloading {url} -> {archive}", flush=True)
            urllib.request.urlretrieve(url, archive)
        actual_sha = sha256_file(archive)
        if actual_sha != expected_sha:
            raise SystemExit(f"SHA-256 mismatch for {filename}: expected {expected_sha}, got {actual_sha}")

        strip = int(src_cfg.get("strip_components", 1))
        cmd = ["tar", "-xf", str(archive), "-C", str(src_dir)]
        if strip > 0:
            cmd.append(f"--strip-components={strip}")
        subprocess.run(cmd, check=True)
    elif "git" in src_cfg:
        repo = str(src_cfg["git"])
        rev = str(src_cfg["rev"])
        branch = str(src_cfg.get("branch", "master"))
        subprocess.run(["git", "init", str(src_dir)], check=True)
        subprocess.run(["git", "-C", str(src_dir), "remote", "add", "origin", repo], check=True)
        # Try direct commit fetch first; fall back to shallow branch fetch if remote disallows fetch-by-sha.
        res = subprocess.run(["git", "-C", str(src_dir), "fetch", "--depth", "1", "origin", rev], check=False)
        if res.returncode != 0:
            subprocess.run(["git", "-C", str(src_dir), "fetch", "--depth", "200", "origin", branch], check=True)
        subprocess.run(["git", "-C", str(src_dir), "checkout", "--detach", rev], check=True)
    elif src_cfg.get("builtin"):
        return
    else:
        raise SystemExit(f"Package '{pkg_name}' [source] must specify 'url', 'git', or 'builtin = true'")


def install_build_deps(
    build_deps: list[str],
    sysroot: pathlib.Path,
    org: str,
    abi_major: int,
    local_dist: pathlib.Path | None,
) -> dict[str, str]:
    """Install `build_deps` into `sysroot`, always verified by digest and ABI major version."""
    used_digests: dict[str, str] = {}
    cached_index: dict[str, dict[str, object]] | None = None

    for dep in build_deps:
        dep_toml = REPO_ROOT / "packages" / dep / "pkg.toml"
        dep_cfg = tomllib.loads(dep_toml.read_text(encoding="utf-8"))["package"]
        assert isinstance(dep_cfg, dict)
        full_ver = f"{dep_cfg['version']}-r{dep_cfg.get('rev', 0)}"
        abi_tag = f"v{abi_major}-{full_ver}"

        # Prefer locally built artifact from an earlier wave in the same CI run (verified against .artifact.json).
        local_archive = (
            local_dist / f"{dep}-{abi_tag}.tar.gz" if local_dist is not None else None
        )
        local_meta = local_dist / f"{dep}.artifact.json" if local_dist is not None else None
        if local_archive and local_archive.is_file():
            actual_layer = f"sha256:{sha256_file(local_archive)}"
            if local_meta and local_meta.is_file():
                art = json.loads(local_meta.read_text(encoding="utf-8"))
                art_abi = int(art.get("abi", 0))
                if art_abi != abi_major:
                    raise SystemExit(
                        f"ABI mismatch for local build_dep '{dep}': artifact is ABI v{art_abi}, expected v{abi_major}"
                    )
                expected_layer = str(art.get("layer_digest", ""))
                if expected_layer and actual_layer != expected_layer:
                    raise SystemExit(
                        f"SHA-256 mismatch for local build_dep '{dep}': expected {expected_layer}, got {actual_layer}"
                    )
                used_digests[dep] = str(art.get("manifest_digest") or actual_layer)
            else:
                used_digests[dep] = actual_layer
            print(
                f"Installing build_dep '{dep}' from local artifact {local_archive.name} ({actual_layer[:19]}...)",
                flush=True,
            )
            subprocess.run(
                ["tar", "-xzf", str(local_archive), "-C", str(sysroot), "--strip-components=1", "usr"],
                check=True,
            )
            continue

        # Otherwise pull by immutable digest resolved from `ghcr.io/<org>/index:v<abi_major>` (never `:latest`).
        if cached_index is None:
            idx = oci.fetch_index(org, abi_major)
            pkgs = idx.get("packages", [])
            assert isinstance(pkgs, list)
            cached_index = {str(e["name"]): e for e in pkgs if isinstance(e, dict) and "name" in e}

        entry = cached_index.get(dep)
        if not entry:
            raise SystemExit(
                f"build_dep '{dep}' not found in ABI v{abi_major} package index ({org}/index:v{abi_major})"
            )
        entry_abi = int(entry.get("abi", 0))
        if entry_abi != abi_major:
            raise SystemExit(
                f"ABI mismatch for build_dep '{dep}': index entry is ABI v{entry_abi}, expected v{abi_major}"
            )
        if str(entry.get("full_version", "")) != full_ver:
            raise SystemExit(
                f"Version mismatch for build_dep '{dep}': pkg.toml expects {full_ver}, "
                f"index:v{abi_major} has {entry.get('full_version')!r} (rebuild '{dep}' first)"
            )
        manifest_digest = str(entry.get("manifest_digest", ""))
        layer_digest = str(entry.get("layer_digest", ""))
        if not manifest_digest.startswith("sha256:"):
            raise SystemExit(
                f"build_dep '{dep}' in index:v{abi_major} is missing a pinned sha256 manifest_digest"
            )
        print(
            f"Pulling build_dep '{dep}' ({org}/{dep}@{manifest_digest[:19]}..., ABI v{abi_major}) into {sysroot}",
            flush=True,
        )
        oci.pull_oci_archive(
            f"{org}/{dep}",
            manifest_digest,
            sysroot,
            strip_usr=True,
            expected_abi=abi_major,
            expected_manifest_digest=manifest_digest,
            expected_layer_digest=layer_digest or None,
        )
        used_digests[dep] = manifest_digest

    return used_digests


EM_AARCH64 = 183
EM_RISCV = 243
PT_INTERP = 3


def is_static_riscv64_elf(data: bytes) -> bool:
    """A statically linked `linux/riscv64` executable, which the kernel translates and runs
    (wasmos `docs/abi.md` section 16.1): ELF64, little-endian, `ET_EXEC` or `ET_DYN`,
    `EM_RISCV`, and no `PT_INTERP`."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return False
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_type not in (2, 3) or e_machine != EM_RISCV:
        return False
    (phoff,) = struct.unpack_from("<Q", data, 32)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    if phentsize < 4 or phoff + phentsize * phnum > len(data):
        return False
    return all(struct.unpack_from("<I", data, phoff + i * phentsize)[0] != PT_INTERP for i in range(phnum))


def is_aarch64_elf(data: bytes) -> bool:
    """A `linux/aarch64` ELF executable or shared object (such as `ld-musl-aarch64.so.1`),
    which the kernel translates and runs (wasmos `docs/abi.md` section 18): ELF64,
    little-endian, `ET_EXEC` or `ET_DYN`, `EM_AARCH64`."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return False
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_type not in (2, 3) or e_machine != EM_AARCH64:
        return False
    (phoff,) = struct.unpack_from("<Q", data, 32)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    return phentsize >= 4 and phoff + phentsize * phnum <= len(data)


def verify_outputs(pkg: dict[str, object], destdir: pathlib.Path) -> list[str]:
    files: list[str] = []
    kind = str(pkg.get("kind", "runtime"))
    binary_found = False

    for p in sorted(destdir.rglob("*")):
        if p.is_dir() and not p.is_symlink():
            continue
        rel = "/" + p.relative_to(destdir).as_posix()
        files.append(rel)
        if p.is_file() and not p.is_symlink() and os.access(p, os.X_OK):
            data = p.read_bytes()
            magic = data[:4]
            if magic == b"\x00asm" or is_static_riscv64_elf(data) or is_aarch64_elf(data):
                binary_found = True
            elif magic.startswith(b"#!"):
                pass
            else:
                raise SystemExit(
                    f"Executable {rel} is not a Wasm binary, a static riscv64 ELF, an aarch64 ELF or a script (magic={magic!r})"
                )

    if kind == "runtime" and not binary_found:
        raise SystemExit(f"Runtime package '{pkg['name']}' produced no executable Wasm, riscv64 or aarch64 binaries")
    if not files:
        raise SystemExit(f"Package '{pkg['name']}' produced no files in {destdir}")
    return files


def create_reproducible_tgz(destdir: pathlib.Path, out_tgz: pathlib.Path) -> None:
    out_tgz.parent.mkdir(parents=True, exist_ok=True)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        for p in sorted(destdir.rglob("*")):
            arcname = p.relative_to(destdir).as_posix()
            ti = tf.gettarinfo(str(p), arcname=arcname)
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            ti.mtime = 1_700_000_000
            if ti.isfile():
                with p.open("rb") as f:
                    tf.addfile(ti, f)
            else:
                tf.addfile(ti)
    with out_tgz.open("wb") as raw_out, gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
        gz.write(raw.getvalue())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("package", help="Package directory name under packages/")
    parser.add_argument("--toolchain", type=pathlib.Path, required=True)
    parser.add_argument("--org", default=oci.DEFAULT_ORG)
    parser.add_argument("--work-dir", type=pathlib.Path, default=REPO_ROOT / "build/pkgs")
    parser.add_argument("--dist-dir", type=pathlib.Path, default=REPO_ROOT / "dist")
    parser.add_argument("--deps-dir", type=pathlib.Path, default=None, help="Optional directory of locally built dep tarballs")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    parser.add_argument("--push", action="store_true", help="Push built OCI package to GHCR")
    args = parser.parse_args()

    fetch_tc = _load_fetch_toolchain()
    manifest_path = REPO_ROOT / "toolchain.toml"
    abi_major = int(fetch_tc.get_abi_major(manifest_path))
    toolchain_digest = str(fetch_tc.get_toolchain_digest(manifest_path))

    pkg_dir = REPO_ROOT / "packages" / args.package
    toml_path = pkg_dir / "pkg.toml"
    build_script = pkg_dir / "build.py"
    if not toml_path.is_file() or not build_script.is_file():
        raise SystemExit(f"Missing pkg.toml or build.py in {pkg_dir}")

    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    pkg = data["package"]
    src_cfg = data["source"]
    assert isinstance(pkg, dict) and isinstance(src_cfg, dict)

    min_abi = int(pkg.get("min_abi", 1))
    if min_abi > abi_major:
        raise SystemExit(
            f"Package '{pkg['name']}' requires ABI >= v{min_abi}, but toolchain.toml is ABI v{abi_major}"
        )

    name = str(pkg["name"])
    version = str(pkg["version"])
    rev = int(pkg.get("rev", 0))
    full_ver = f"{version}-r{rev}"
    abi_tag = f"v{abi_major}-{full_ver}"

    toolchain = args.toolchain.resolve()
    sysroot = toolchain / "sysroot"
    work = args.work_dir.resolve() / name
    src_dir = work / "src"
    build_dir = work / "build"
    destdir = work / "destdir"
    cache_dir = args.work_dir.resolve() / "_downloads"

    if build_dir.exists():
        shutil.rmtree(build_dir)
    if destdir.exists():
        shutil.rmtree(destdir)
    build_dir.mkdir(parents=True, exist_ok=True)
    destdir.mkdir(parents=True, exist_ok=True)

    build_deps = [str(d) for d in pkg.get("build_deps", [])]  # type: ignore[union-attr]
    build_deps_digests = install_build_deps(build_deps, sysroot, args.org, abi_major, args.deps_dir)
    fetch_source(name, src_cfg, src_dir, cache_dir)

    env = os.environ.copy()
    env["WASMOS_ABI_MAJOR"] = str(abi_major)
    env["WASMOS_TOOLCHAIN"] = str(toolchain)
    env["WASMOS_SYSROOT"] = str(sysroot)
    env["WASMOS_SRC"] = str(src_dir)
    env["WASMOS_BUILD"] = str(build_dir)
    env["WASMOS_DESTDIR"] = str(destdir)
    env["WASMOS_JOBS"] = str(args.jobs)

    print(f"=== Building {name} {abi_tag} (ABI v{abi_major}) ===", flush=True)
    subprocess.run([sys.executable, str(build_script)], env=env, check=True)

    files = verify_outputs(pkg, destdir)
    meta = {
        "name": name,
        "abi": abi_major,
        "version": version,
        "rev": rev,
        "full_version": full_ver,
        "tag": abi_tag,
        "kind": pkg.get("kind", "runtime"),
        "description": pkg.get("description", ""),
        "license": pkg.get("license", ""),
        "homepage": pkg.get("homepage", ""),
        "build_deps": build_deps,
        "runtime_deps": pkg.get("runtime_deps", []),
        "toolchain_digest": toolchain_digest,
        "files": files,
    }
    meta_path = destdir / "usr/share/wasmos-pkg" / f"{name}.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    dist_dir = args.dist_dir.resolve()
    out_tgz = dist_dir / f"{name}-{abi_tag}.tar.gz"
    create_reproducible_tgz(destdir, out_tgz)
    layer_digest = f"sha256:{sha256_file(out_tgz)}"
    print(f"Packaged {name} {abi_tag} -> {out_tgz} ({out_tgz.stat().st_size} bytes, {layer_digest[:19]}...)", flush=True)

    manifest_digest = ""
    if args.push:
        tags = [abi_tag, f"v{abi_major}-{version}"]
        manifest_digest = oci.push_oci_archive(
            f"{args.org}/{name}",
            tags,
            out_tgz,
            arch="wasm64",
            os_name="linux",
            annotations={
                "org.opencontainers.image.version": full_ver,
                "org.opencontainers.image.description": str(pkg.get("description", "")),
                "org.opencontainers.image.licenses": str(pkg.get("license", "")),
                oci.ABI_LABEL_KEY: str(abi_major),
                "org.wasmos.pkg.name": name,
                "org.wasmos.pkg.version": full_ver,
                "org.wasmos.pkg.kind": str(pkg.get("kind", "runtime")),
                "org.wasmos.toolchain.digest": toolchain_digest,
            },
        )

    artifact_record = {
        "name": name,
        "abi": abi_major,
        "version": version,
        "rev": rev,
        "full_version": full_ver,
        "tag": abi_tag,
        "archive": out_tgz.name,
        "layer_digest": layer_digest,
        "manifest_digest": manifest_digest,
        "toolchain_digest": toolchain_digest,
        "build_deps_digests": build_deps_digests,
    }
    artifact_path = dist_dir / f"{name}.artifact.json"
    artifact_path.write_text(json.dumps(artifact_record, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
