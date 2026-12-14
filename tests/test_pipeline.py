#!/usr/bin/env python3
"""Unit tests for M0-04 (digest-pinned toolchain) and M0-15 (ABI-versioned package pipeline)."""

from __future__ import annotations

import gzip
import hashlib
import http.server
import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MockOciRegistry:
    """In-memory HTTP OCI Distribution v2 server for testing push/pull/index."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.manifests: dict[tuple[str, str], bytes] = {}
        self.pushed_tags: list[tuple[str, str]] = []
        self.uploads: dict[str, str] = {}

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_HEAD(self) -> None:
                if "/blobs/" in self.path:
                    digest = self.path.rsplit("/blobs/", 1)[1]
                    if digest in outer.blobs:
                        self.send_response(200)
                        self.end_headers()
                        return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if self.path.endswith("/blobs/uploads/"):
                    repo = self.path[len("/v2/") : -len("/blobs/uploads/")]
                    uid = str(len(outer.uploads) + 1)
                    outer.uploads[uid] = repo
                    self.send_response(202)
                    self.send_header("Location", f"/v2/{repo}/blobs/uploads/{uid}")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if "/blobs/uploads/" in self.path:
                    digest = self.path.split("digest=", 1)[1].replace("%3A", ":")
                    outer.blobs[digest] = body
                    self.send_response(201)
                    self.end_headers()
                    return
                if "/manifests/" in self.path:
                    rest = self.path[len("/v2/") :]
                    repo, tag = rest.split("/manifests/", 1)
                    outer.manifests[(repo, tag)] = body
                    md = f"sha256:{hashlib.sha256(body).hexdigest()}"
                    outer.manifests[(repo, md)] = body
                    outer.pushed_tags.append((repo, tag))
                    self.send_response(201)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                if "/manifests/" in self.path:
                    rest = self.path[len("/v2/") :]
                    repo, ref = rest.split("/manifests/", 1)
                    data = outer.manifests.get((repo, ref))
                    if data is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.oci.image.manifest.v1+json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if "/blobs/" in self.path:
                    digest = self.path.rsplit("/blobs/", 1)[1]
                    data = outer.blobs.get(digest)
                    if data is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(404)
                self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addr = f"127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class PipelineTests(unittest.TestCase):
    def test_toml_loader_fallback_matches_stdlib(self) -> None:
        toml_loader = load_script("toml_loader_test", "toml_loader.py")
        text = (REPO_ROOT / "toolchain.toml").read_text(encoding="utf-8")
        std_parsed = toml_loader.loads(text)
        orig = toml_loader._tomllib
        try:
            toml_loader._tomllib = None
            fallback_parsed = toml_loader.loads(text)
        finally:
            toml_loader._tomllib = orig
        self.assertEqual(std_parsed, fallback_parsed)

    def test_toolchain_manifest_requires_pinned_digests(self) -> None:
        fetch_tc = load_script("fetch_toolchain_test", "fetch-toolchain.py")
        cfg = fetch_tc.load_toolchain_manifest(REPO_ROOT / "toolchain.toml")
        self.assertGreaterEqual(cfg["abi_major"], 1)
        self.assertTrue(cfg["digests"])
        digest = fetch_tc.get_toolchain_digest(REPO_ROOT / "toolchain.toml")
        self.assertTrue(digest.startswith("sha256:"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            with self.assertRaises(SystemExit) as ctx:
                fetch_tc.fetch_and_extract(
                    str(cfg["repo"]),
                    "nonexistent-tag",
                    "unpinned-asset.tar.zst",
                    tmp_path / "cache",
                    tmp_path / "dest",
                    manifest_path=REPO_ROOT / "toolchain.toml",
                )
            self.assertIn("no pinned SHA-256 digest", str(ctx.exception))

    def test_plan_ci_dependency_waves_and_abi_filtering(self) -> None:
        plan_ci = load_script("plan_ci_test", "plan-ci.py")

        pkgs_v1 = plan_ci.load_packages(abi_major=1)
        self.assertNotIn("clang", pkgs_v1)
        self.assertNotIn("rustc", pkgs_v1)
        self.assertIn("postlink", pkgs_v1)
        self.assertIn("musl-dev", pkgs_v1)
        self.assertIn("libcxx-dev", pkgs_v1)

        waves_v1 = plan_ci.compute_waves(pkgs_v1, set(pkgs_v1.keys()))
        self.assertLessEqual(len(waves_v1), plan_ci.MAX_WAVES)
        wave_of = {name: idx for idx, wave in enumerate(waves_v1) for name in wave}
        self.assertEqual(set(wave_of.keys()), set(pkgs_v1.keys()))
        for name, pkg in pkgs_v1.items():
            for dep in pkg.get("build_deps", []):
                self.assertLess(
                    wave_of[dep],
                    wave_of[name],
                    f"build_dep '{dep}' must build before '{name}'",
                )

        pkgs_v2 = plan_ci.load_packages(abi_major=2)
        self.assertIn("clang", pkgs_v2)
        self.assertIn("rustc", pkgs_v2)

        # CLI `--packages all` rebuilds the entire eligible world in one dispatch
        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plan-ci.py"), "--packages", "all", "--abi", "2"],
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(res.stdout)
        self.assertEqual(out["abi_major"], 2)
        self.assertEqual(out["total_packages"], len(pkgs_v2))

    def test_package_check_accepts_static_riscv64_executables(self) -> None:
        build_pkg = load_script("build_pkg_check", "build-pkg.py")

        def elf(machine: int, interp: bool) -> bytes:
            header = bytearray(64)
            header[:6] = b"\x7fELF\x02\x01"
            # e_type ET_EXEC, e_machine, then e_phoff, e_phentsize, e_phnum.
            header[16:20] = (2).to_bytes(2, "little") + machine.to_bytes(2, "little")
            header[32:40] = (64).to_bytes(8, "little")
            header[54:58] = (56).to_bytes(2, "little") + (2).to_bytes(2, "little")
            load = (1).to_bytes(4, "little") + bytes(52)
            second = (3 if interp else 4).to_bytes(4, "little") + bytes(52)
            return bytes(header) + load + second

        self.assertTrue(build_pkg.is_static_riscv64_elf(elf(243, interp=False)))
        self.assertFalse(build_pkg.is_static_riscv64_elf(elf(243, interp=True)))
        self.assertFalse(build_pkg.is_static_riscv64_elf(elf(62, interp=False)))
        self.assertFalse(build_pkg.is_static_riscv64_elf(elf(243, interp=False)[:100]))

        with tempfile.TemporaryDirectory() as tmp:
            dest = pathlib.Path(tmp)
            tool = dest / "usr/local/go/bin/go"
            tool.parent.mkdir(parents=True)
            tool.write_bytes(elf(243, interp=False))
            tool.chmod(0o755)
            pkg = {"name": "go", "kind": "runtime"}
            self.assertEqual(build_pkg.verify_outputs(pkg, dest), ["/usr/local/go/bin/go"])
            tool.write_bytes(elf(62, interp=False))
            with self.assertRaises(SystemExit):
                build_pkg.verify_outputs(pkg, dest)

    def test_package_check_accepts_aarch64_elf_binaries(self) -> None:
        build_pkg = load_script("build_pkg_aarch64_check", "build-pkg.py")

        def elf(e_type: int, machine: int, interp: bool) -> bytes:
            header = bytearray(64)
            header[:6] = b"\x7fELF\x02\x01"
            header[16:20] = e_type.to_bytes(2, "little") + machine.to_bytes(2, "little")
            header[32:40] = (64).to_bytes(8, "little")
            header[54:58] = (56).to_bytes(2, "little") + (2).to_bytes(2, "little")
            load = (1).to_bytes(4, "little") + bytes(52)
            second = (3 if interp else 4).to_bytes(4, "little") + bytes(52)
            return bytes(header) + load + second

        self.assertTrue(build_pkg.is_aarch64_elf(elf(3, 183, interp=False)))
        self.assertTrue(build_pkg.is_aarch64_elf(elf(2, 183, interp=True)))
        self.assertFalse(build_pkg.is_aarch64_elf(elf(3, 62, interp=False)))
        self.assertFalse(build_pkg.is_aarch64_elf(elf(3, 183, interp=False)[:100]))

        with tempfile.TemporaryDirectory() as tmp:
            dest = pathlib.Path(tmp)
            ld = dest / "lib/ld-musl-aarch64.so.1"
            ld.parent.mkdir(parents=True)
            ld.write_bytes(elf(3, 183, interp=False))
            ld.chmod(0o755)
            pkg = {"name": "musl-aarch64", "kind": "runtime"}
            self.assertEqual(build_pkg.verify_outputs(pkg, dest), ["/lib/ld-musl-aarch64.so.1"])

    def test_no_latest_in_pipeline_scripts(self) -> None:
        for rel in (
            "scripts/oci.py",
            "scripts/build-pkg.py",
            "scripts/fetch-toolchain.py",
            "scripts/plan-ci.py",
            ".github/workflows/ci.yml",
        ):
            content = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn('":latest"', content, f"Found :latest in {rel}")
            self.assertNotIn('["latest"]', content, f"Found ['latest'] in {rel}")
            self.assertNotIn('"latest"]', content, f"Found 'latest' tag push in {rel}")

    def test_oci_abi_labels_digest_pull_and_index(self) -> None:
        oci = load_script("oci_test", "oci.py")
        build_pkg = load_script("build_pkg_test", "build-pkg.py")
        reg = MockOciRegistry()
        orig_registry = oci.REGISTRY
        orig_build_registry = build_pkg.oci.REGISTRY
        try:
            oci.REGISTRY = reg.addr
            build_pkg.oci.REGISTRY = reg.addr
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                pkg_root = tmp_path / "pkg"
                (pkg_root / "usr/include").mkdir(parents=True)
                (pkg_root / "usr/include/zlib.h").write_text("/* zlib */\n", encoding="utf-8")
                tgz = tmp_path / "zlib-v2-1.3.1-r1.tar.gz"
                build_pkg.create_reproducible_tgz(pkg_root, tgz)

                md = oci.push_oci_archive(
                    "wasmos-pkgs/zlib",
                    ["v2-1.3.1-r1", "v2-1.3.1"],
                    tgz,
                    annotations={oci.ABI_LABEL_KEY: "2", "org.wasmos.pkg.name": "zlib"},
                )
                # Ensure no `latest` tag was pushed
                self.assertNotIn(("wasmos-pkgs/zlib", "latest"), reg.pushed_tags)

                # Verify both manifest annotations AND image config Labels carry org.wasmos.abi="2"
                manifest = json.loads(reg.manifests[("wasmos-pkgs/zlib", "v2-1.3.1-r1")].decode("utf-8"))
                self.assertEqual(manifest["annotations"]["org.wasmos.abi"], "2")
                cfg_digest = manifest["config"]["digest"]
                cfg_doc = json.loads(reg.blobs[cfg_digest].decode("utf-8"))
                self.assertEqual(cfg_doc["config"]["Labels"]["org.wasmos.abi"], "2")

                # Pulling by immutable digest with matching ABI v2 succeeds
                out_dir = tmp_path / "sysroot"
                pulled_md, pulled_ld = oci.pull_oci_archive(
                    "wasmos-pkgs/zlib",
                    md,
                    out_dir,
                    strip_usr=True,
                    expected_abi=2,
                    expected_manifest_digest=md,
                )
                self.assertEqual(pulled_md, md)
                self.assertTrue((out_dir / "include/zlib.h").is_file())

                # Pulling a v2 artifact when expecting ABI v1 MUST fail
                with self.assertRaises(RuntimeError) as ctx:
                    oci.pull_oci_archive("wasmos-pkgs/zlib", md, tmp_path / "bad", expected_abi=1)
                self.assertIn("ABI mismatch", str(ctx.exception))

                # Build a v2 index containing zlib by digest and verify install_build_deps uses digest
                idx_doc = {
                    "schema": 2,
                    "abi": 2,
                    "arch": "wasm64",
                    "os": "linux",
                    "triple": "wasm64-submilli-linux-musl",
                    "packages": [
                        {
                            "name": "zlib",
                            "abi": 2,
                            "version": "1.3.1",
                            "rev": 1,
                            "full_version": "1.3.1-r1",
                            "tag": "v2-1.3.1-r1",
                            "image": f"{reg.addr}/wasmos-pkgs/zlib@{md}",
                            "manifest_digest": md,
                            "layer_digest": pulled_ld,
                        }
                    ],
                }
                idx_bytes = json.dumps(idx_doc).encode("utf-8")
                idx_tgz = tmp_path / "index-v2.tar.gz"
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w") as tf:
                    ti = tarfile.TarInfo(name="index.json")
                    ti.size = len(idx_bytes)
                    tf.addfile(ti, io.BytesIO(idx_bytes))
                with idx_tgz.open("wb") as raw_out, gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
                    gz.write(raw.getvalue())
                oci.push_oci_archive(
                    "wasmos-pkgs/index",
                    ["v2"],
                    idx_tgz,
                    annotations={oci.ABI_LABEL_KEY: "2"},
                )

                sysroot2 = tmp_path / "sysroot2"
                used = build_pkg.install_build_deps(["zlib"], sysroot2, "wasmos-pkgs", 2, None)
                self.assertEqual(used["zlib"], md)
                self.assertTrue((sysroot2 / "include/zlib.h").is_file())
        finally:
            oci.REGISTRY = orig_registry
            build_pkg.oci.REGISTRY = orig_build_registry
            reg.close()


if __name__ == "__main__":
    unittest.main()
