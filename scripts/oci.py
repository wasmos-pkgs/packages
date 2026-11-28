#!/usr/bin/env python3
"""Minimal zero-dependency OCI Distribution v2 client for `ghcr.io/wasmos-pkgs/*`.

Supports:
  - `push`: Push a `.tar.gz` or `.tar.zst` payload as an OCI v1.1 image to GHCR
    with ABI labels in both image config `Labels` and manifest `annotations`.
  - `pull`: Pull and verify an OCI v1.1 image layer by immutable digest or tag,
    enforcing optional manifest/layer digest and `org.wasmos.abi` checks.
  - `publish-index`: Build and push `ghcr.io/wasmos-pkgs/index:v<abi>` with
    digest-pinned package entries (no `:latest`).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import gzip
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import toml_loader as tomllib  # noqa: E402

REGISTRY = os.environ.get("WASMOS_OCI_REGISTRY", "ghcr.io")
DEFAULT_ORG = os.environ.get("WASMOS_OCI_ORG", "wasmos-pkgs")
SOURCE_URL = "https://github.com/wasmos-pkgs/packages"
ABI_LABEL_KEY = "org.wasmos.abi"

OCI_MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG_MEDIA_TYPE = "application/vnd.oci.image.config.v1+json"
OCI_LAYER_GZIP_MEDIA_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"
OCI_LAYER_ZSTD_MEDIA_TYPE = "application/vnd.oci.image.layer.v1.tar+zstd"


def _load_fetch_toolchain():
    script = pathlib.Path(__file__).resolve().parent / "fetch-toolchain.py"
    spec = importlib.util.spec_from_file_location("fetch_toolchain", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path: pathlib.Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            size += len(chunk)
    return f"sha256:{h.hexdigest()}", size


def uncompressed_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    if path.name.endswith(".tar.gz") or path.name.endswith(".tgz"):
        with gzip.open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        return f"sha256:{h.hexdigest()}"
    if path.name.endswith(".tar.zst"):
        proc = subprocess.Popen(["zstd", "-dc", str(path)], stdout=subprocess.PIPE)
        assert proc.stdout is not None
        while chunk := proc.stdout.read(1 << 20):
            h.update(chunk)
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"zstd -dc failed with code {rc}")
        return f"sha256:{h.hexdigest()}"
    digest, _ = sha256_file(path)
    return digest


def _scheme() -> str:
    if REGISTRY == "localhost" or REGISTRY.startswith(("localhost:", "127.0.0.1", "[::1]")):
        return "http"
    return "https"


def get_bearer_token(repo: str, actions: str) -> str:
    if _scheme() == "http":
        return ""
    token_env = os.environ.get("GHCR_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    user_env = os.environ.get("GHCR_USER") or os.environ.get("GITHUB_ACTOR") or "wasmos-pkgs"
    query = urllib.parse.urlencode({"service": REGISTRY, "scope": f"repository:{repo}:{actions}"})
    url = f"https://{REGISTRY}/token?{query}"
    req = urllib.request.Request(url)
    if token_env:
        basic = base64.b64encode(f"{user_env}:{token_env}".encode("utf-8")).decode("ascii")
        req.add_header("Authorization", f"Basic {basic}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tok = data.get("token") or data.get("access_token")
    if not tok:
        raise RuntimeError(f"Registry token response missing token: {data}")
    return str(tok)


def api_request(
    method: str,
    url: str,
    token: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        body = e.read()
        return e.code, dict(e.headers.items()), body


def upload_blob_bytes(repo: str, token: str, payload: bytes) -> tuple[str, int]:
    digest = f"sha256:{hashlib.sha256(payload).hexdigest()}"
    base = f"{_scheme()}://{REGISTRY}"
    status, _, _ = api_request("HEAD", f"{base}/v2/{repo}/blobs/{digest}", token)
    if status == 200:
        return digest, len(payload)

    status, headers, body = api_request("POST", f"{base}/v2/{repo}/blobs/uploads/", token)
    if status not in (200, 202):
        raise RuntimeError(f"Initiate blob upload failed ({status}): {body.decode('utf-8', 'replace')}")
    loc = headers.get("Location") or headers.get("location")
    if not loc:
        raise RuntimeError("Blob upload response missing Location header")
    upload_url = urllib.parse.urljoin(base, loc)
    sep = "&" if "?" in upload_url else "?"
    put_url = f"{upload_url}{sep}digest={urllib.parse.quote(digest, safe=':')}"

    status, _, body = api_request(
        "PUT",
        put_url,
        token,
        data=payload,
        headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(payload))},
    )
    if status not in (200, 201):
        raise RuntimeError(f"Blob PUT failed ({status}): {body.decode('utf-8', 'replace')}")
    return digest, len(payload)


def upload_blob_file(repo: str, token: str, path: pathlib.Path) -> tuple[str, int]:
    digest, size = sha256_file(path)
    base = f"{_scheme()}://{REGISTRY}"
    status, _, _ = api_request("HEAD", f"{base}/v2/{repo}/blobs/{digest}", token)
    if status == 200:
        print(f"Blob {digest[:19]}... already exists on {REGISTRY}", flush=True)
        return digest, size

    status, headers, body = api_request("POST", f"{base}/v2/{repo}/blobs/uploads/", token)
    if status not in (200, 202):
        raise RuntimeError(f"Initiate blob upload failed ({status}): {body.decode('utf-8', 'replace')}")
    loc = headers.get("Location") or headers.get("location")
    if not loc:
        raise RuntimeError("Blob upload response missing Location header")
    upload_url = urllib.parse.urljoin(base, loc)
    sep = "&" if "?" in upload_url else "?"
    put_url = f"{upload_url}{sep}digest={urllib.parse.quote(digest, safe=':')}"

    cmd = ["curl", "-fsSL", "-X", "PUT", "-H", "Content-Type: application/octet-stream"]
    if token:
        cmd.extend(["-H", f"Authorization: Bearer {token}"])
    cmd.extend(["-T", str(path), put_url])
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"curl blob upload failed: {res.stderr}")
    return digest, size


def push_oci_archive(
    repo: str,
    tags: list[str],
    archive: pathlib.Path,
    *,
    arch: str = "wasm64",
    os_name: str = "linux",
    annotations: dict[str, str] | None = None,
    labels: dict[str, str] | None = None,
) -> str:
    token = get_bearer_token(repo, "pull,push")
    layer_media = (
        OCI_LAYER_ZSTD_MEDIA_TYPE
        if archive.name.endswith(".tar.zst")
        else OCI_LAYER_GZIP_MEDIA_TYPE
    )
    diff_id = uncompressed_sha256(archive)
    layer_digest, layer_size = upload_blob_file(repo, token, archive)

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest_annotations = {
        "org.opencontainers.image.source": SOURCE_URL,
        "org.opencontainers.image.created": now,
    }
    if annotations:
        manifest_annotations.update(annotations)
    config_labels = dict(manifest_annotations)
    if labels:
        config_labels.update(labels)
        manifest_annotations.update(labels)

    config_doc = {
        "created": now,
        "architecture": arch,
        "os": os_name,
        "config": {
            "Labels": config_labels,
        },
        "rootfs": {
            "type": "layers",
            "diff_ids": [diff_id],
        },
    }
    config_bytes = json.dumps(config_doc, separators=(",", ":"), sort_keys=True).encode("utf-8")
    config_digest, config_size = upload_blob_bytes(repo, token, config_bytes)

    manifest_doc = {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST_MEDIA_TYPE,
        "config": {
            "mediaType": OCI_CONFIG_MEDIA_TYPE,
            "digest": config_digest,
            "size": config_size,
        },
        "layers": [
            {
                "mediaType": layer_media,
                "digest": layer_digest,
                "size": layer_size,
            }
        ],
        "annotations": manifest_annotations,
    }
    manifest_bytes = json.dumps(manifest_doc, separators=(",", ":"), sort_keys=True).encode("utf-8")
    manifest_digest = f"sha256:{hashlib.sha256(manifest_bytes).hexdigest()}"

    base = f"{_scheme()}://{REGISTRY}"
    for tag in tags:
        status, _, body = api_request(
            "PUT",
            f"{base}/v2/{repo}/manifests/{tag}",
            token,
            data=manifest_bytes,
            headers={"Content-Type": OCI_MANIFEST_MEDIA_TYPE},
        )
        if status not in (200, 201):
            raise RuntimeError(
                f"Manifest PUT {repo}:{tag} failed ({status}): {body.decode('utf-8', 'replace')}"
            )
        print(f"Pushed {REGISTRY}/{repo}:{tag} ({manifest_digest[:19]}..., {layer_size} bytes)", flush=True)
    return manifest_digest


def _verify_manifest_abi(repo: str, ref: str, manifest: dict[str, object], expected_abi: int | None) -> int | None:
    annotations = manifest.get("annotations")
    raw_abi = annotations.get(ABI_LABEL_KEY) if isinstance(annotations, dict) else None
    parsed_abi: int | None = None
    if raw_abi is not None:
        try:
            parsed_abi = int(str(raw_abi).strip())
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid {ABI_LABEL_KEY}={raw_abi!r} in manifest {repo} ({ref})"
            ) from exc
    if expected_abi is not None:
        if parsed_abi is None:
            if expected_abi > 1:
                raise RuntimeError(
                    f"ABI mismatch: {repo} ({ref}) has no {ABI_LABEL_KEY} annotation (legacy ABI v1), expected ABI v{expected_abi}"
                )
        elif parsed_abi != expected_abi:
            raise RuntimeError(
                f"ABI mismatch: {repo} ({ref}) is ABI v{parsed_abi}, expected ABI v{expected_abi}"
            )
    return parsed_abi


def resolve_manifest_info(
    repo: str,
    ref: str,
    *,
    expected_abi: int | None = None,
) -> dict[str, object]:
    """Fetch a manifest by tag or digest and return verified digest + layer + ABI metadata."""
    token = get_bearer_token(repo, "pull")
    base = f"{_scheme()}://{REGISTRY}"
    status, _, body = api_request(
        "GET",
        f"{base}/v2/{repo}/manifests/{ref}",
        token,
        headers={"Accept": f"{OCI_MANIFEST_MEDIA_TYPE}, application/vnd.docker.distribution.manifest.v2+json"},
    )
    if status != 200:
        raise RuntimeError(
            f"Manifest GET {repo} ({ref}) failed ({status}): {body.decode('utf-8', 'replace')}"
        )
    actual_manifest_digest = f"sha256:{hashlib.sha256(body).hexdigest()}"
    if ref.startswith("sha256:") and actual_manifest_digest != ref:
        raise RuntimeError(
            f"Manifest digest mismatch for {repo}@{ref}: got {actual_manifest_digest}"
        )
    manifest = json.loads(body.decode("utf-8"))
    layers = manifest.get("layers", [])
    if not layers:
        raise RuntimeError(f"Manifest {repo} ({ref}) contains no layers")
    parsed_abi = _verify_manifest_abi(repo, ref, manifest, expected_abi)
    return {
        "manifest_digest": actual_manifest_digest,
        "layer_digest": str(layers[0]["digest"]),
        "layers": layers,
        "annotations": manifest.get("annotations", {}),
        "abi": parsed_abi,
        "token": token,
    }


def pull_oci_archive(
    repo: str,
    ref: str,
    dest: pathlib.Path,
    *,
    strip_usr: bool = False,
    expected_abi: int | None = None,
    expected_manifest_digest: str | None = None,
    expected_layer_digest: str | None = None,
) -> tuple[str, str]:
    info = resolve_manifest_info(repo, ref, expected_abi=expected_abi)
    manifest_digest = str(info["manifest_digest"])
    if expected_manifest_digest and manifest_digest != expected_manifest_digest:
        raise RuntimeError(
            f"Manifest digest mismatch for {repo} ({ref}): expected {expected_manifest_digest}, got {manifest_digest}"
        )
    layers = info["layers"]
    assert isinstance(layers, list)
    first_layer_digest = str(info["layer_digest"])
    if expected_layer_digest and first_layer_digest != expected_layer_digest:
        raise RuntimeError(
            f"Layer digest mismatch for {repo} ({ref}): expected {expected_layer_digest}, got {first_layer_digest}"
        )

    token = str(info["token"])
    base = f"{_scheme()}://{REGISTRY}"
    dest.mkdir(parents=True, exist_ok=True)
    for layer in layers:
        digest = str(layer["digest"])
        media = str(layer.get("mediaType", ""))
        is_zstd = "zstd" in media
        suffix = ".tar.zst" if is_zstd else ".tar.gz"
        tmp_blob = dest / f".oci-layer-{digest.split(':')[-1][:12]}{suffix}"
        try:
            cmd = ["curl", "-fsSL", "-o", str(tmp_blob)]
            if token:
                cmd.extend(["-H", f"Authorization: Bearer {token}"])
            cmd.append(f"{base}/v2/{repo}/blobs/{digest}")
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"curl blob download failed: {res.stderr}")
            actual, _ = sha256_file(tmp_blob)
            if actual != digest:
                raise RuntimeError(f"Digest mismatch for {repo} ({ref}): expected {digest}, got {actual}")

            tar_cmd = ["tar"]
            if is_zstd:
                tar_cmd.append("--zstd")
            else:
                tar_cmd.append("-z")
            tar_cmd.extend(["-xf", str(tmp_blob), "-C", str(dest)])
            if strip_usr:
                tar_cmd.extend(["--strip-components=1", "usr"])
            subprocess.run(tar_cmd, check=True)
        finally:
            if tmp_blob.exists():
                tmp_blob.unlink()
    sep = "@" if ref.startswith("sha256:") else ":"
    print(f"Pulled {REGISTRY}/{repo}{sep}{ref} -> {dest}", flush=True)
    return manifest_digest, first_layer_digest


def fetch_index(org: str, abi_major: int) -> dict[str, object]:
    """Fetch and validate `ghcr.io/<org>/index:v<abi_major>` (never `:latest`)."""
    repo = f"{org}/index"
    tag = f"v{abi_major}"
    info = resolve_manifest_info(repo, tag, expected_abi=abi_major)
    layer_digest = str(info["layer_digest"])
    token = str(info["token"])
    base = f"{_scheme()}://{REGISTRY}"
    status, _, payload = api_request("GET", f"{base}/v2/{repo}/blobs/{layer_digest}", token)
    if status != 200:
        raise RuntimeError(f"Blob GET {repo}@{layer_digest} failed ({status})")
    actual = f"sha256:{hashlib.sha256(payload).hexdigest()}"
    if actual != layer_digest:
        raise RuntimeError(f"Index layer digest mismatch: expected {layer_digest}, got {actual}")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.name.lstrip("./") == "index.json":
                f = tf.extractfile(member)
                assert f is not None
                doc = json.loads(f.read().decode("utf-8"))
                idx_abi = int(doc.get("abi", 1))
                if idx_abi != abi_major:
                    raise RuntimeError(
                        f"ABI mismatch: {repo}:{tag} index.json declares abi={idx_abi}, expected {abi_major}"
                    )
                return doc
    raise RuntimeError(f"{repo}:{tag} archive did not contain index.json")


def _load_local_artifacts(artifacts_dir: pathlib.Path | None, abi_major: int) -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    if artifacts_dir is None or not artifacts_dir.is_dir():
        return found
    for path in sorted(artifacts_dir.rglob("*.artifact.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        name = str(rec["name"])
        rec_abi = int(rec.get("abi", 0))
        if rec_abi != abi_major:
            raise SystemExit(
                f"Artifact {path} has abi={rec_abi}, expected abi={abi_major}"
            )
        found[name] = rec
    return found


def cmd_publish_index(
    repo_root: pathlib.Path,
    org: str,
    dry_run: bool,
    artifacts_dir: pathlib.Path | None = None,
) -> dict[str, object]:
    fetch_tc = _load_fetch_toolchain()
    manifest_path = repo_root / "toolchain.toml"
    abi_major = int(fetch_tc.get_abi_major(manifest_path))
    toolchain_digest = str(fetch_tc.get_toolchain_digest(manifest_path))
    rebuilt = _load_local_artifacts(artifacts_dir, abi_major)

    pkgs_dir = repo_root / "packages"
    entries: list[dict[str, object]] = []
    for pkg_toml in sorted(pkgs_dir.glob("*/pkg.toml")):
        data = tomllib.loads(pkg_toml.read_text(encoding="utf-8"))
        pkg = data["package"]
        assert isinstance(pkg, dict)
        min_abi = int(pkg.get("min_abi", 1))
        if min_abi > abi_major:
            continue

        name = str(pkg["name"])
        version = str(pkg["version"])
        rev = int(pkg.get("rev", 0))
        full_ver = f"{version}-r{rev}"
        abi_tag = f"v{abi_major}-{full_ver}"

        manifest_digest = ""
        layer_digest = ""
        if name in rebuilt:
            rec = rebuilt[name]
            manifest_digest = str(rec.get("manifest_digest", ""))
            layer_digest = str(rec.get("layer_digest", ""))
        elif not dry_run:
            info = resolve_manifest_info(f"{org}/{name}", abi_tag, expected_abi=abi_major)
            manifest_digest = str(info["manifest_digest"])
            layer_digest = str(info["layer_digest"])

        if not dry_run and not manifest_digest:
            raise SystemExit(
                f"Missing manifest digest for {org}/{name}:{abi_tag} when publishing ABI v{abi_major} index"
            )

        image_ref = (
            f"{REGISTRY}/{org}/{name}@{manifest_digest}"
            if manifest_digest
            else f"{REGISTRY}/{org}/{name}:{abi_tag}"
        )
        entries.append(
            {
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
                "build_deps": pkg.get("build_deps", []),
                "runtime_deps": pkg.get("runtime_deps", []),
                "image": image_ref,
                "manifest_digest": manifest_digest,
                "layer_digest": layer_digest,
            }
        )

    index_doc: dict[str, object] = {
        "schema": 2,
        "abi": abi_major,
        "arch": "wasm64",
        "os": "linux",
        "triple": "wasm64-submilli-linux-musl",
        "toolchain_digest": toolchain_digest,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packages": entries,
    }
    index_bytes = (json.dumps(index_doc, indent=2) + "\n").encode("utf-8")

    dist_dir = repo_root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_tgz = dist_dir / f"index-v{abi_major}.tar.gz"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        ti = tarfile.TarInfo(name="index.json")
        ti.size = len(index_bytes)
        ti.mode = 0o644
        ti.mtime = 1_700_000_000
        tf.addfile(ti, io.BytesIO(index_bytes))
    with out_tgz.open("wb") as raw_out, gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
        gz.write(raw.getvalue())

    print(f"Generated ABI v{abi_major} index ({len(entries)} packages) -> {out_tgz}", flush=True)
    if not dry_run:
        push_oci_archive(
            f"{org}/index",
            [f"v{abi_major}"],
            out_tgz,
            annotations={
                "org.opencontainers.image.description": f"wasmos-pkgs ABI v{abi_major} package index",
                ABI_LABEL_KEY: str(abi_major),
                "org.wasmos.toolchain.digest": toolchain_digest,
            },
        )
    return index_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="OCI Distribution v2 helper for wasmos-pkgs")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_push = sub.add_parser("push")
    p_push.add_argument("--repo", required=True, help="Repository path, e.g. wasmos-pkgs/bash")
    p_push.add_argument("--tag", action="append", required=True, help="Tag(s) to push")
    p_push.add_argument("--file", type=pathlib.Path, required=True)
    p_push.add_argument("--arch", default="wasm64")
    p_push.add_argument("--os", dest="os_name", default="linux")
    p_push.add_argument("--annotation", action="append", default=[])

    p_pull = sub.add_parser("pull")
    p_pull.add_argument("--repo", required=True)
    p_pull.add_argument("--tag", required=True, help="Tag or sha256:... manifest digest")
    p_pull.add_argument("--dest", type=pathlib.Path, required=True)
    p_pull.add_argument("--strip-usr", action="store_true")
    p_pull.add_argument("--abi", type=int, default=None)

    p_idx = sub.add_parser("publish-index")
    p_idx.add_argument("--org", default=DEFAULT_ORG)
    p_idx.add_argument("--artifacts-dir", type=pathlib.Path, default=None)
    p_idx.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    if args.cmd == "push":
        ann: dict[str, str] = {}
        for item in args.annotation:
            k, v = item.split("=", 1)
            ann[k] = v
        push_oci_archive(
            args.repo,
            args.tag,
            args.file,
            arch=args.arch,
            os_name=args.os_name,
            annotations=ann,
        )
    elif args.cmd == "pull":
        pull_oci_archive(args.repo, args.tag, args.dest, strip_usr=args.strip_usr, expected_abi=args.abi)
    elif args.cmd == "publish-index":
        cmd_publish_index(
            pathlib.Path(__file__).resolve().parents[1],
            args.org,
            args.dry_run,
            artifacts_dir=args.artifacts_dir,
        )


if __name__ == "__main__":
    main()
