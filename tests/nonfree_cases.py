"""Offline contracts for the local-only Windows nonfree launcher."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

import local_nonfree as nf
import manifest_tool
import pgo_release as pr
import target_policy
from profile_cases import sample_proof


class NonfreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = nf.load(nf.ROOT / "toolchain.lock.json")

    def test_isolated_products(self):
        path = self.root / "manifest.json"
        for channel in ("stable", "nightly"):
            for product in nf.PRODUCTS:
                order = nf.compose(path, channel, product)
                self.assertEqual(order[-1], "ffmpeg" if product == "ffmpeg" else "mpv")
                i = order.index("ffmpeg")
                self.assertEqual(order[i - 2:i], ["fdk-aac", "mpeghdec"])
                stages = self.root / "stages.tsv"
                stages.write_text("\n".join(order))
                names = target_policy.pgo_stages(stages, product == "ffmpeg").split(",")
                self.assertEqual("mpv" in names, product != "ffmpeg")
                if product == "ffmpeg":
                    with self.assertRaises(ValueError):
                        target_policy.pgo_stages(stages)
                with self.assertRaisesRegex(manifest_tool.ManifestError, "nonfree_only"):
                    manifest_tool.validate_manifest(path, profile="full", license_mode="gpl",
                                                    channel=channel, repo_root=nf.ROOT)
        with self.assertRaises(ValueError):
            nf.compose(path, "stable", "unexpected")

    def test_dry_run_and_container(self):
        output = subprocess.check_output([sys.executable, "-B", nf.__file__, "--dry-run",
                                          "--channel", "daily", "--product", "mpv"],
                                         env={**nf.os.environ, "GITHUB_ACTIONS": ""}, text=True)
        self.assertIn("nightly x86-64 mpv", output)
        image = self.lock["image_repo"] + "@" + self.lock["image_digest"]
        self.assertIn(image, output)
        args = mock.Mock(arch="x86-64-v3", product="mpv", channel="nightly", check=False, pgo="auto")
        with self.assertRaises(ValueError):
            nf.docker_args(args, image, 4096, 8, "a" * 64, self.root)
        with mock.patch.object(nf.os, "getuid", create=True, return_value=1000), \
                mock.patch.object(nf.os, "getgid", create=True, return_value=1000):
            cmd = nf.docker_args(args, image, 12288, 16, "a" * 64, self.root)
        self.assertIn(image, cmd)
        self.assertIn("10240m", cmd)
        self.assertIn("12288m", cmd)
        self.assertNotIn("--pgo-train", cmd)
        self.assertNotIn("--privileged", cmd)

    def test_missing_pgo(self):
        error = HTTPError("offline", 404, "absent", None, None)
        with mock.patch.object(nf.profile_store, "download", side_effect=error) as get:
            self.assertFalse(nf.profiles("off", self.root, self.lock, {}))
            get.assert_not_called()
            self.assertFalse(nf.profiles("auto", self.root / "auto", self.lock, {}))
            with self.assertRaisesRegex(ValueError, "PGO required"):
                nf.profiles("required", self.root / "required", self.lock, {})

    def test_matched_pgo_and_corruption(self):
        pins = {k: {"commit": "a" * 40} for k in pr.REQUIRED_UPSTREAM_KEYS}
        pins["zlib"]["commit"] = nf.load(nf.ROOT / "packages/manifest.json")["packages"]["zlib"]["sha256"]
        files = {f"pgo-clang-{a}.profdata": a.encode() for a in pr.VALID_ARCHES}
        sums = {k: sha256(v).hexdigest() for k, v in files.items()}
        metadata = dict(schema_version=1, repository=nf.REPO, license=pr.PGO_LICENSE,
                        clang_version=self.lock["clang_version"], builder_commit="a" * 64,
                        toolchain_digest=self.lock["image_digest"], cfg_enabled=True,
                        built_utc=datetime.now(timezone.utc).isoformat(), fp_contract_mode="on",
                        auto_init_flags=pr.AUTO_INIT_FLAGS,
                        upstream_commits={k: v["commit"] for k, v in pins.items()},
                        hot_targets=list(pr.REQUIRED_HOT_TARGETS),
                        archives={k: dict(sha256=sums[k], size_bytes=len(v)) for k, v in files.items()})
        files["SHA256SUMS-pgo.txt"] = "".join(f"{h}  {k}\n" for k, h in sums.items()).encode()

        metadata.update(coverage={a: sample_proof(sums[f"pgo-clang-{a}.profdata"]) for a in pr.VALID_ARCHES},
                        channel="nightly", version=nf.profile_store.version("nightly"),
                        sources=dict(metadata["upstream_commits"]), policy=nf.profile_store.policy(),
                        generation="test")
        files["revisions-pgo.json"] = json.dumps(dict(channel="nightly", license="gpl", profile="full",
            source_stamp="test", toolchain_digest=self.lock["image_digest"], verification_complete=True,
            manifest_sha256=metadata["policy"]["inputs"]["manifest.json"],
            source_receipts_by_arch=dict.fromkeys(pr.VALID_ARCHES, {}),
            repo_sha=metadata["builder_commit"], upstream_commits=metadata["sources"])).encode()

        def fetch(stage, channel):
            for name in nf.profile_store.FILES:
                save_asset(stage / name)

        def save_asset(path):
            if path.name == "pgo-metadata.json":
                nf.save(path, metadata)
            else:
                path.write_bytes(files[path.name])

        with mock.patch.object(nf.profile_store, "download", fetch), mock.patch.object(nf.profile_store, "ahead", side_effect=ValueError):
            self.assertTrue(nf.profiles("required", self.root / "ok", self.lock, pins))
            stale = dict(pins, zlib={"commit": "b" * 40})
            self.assertFalse(nf.profiles("auto", self.root / "stale", self.lock, stale))
            pins["mpv"]["commit"] = "b" * 40
            self.assertFalse(nf.profiles("auto", self.root / "drift", self.lock, pins))
            del pins["mpv"]
            self.assertTrue(nf.profiles("auto", self.root / "ffmpeg", self.lock, pins))
            files["pgo-clang-x86-64.profdata"] = b"corrupt"
            self.assertFalse(nf.profiles("auto", self.root / "bad", self.lock, pins))
            with self.assertRaises(ValueError):
                nf.profiles("required", self.root / "bad", self.lock, pins)

    def test_nonfree_notices(self):
        src, dest = self.root / "src", self.root / "stage"
        revisions = self.root / "revisions.json"
        nf.save(revisions, dict(profile="full", license="nonfree"))
        for path in ("vvenc/LICENSE.txt", "vvdec/LICENSE.txt", "lcevcdec/LICENSE.md",
                     "lcevcdec/COPYING", "fdk-aac/NOTICE", "mpeghdec/LICENSE.txt"):
            (src / path).parent.mkdir(exist_ok=True, parents=True)
            (src / path).write_bytes(b"notice")
        cmd = [sys.executable, "-B", str(nf.ROOT / "scripts/bundle_licenses.py"), "--license", "nonfree",
               "--repo-license", str(nf.ROOT / "licenses/NONFREE.txt"), "--revisions", str(revisions),
               "--src-dir", str(src), "--out-dir", str(dest), "--package", "mpv"]
        first = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("fdk-aac-NOTICE-xhe-aac", first.stderr)
        (src / "fdk-aac/NOTICE-xhe-aac").write_bytes(b"xhe")
        subprocess.run(cmd, check=True)
        self.assertEqual((dest / "LICENSES/third-party/fdk-aac-NOTICE-xhe-aac").read_bytes(), b"xhe")
        self.assertIn("DO NOT REDISTRIBUTE", (dest / "LICENSE.txt").read_text(encoding="utf-8"))
