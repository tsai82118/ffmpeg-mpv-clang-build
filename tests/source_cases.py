"""Offline archive, Git and HTTP fixtures for source selection and revision handoff."""

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import urllib.error
from unittest import mock
import zipfile

import manifest_tool as mt
import release_revisions as rr
import source_evidence as evidence
import source_git as sg

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://codeberg.org/ccxvii/mujs.git"
MIRROR = "https://github.com/ArtifexSoftware/mujs.git"


def fixture():
    return dict(name="mujs", repo=ORIGIN, ref_kind="branch", ref="master", git_mirrors=[MIRROR])


class SourceTests(unittest.TestCase):
    def test_api_authority_and_transport_order(self):
        # Original Git unavailable (31), successful API with independently verified copy (35).
        sha = "a" * 40

        # Exercise the actual URL construction, JSON parser and HTTP error path
        # without opening a socket or inheriting system proxy settings.
        payload = dict(name="master", commit=dict(id=sha))
        status = 200

        def response(request, *, timeout):
            self.assertEqual(request.full_url, "https://codeberg.org/api/v1/repos/ccxvii/mujs/branches/master")
            self.assertGreater(timeout, 0)
            stream = io.BytesIO(json.dumps(payload).encode())
            if status != 200:
                raise urllib.error.HTTPError(request.full_url, status, "timeout", {}, stream)
            return stream

        def lookup(url, ref, kind):
            if url == ORIGIN:
                raise sg.GitError("ls-remote", 128, sg.classify("HTTP 504"))
            self.assertEqual(url, MIRROR)
            return kind, sha

        with mock.patch("urllib.request.OpenerDirector.open", side_effect=response), \
                mock.patch.object(sg, "time"), mock.patch.object(sg, "lookup", side_effect=lookup):
            entry = dict(fixture(), **sg.resolve(fixture()))
            self.assertEqual(sg.routes(entry), [MIRROR, ORIGIN])
            self.assertEqual(sg.time.sleep.call_count, 2)
            status = 504
            with self.assertRaisesRegex(sg.ManifestError, "504"):
                sg.resolve(fixture())
            status = 200
            payload["commit"]["id"] = sha[:-1] + "b"
            with self.assertRaisesRegex(sg.ManifestError, "no verified mirror"):
                sg.resolve(fixture())
            payload["name"] = "unrelated"
            with self.assertRaisesRegex(sg.ManifestError, "different"):
                sg.resolve(fixture())

    def test_ref_resolution_and_rejections(self):
        sha, tag = "d" * 64, "f" * 64
        text = f"{tag} refs/tags/ref\n{sha} refs/tags/ref^{{}}\n{tag} refs/heads/ref"
        self.assertEqual(sg.parse_refs(text, "ref", "tag"), ("tag", sha))
        self.assertEqual(sg.parse_refs(text, "ref", "branch"), ("branch", tag))
        with self.assertRaises(sg.ManifestError):
            sg.parse_refs(text, "ref")
        with mock.patch.object(sg, "lookup", side_effect=[("branch", sha), ("branch", sha[:-1]+"e")]):
            self.assertEqual(sg.routes(dict(fixture(), **sg.resolve(fixture()))), [ORIGIN])
        with mock.patch.object(sg, "git", return_value=sha) as git:
            fixed = dict(fixture(), ref=sha)
            self.assertEqual(sg.resolve(fixed)["transport"]["verified"], {MIRROR: sha})
            self.assertIn(["init", "--object-format=sha256"], [c.args[0] for c in git.call_args_list])
        for url in ("http://example.org/a", "https://a:b@example.org/x", "https://example.org/a?token=x", ORIGIN):
            with self.assertRaises(sg.ManifestError):
                sg.policy(dict(fixture(), git_mirrors=[url]))
        with self.assertRaisesRegex(sg.ManifestError, "x264"):
            sg.policy(dict(fixture(), name="x264"))
        for err in ("HTTP 403", "SSL certificate failure", "access denied", "unclassified"):
            result = subprocess.CompletedProcess([], 128, "", f"{err} https://user:secret@host?t=token")
            with mock.patch.object(sg.subprocess, "run", return_value=result) as process, \
                    self.assertRaises(sg.GitError) as error:
                sg.resolve(fixture())
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(error.exception.code, 128)
            process.assert_called_once()
        for code in ("HTTP 408", "HTTP 429", "HTTP 504", "curl 18", "Connection reset", "timed out"):
            self.assertEqual(sg.classify(code), "transient")
        for url, payload in (
            ("https://code.videolan.org/videolan/dav1d.git", dict(name="ref", commit=dict(id=sha))),
            ("https://chromium.googlesource.com/webm/libvpx", {"refs/tags/ref": dict(value=tag, peeled=sha)}),
        ):
            with mock.patch.object(sg, "read_api", return_value=payload):
                self.assertEqual(sg.api_lookup(url, "ref", "tag"), sha)

    def test_retry_checkout_and_ref_movement(self):
        sha = "a" * 40
        entry = dict(fixture(), commit=sha, transport=dict(
            preferred=MIRROR, kind="branch", authority="api", verified={MIRROR: sha}))
        folders = []

        def timeout(args, *, cwd, timeout=0):
            if args[0] == "checkout":
                folders.append(cwd)
                if len(folders) == 1:
                    raise sg.GitError("checkout", 124, "transient")
            return sha

        with tempfile.TemporaryDirectory() as td, mock.patch.object(sg.time, "sleep"):
            dest = Path(td) / "tree"
            with mock.patch.object(sg, "git", side_effect=timeout):
                row = sg.fetch(entry, dest, time.monotonic() + 60)
                self.assertEqual((row["source"], row["attempts"]), (ORIGIN, 2))
                self.assertNotEqual(*folders)
            with mock.patch.object(sg, "git", side_effect=[
                    "", "", sg.GitError("fetch", 128, "missing-object"), "", "", sha[:-1]+"b"]) as git, \
                    self.assertRaisesRegex(sg.ManifestError, "Fetched commit mismatch"):
                sg.fetch(entry, Path(td) / "other", time.monotonic() + 60)
            self.assertEqual(git.call_args_list[3].args[0][-1], "refs/heads/master")
            self.assertFalse((Path(td) / "other").exists())
            with mock.patch.object(sg, "git") as git, self.assertRaisesRegex(sg.GitError, "deadline"):
                sg.fetch(entry, dest, 0)
            self.assertFalse(any(c.args[0][0] == "fetch" for c in git.call_args_list))

    def test_submodule_rejects_moved_gitlink(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".gitmodules").touch()
            sha = "a" * 40
            run = mock.Mock(side_effect=["", "submodule.child.path child", "https://example.org/child",
                                         f"160000 commit {sha}\tchild", "b"*40])
            with self.assertRaisesRegex(sg.ManifestError, "Submodule mismatch"):
                sg.submodules(root, run, update=False)

    def test_mujs_checkout_patch_cleanup_and_zip(self):
        # All Git objects are generated here. Neither product depends on this fixture.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "upstream"
            repo.mkdir()
            env = dict(os.environ, GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                       GIT_AUTHOR_EMAIL="test@example.org", GIT_COMMITTER_EMAIL="test@example.org")
            def local(path, *args):
                return subprocess.check_output(["git", *args], cwd=path, stderr=subprocess.PIPE, env=env)

            local(repo, "init", "--object-format=sha1")
            (repo / "src").write_bytes(b"upstream\n")
            local(repo, "add", "src")
            local(repo, "commit", "-m", "fixture")
            sha = local(repo, "rev-parse", "HEAD").decode().strip()
            packages = {}
            for name in ("mujs", "ffmpeg", "mpv"):
                packages[name] = dict(source_type="git", stage="scripts.d/05-zlib.sh", license="MIT",
                                      ref="master", repo=f"https://example.org/{name}")
            packages["mujs"].update(fixture(), source_patch=True)
            packages["mpv"]["extra_repos"] = [dict(name="extra", subdir="extra", license="MIT",
                                                     repo="https://example.org/extra", ref=sha)]
            manifest = root / "manifest.json"
            manifest.write_bytes(json.dumps(dict(schema_version=1, profiles=dict(minimal=list(packages)),
                                                 channels=dict(stable={}), packages=packages)).encode())
            base = ["--manifest", str(manifest), "--repo-root", str(ROOT), "--profile", "minimal",
                    "--channel", "stable", "--license", "gpl"]
            pinfile = root / "pin.json"
            with mock.patch.object(sg, "lookup", return_value=("branch", sha)):
                self.assertEqual(mt.main(["resolve-commits", *base, "--out", str(pinfile)]), 0)
            pin = json.loads(pinfile.read_bytes())
            paths = {}
            opts = dict(pin=pin, stamp="run-1", builder="b"*64, ffmpeg=sha, digest="sha256:"+"d"*64)
            real_git = sg.git
            for arch in ("x86-64-v3", "x86-64"):
                folder = root / arch
                folder.mkdir()
                paths[arch] = folder / "revisions.json"
                common = [*base, "--arch", arch, "--evidence-dir", str(folder), "--stamp", opts["stamp"],
                          "--pinned", str(pinfile)]

                def redirect(args, *, cwd, timeout=120):
                    if args[0] == "fetch":
                        origin = real_git(["remote", "get-url", "origin"], cwd=cwd).strip()
                        if origin == ORIGIN and arch == "x86-64":
                            raise sg.GitError("fetch", 128, sg.classify("HTTP 504"))
                        local(cwd, "fetch", "--depth=1", repo.as_uri(), args[-1])
                        return ""
                    return real_git(args, cwd=cwd, timeout=timeout)

                for name in packages:
                    checkout = tempfile.TemporaryDirectory(dir=folder)
                    self.addCleanup(checkout.cleanup)
                    dest = Path(checkout.name) / name
                    with mock.patch.object(sg, "git", side_effect=redirect), mock.patch.object(sg.time, "sleep"):
                        self.assertEqual(mt.main(["fetch", *common, "--package", name, "--dest", str(dest)]), 0)
                    if name == "mujs":
                        (dest / "src").write_bytes(b"patched\n")
                        if arch == "x86-64":
                            local(dest, "commit", "-am", "local change")
                        with self.assertRaisesRegex(sg.ManifestError, "Missing evidence"):
                            evidence.checkpoint(folder, name, dest, "finish")
                        evidence.checkpoint(folder, name, dest, "patch")
                        (dest / "src").write_bytes(b"tampered\n")
                        with self.assertRaisesRegex(sg.ManifestError, "patch mismatch"):
                            evidence.checkpoint(folder, name, dest, "finish")
                        (dest / "src").write_bytes(b"patched\n")
                        (dest / "generated").write_bytes((dest / "src").read_bytes() + arch.encode())
                    evidence.checkpoint(folder, name, dest, "finish")
                    checkout.cleanup()
                cli = ["write-revisions", *common, "--out", str(paths[arch]), "--clang-version", "23",
                       "--repo-sha", opts["builder"], "--toolchain-digest", opts["digest"]]
                self.assertEqual(mt.main(cli), 0)
                for product in ("ffmpeg", "mpv"):
                    with zipfile.ZipFile(folder / f"{product}-gpl-win64-clang-{arch}-cfg-test.zip", "w") as archive:
                        archive.write(paths[arch], "revisions.json")
                stale = mt.build_parser().parse_args(cli)
                stale.stamp = "previous-attempt"
                with self.assertRaisesRegex(sg.ManifestError, "wrong run"):
                    mt.cmd_write_revisions(stale)
                (folder / "mujs.done").unlink()
                with self.assertRaisesRegex(sg.ManifestError, "Missing evidence"):
                    mt.cmd_write_revisions(mt.build_parser().parse_args(cli))
            result = rr.merge_revisions(paths, **opts)
            rr.check_archives(paths)
            self.assertEqual(result["upstream_commits"]["mujs"], sha)
            self.assertEqual(result["upstream_commits"]["extra"], sha)
            self.assertEqual(result["repo_urls"]["mujs"], ORIGIN)
            self.assertNotEqual(result["patched_heads_by_arch"]["x86-64"]["mujs"], sha)
            self.assertEqual([result["source_receipts_by_arch"][a]["mujs"]["source"] for a in paths],
                             [ORIGIN, MIRROR])
            rev = json.loads(paths[arch].read_bytes())
            rev["committed_patch_sha256"]["mujs"] = "0"*64
            paths[arch].write_bytes(json.dumps(rev).encode())
            with self.assertRaisesRegex(ValueError, "mujs"):
                rr.merge_revisions(paths, **opts)
            with self.assertRaisesRegex(ValueError, "Bundled"):
                rr.check_archives(paths)
            for path in paths.values():
                rev = json.loads(path.read_bytes())
                rev["source_receipts"]["mujs"]["head"] = "e"*40
                path.write_bytes(json.dumps(rev).encode())
            with self.assertRaisesRegex(sg.ManifestError, "base expected"):
                rr.merge_revisions(paths, **opts)
