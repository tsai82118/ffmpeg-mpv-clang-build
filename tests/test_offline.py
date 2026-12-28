#!/usr/bin/env python3
"""Clean-room M0 offline verification and unit test suite."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def make_minimal_pe64(path: Path, guard_cf: bool = True, valid_cfg_table: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    e_lfanew = 0x80
    buf = bytearray(0x400)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, e_lfanew)
    buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
    coff_off = e_lfanew + 4
    struct.pack_into("<HHIIIHH", buf, coff_off, 0x8664, 1, 0, 0, 0, 0xF0, 0x0022)
    opt_off = coff_off + 20
    struct.pack_into("<H", buf, opt_off, 0x020B)
    dll_chars = 0x0020 | 0x0040 | 0x0100 | (0x4000 if guard_cf else 0)
    struct.pack_into("<H", buf, opt_off + 70, dll_chars)
    struct.pack_into("<I", buf, opt_off + 108, 16)
    if guard_cf:
        struct.pack_into("<II", buf, opt_off + 112 + 10 * 8, 0x2000, 0x100)
    sec_off = opt_off + 0xF0
    struct.pack_into("<8sIIII", buf, sec_off, b".rdata\x00\x00", 0x200, 0x2000, 0x200, 0x200)
    if guard_cf:
        struct.pack_into("<I", buf, 0x200, 0x100)
        if valid_cfg_table:
            struct.pack_into("<QQQQI", buf, 0x200 + 0x70, 0x140002100, 0, 0x140002120, 1, 0x00000500)
    path.write_bytes(bytes(buf))


def add_pe_import(path: Path, dll_name: str) -> None:
    buf = bytearray(path.read_bytes())
    pe_offset = struct.unpack_from("<I", buf, 0x3C)[0]
    opt_off = pe_offset + 24
    struct.pack_into("<I", buf, opt_off + 108, 16)
    struct.pack_into("<II", buf, opt_off + 112 + 8, 0x2100, 40)
    struct.pack_into("<IIIII", buf, 0x300, 0, 0, 0, 0x2130, 0)
    raw = dll_name.encode("ascii") + b"\x00"
    buf[0x330 : 0x330 + len(raw)] = raw
    path.write_bytes(bytes(buf))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RepoPolicyTests(unittest.TestCase):
    def _iter_repo_files(self) -> list[Path]:
        files: list[Path] = []
        for p in sorted(REPO_ROOT.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(REPO_ROOT).parts
            if ".git" in rel_parts or "__pycache__" in rel_parts:
                continue
            files.append(p)
        return files

    def test_encoding_and_line_endings(self) -> None:
        text_suffixes = {".py", ".sh", ".yml", ".yaml", ".md", ".json", ".txt"}
        text_names = {"LICENSE", ".gitattributes", ".gitignore"}
        ps1_count = 0
        lf_count = 0
        for p in self._iter_repo_files():
            data = p.read_bytes()
            rel = p.relative_to(REPO_ROOT)
            if p.suffix.lower() == ".ps1":
                ps1_count += 1
                self.assertTrue(data.startswith(b"\xef\xbb\xbf"), f"{rel} must start with UTF-8 BOM")
                text = data[3:].decode("utf-8")
                self.assertIn("\r\n", text, f"{rel} must use CRLF")
                self.assertNotIn("\n", text.replace("\r\n", ""), f"{rel} contains bare LF")
            elif p.suffix.lower() in text_suffixes or p.name in text_names or p.name.startswith("Dockerfile"):
                lf_count += 1
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), f"{rel} must NOT have a UTF-8 BOM")
                data.decode("utf-8")
                self.assertNotIn(b"\r", data, f"{rel} must use LF line endings only")
        self.assertGreaterEqual(ps1_count, 2)
        self.assertGreater(lf_count, 15)

    def test_strict_clean_room_zero_legacy_references(self) -> None:
        forbidden = re.compile(r"shinchiro|mpv-winbuild-cmake|ffmpeg-mpv-clang23-build", re.IGNORECASE)
        checked = 0
        for p in self._iter_repo_files():
            if p.name == "test_offline.py":
                continue
            rel = p.relative_to(REPO_ROOT)
            if p.suffix.lower() in {".py", ".sh", ".ps1", ".yml", ".yaml", ".json", ".txt"} or p.name.startswith(("Dockerfile", "LICENSE")) or rel.parts[0] == ".github":
                checked += 1
                text = p.read_text(encoding="utf-8", errors="replace")
                match = forbidden.search(text)
                self.assertIsNone(match, f"Forbidden legacy reference {match.group(0)!r} found in {rel}" if match else "")
        self.assertGreater(checked, 15)

    def test_python_and_shell_syntax(self) -> None:
        py_files = list((REPO_ROOT / "scripts").glob("*.py")) + list((REPO_ROOT / "tests").glob("*.py"))
        self.assertGreater(len(py_files), 10)
        for p in py_files:
            py_compile.compile(str(p), doraise=True)

        bash_bin = shutil.which("bash")
        git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if os.name == "nt" and git_bash.is_file():
            bash_bin = str(git_bash)
        elif os.name == "nt" and bash_bin and bash_bin.lower().endswith(r"\windows\system32\bash.exe"):
            bash_bin = None
        if bash_bin:
            for sh_name in ("build-toolchain.sh", "fetch-toolchain.sh", "ci_heartbeat.sh"):
                sh_path = REPO_ROOT / "scripts" / sh_name
                res = subprocess.run([bash_bin, "-n", str(sh_path)], capture_output=True, text=True, errors="replace")
                if os.name == "nt" and res.returncode != 0 and "NtCreateDirectoryObject" in (res.stderr + res.stdout):
                    continue
                self.assertEqual(res.returncode, 0, f"bash -n failed for {sh_name}: {res.stderr or res.stdout}")

    def test_workflows_yaml_and_structure(self) -> None:
        wf_files = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
        tmpl_files = sorted((REPO_ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml"))
        self.assertEqual({p.name for p in wf_files}, {"toolchain.yml", "toolchain-watch.yml"})

        try:
            import yaml  # type: ignore
        except ImportError:
            yaml = None
        if yaml is not None:
            for yf in wf_files + tmpl_files:
                parsed = yaml.safe_load(yf.read_text(encoding="utf-8"))
                self.assertIsInstance(parsed, dict, f"Invalid YAML object in {yf}")

        tc_text = (REPO_ROOT / ".github" / "workflows" / "toolchain.yml").read_text(encoding="utf-8")
        self.assertIn("resolve-inputs:", tc_text)
        self.assertIn("train-host-clang-pgo:", tc_text)
        self.assertIn("build-toolchain:", tc_text)
        self.assertIn("needs.train-host-clang-pgo.result == 'skipped'", tc_text)
        self.assertIn("toolchain-host.tar.zst", tc_text)
        self.assertIn("toolchain-host-pgo.tar.zst", tc_text)
        self.assertIn("${{ steps.meta.outputs.image_name }}:${{ steps.meta.outputs.date_tag }}", tc_text)
        self.assertNotIn(":llvm", tc_text)
        self.assertIsNone(re.search(r"clang_root_(?:\$|\d)", tc_text))
        self.assertIn("build_diagnostics.py run stage1-host-pgo", tc_text)
        self.assertIn("build_diagnostics.py run stage2-toolchain", tc_text)
        tw_text = (REPO_ROOT / ".github" / "workflows" / "toolchain-watch.yml").read_text(encoding="utf-8")
        self.assertIn("build_diagnostics.py run toolchain-watch", tw_text)
        add_idx = tc_text.index("git add -- toolchain.lock.json")
        diff_idx = tc_text.index("git diff --cached --quiet -- toolchain.lock.json")
        self.assertLess(add_idx, diff_idx, "git add must run before git diff --cached for lockfile bootstrap")
        if yaml is not None:
            tc_doc = yaml.safe_load(tc_text)
            jobs = tc_doc["jobs"]
            self.assertEqual(set(jobs.keys()), {"resolve-inputs", "train-host-clang-pgo", "build-toolchain"})
            self.assertEqual(jobs["build-toolchain"]["needs"], ["resolve-inputs", "train-host-clang-pgo"])

    def test_no_hardcoded_toolchain_versions_and_sha256_repo(self) -> None:
        forbidden_ver = re.compile(
            r':-23\b|or "23"|release/23\.x|llvm23|clang23|pgo-clang23|'
            r'SCCACHE_VERSION="v|SCCACHE_SHA256="|clang_root_\$\{CLANG_VER\}|toolchain-llvm\$\{CLANG_VER\}'
        )
        scan_roots = [
            REPO_ROOT / "scripts",
            REPO_ROOT / "docker",
            REPO_ROOT / ".github" / "workflows",
            REPO_ROOT / ".github" / "ISSUE_TEMPLATE",
        ]
        for root in scan_roots:
            for p in sorted(root.rglob("*")):
                if not p.is_file() or "__pycache__" in p.parts:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
                match = forbidden_ver.search(text)
                self.assertIsNone(
                    match,
                    f"Hardcoded version pattern {match.group(0)!r} found in {p.relative_to(REPO_ROOT)}" if match else "",
                )

        obj_fmt = subprocess.run(
            ["git", "rev-parse", "--show-object-format"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(obj_fmt, "sha256")

    def test_toolchain_builder_and_dockerfile_invariants(self) -> None:
        bt = (REPO_ROOT / "scripts" / "build-toolchain.sh").read_text(encoding="utf-8")
        df = (REPO_ROOT / "docker" / "Dockerfile.toolchain").read_text(encoding="utf-8")

        self.assertIn('SYSROOT_ARCH_LIST=(x86-64-v3 x86-64)', bt)
        self.assertIn('cmake llvm clang lld libc compiler-rt', bt)
        self.assertIn('CLANG_ROOT="$OUT_DIR/clang_root"', bt)
        self.assertIn('SCCACHE_REPO_URL="https://github.com/mozilla/sccache.git"', bt)
        self.assertIn('resolve_latest_v_tag "$MINGW_REPO_URL"', bt)
        self.assertIn('resolve_latest_v_tag "$SCCACHE_REPO_URL"', bt)
        self.assertIn('REQUESTED_RUST_TOOLCHAIN:-stable', bt)
        self.assertIn('SCCACHE_SHA_FILE="$WORK_DIR/sccache.tar.gz.sha256"', bt)
        self.assertIn("-mguard=cf", bt)
        self.assertIn("--enable-cfguard", bt)
        self.assertIn("-DCOMPILER_RT_BUILD_PROFILE=ON", bt)
        self.assertIn("lib/windows/libclang_rt.profile-x86_64.a", bt)
        self.assertIn("libclang_rt.profile.a", bt)
        self.assertIn("-DLLVM_BUILD_INSTRUMENTED=IR", bt)
        self.assertIn("-DLLVM_VP_COUNTERS_PER_SITE=8", bt)
        self.assertIn('-DLLVM_PROFDATA_FILE="$HOST_PGO_PROFDATA_ABS"', bt)
        self.assertIn("smoke-c.exe", bt)
        self.assertIn("smoke-cpp.exe", bt)
        self.assertIn("smoke-pgo.exe", bt)
        host_cc_pos = bt.index('HOST_CC="$(command -v clang || true)"')
        path_prepend_pos = bt.index('export PATH="$CLANG_ROOT/bin:$PATH"')
        self.assertLess(host_cc_pos, path_prepend_pos, "HOST_CC must be captured before prepending $CLANG_ROOT/bin")

        self.assertIn('org.opencontainers.image.source="https://github.com/tsai82118/ffmpeg-mpv-clang-build"', df)
        self.assertIn("install -m 0755 /opt/toolchain/rustup/.cargo/bin/sccache /usr/local/bin/sccache", df)
        self.assertIn("sccache --version", df)

        sync_issue = load_module(SCRIPTS_DIR / "sync_toolchain_watch_issue.py", "sync_toolchain_watch_issue")
        self.assertEqual(sync_issue.detect_pending_phase2_enhancements(REPO_ROOT), [])


class ToolchainScriptsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = load_module(SCRIPTS_DIR / "resolve_toolchain_inputs.py", "resolve_toolchain_inputs")
        self.checker = load_module(SCRIPTS_DIR / "check_toolchain_updates.py", "check_toolchain_updates")
        self.updater = load_module(SCRIPTS_DIR / "update_toolchain_lock.py", "update_toolchain_lock")
        self.changelog = load_module(SCRIPTS_DIR / "toolchain_changelog.py", "toolchain_changelog")
        self.issue_sync = load_module(SCRIPTS_DIR / "sync_toolchain_watch_issue.py", "sync_toolchain_watch_issue")
        self.verifier = load_module(SCRIPTS_DIR / "verify_toolchain_release.py", "verify_toolchain_release")
        self.tc_lic = load_module(SCRIPTS_DIR / "bundle_toolchain_licenses.py", "bundle_toolchain_licenses")

    def test_resolve_inputs_modes_and_annotated_tag_peeling(self) -> None:
        rep = self.resolver.resolve_inputs(track_upstream=True, repackage_only=True, host_pgo=True)
        self.assertEqual(rep["repackage_only"], "true")
        self.assertEqual(rep["enable_host_pgo"], "false")

        with self.assertRaises(self.resolver.ResolveError):
            self.resolver.resolve_inputs(track_upstream=True, repackage_only=False, host_pgo=True, llvm_ref="../bad")

        sha_obj = "1" * 64
        sha_peeled = "2" * 64
        ls_out = f"{sha_obj}\trefs/tags/llvmorg-25.0.0\n{sha_peeled}\trefs/tags/llvmorg-25.0.0^{{}}\n"
        self.assertEqual(self.resolver.parse_ls_remote_sha(ls_out, "llvmorg-25.0.0"), sha_peeled)

        tags_out = (
            "a" * 40 + "\trefs/tags/llvmorg-23.1.8\n"
            + "b" * 40 + "\trefs/tags/llvmorg-24.1.0\n"
            + "c" * 40 + "\trefs/tags/llvmorg-24.1.0-rc1\n"
        )
        self.assertEqual(self.resolver.parse_latest_stable_llvm_tag(tags_out), ("24", "llvmorg-24.1.0"))
        self.assertEqual(
            self.resolver.parse_latest_v_tag("a" * 40 + "\trefs/tags/v0.22.0\n" + "b" * 64 + "\trefs/tags/v0.23.0\n"),
            "v0.23.0",
        )

        with tempfile.TemporaryDirectory() as tmp:
            missing_lock = Path(tmp) / "toolchain.lock.json"
            with self.assertRaises(self.resolver.ResolveError):
                self.resolver.resolve_inputs(track_upstream=False, repackage_only=False, host_pgo=True, lock_path=missing_lock)

            def fake_git(args: list[str], **_kw):
                url = args[-1]
                if "llvm-project" in url:
                    return "a" * 64 + "\trefs/tags/llvmorg-24.1.2\n"
                if "mingw-w64" in url:
                    return "b" * 40 + "\trefs/tags/v14.0.0\n"
                if "sccache" in url:
                    return "c" * 40 + "\trefs/tags/v0.23.0\n"
                raise AssertionError(url)

            fake_commit = lambda url, ref, timeout=90: ("a" * 64 if "llvm" in url else "b" * 40)
            with mock.patch.object(self.resolver, "_run_git", side_effect=fake_git), \
                 mock.patch.object(self.resolver, "resolve_remote_commit", side_effect=fake_commit):
                res = self.resolver.resolve_inputs(
                    track_upstream=True,
                    repackage_only=False,
                    host_pgo=True,
                    lock_path=missing_lock,
                )
            self.assertEqual(res["clang_ver"], "24")
            self.assertEqual(res["llvm_ref"], "llvmorg-24.1.2")
            self.assertEqual(res["llvm_commit"], "a" * 64)
            self.assertEqual(res["mingw_ref"], "v14.0.0")
            self.assertEqual(res["mingw_commit"], "b" * 40)
            self.assertEqual(res["rust_toolchain"], "stable")
            self.assertEqual(res["sccache_version"], "v0.23.0")
            self.assertEqual(res["enable_host_pgo"], "true")

    def test_update_toolchain_lock_bootstrap_without_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_lock = Path(tmp) / "toolchain.lock.json"
            out_lock = Path(tmp) / "out.json"
            fake_tracking = {
                "rust_release_version": "1.100.1",
                "mingw_version": "v14.0.0",
                "cargo_c_version": "v0.10.28",
                "sccache_version": "v0.23.0",
            }
            with mock.patch.object(self.checker, "latest_tracking_versions", return_value=fake_tracking):
                rc = self.updater.main([
                    "--lock", str(missing_lock),
                    "--out", str(out_lock),
                    "--repo-root", str(REPO_ROOT),
                    "--image-repo", "ghcr.io/tsai82118/ffmpeg-mpv-clang-build/toolchain",
                    "--image-digest", "sha256:" + "a" * 64,
                    "--clang-version", "24",
                    "--clang-full-version", "24.1.0",
                    "--llvm-commit", "b" * 64,
                    "--mingw-commit", "c" * 64,
                    "--rust-toolchain", "1.100.1",
                    "--host-pgo", "true",
                    "--sccache-version", "v0.23.0",
                ])
            self.assertEqual(rc, 0)
            data = json.loads(out_lock.read_text(encoding="utf-8"))
            self.assertEqual(data["toolchain_builder"], "standalone-mit")
            self.assertIs(data["host_pgo"], True)
            self.assertEqual(data["llvm_commit"], "b" * 64)
            self.assertEqual(data["mingw_commit"], "c" * 64)
            self.assertEqual(data["rust_toolchain"], "1.100.1")
            self.assertEqual(data["sccache_version"], "v0.23.0")
            self.assertNotIn("recipe_commit", data)
            self.assertEqual(data["definition_sha256"], self.checker.definition_sha256(REPO_ROOT))

    def test_check_toolchain_updates_and_changelog_sccache(self) -> None:
        lock = {
            "toolchain_builder": "standalone-mit",
            "clang_version": "23",
            "clang_full_version": "23.1.8",
            "rust_release_version": "1.100.0",
            "mingw_version": "v14.0.0",
            "cargo_c_version": "v0.10.28",
            "sccache_version": "v0.22.0",
            "definition_sha256": self.checker.definition_sha256(REPO_ROOT),
        }

        def fake_git(args: list[str], **_kw):
            url = args[-1]
            if "llvm-project" in url:
                return "a" * 40 + "\trefs/tags/llvmorg-23.1.9\n" + "b" * 40 + "\trefs/tags/llvmorg-24.1.0\n"
            if "rust-lang/rust" in url:
                return "c" * 40 + "\trefs/tags/1.100.1\n"
            if "mingw-w64" in url:
                return "d" * 40 + "\trefs/tags/v14.0.0\n"
            if "cargo-c" in url:
                return "e" * 40 + "\trefs/tags/v0.10.28\n"
            if "sccache" in url:
                return "f" * 40 + "\trefs/tags/v0.23.0\n"
            raise AssertionError(url)

        with mock.patch.object(self.checker, "git_output", side_effect=fake_git):
            updates, errors = self.checker.check_all(lock, REPO_ROOT)
        self.assertEqual(errors, [])
        comps = {u["component"] for u in updates}
        self.assertEqual(comps, {"LLVM/Clang current major", "LLVM/Clang major", "Rust stable", "sccache"})

        sanitized = self.changelog.sanitize_external_markdown(
            "<!-- secret -->Ping @alice about #123 and https://github.com/org/repo/pull/456"
        )
        self.assertNotIn("secret", sanitized)
        self.assertIn("`@alice`", sanitized)
        self.assertIn("`#123`", sanitized)
        self.assertIn("`#456`", sanitized)

        section = self.changelog.render_changelog_section(
            [{"component": "sccache", "severity": "RELEASE", "current": "v0.22.0", "latest": "v0.23.0"}],
            lock=lock,
            gh_api=lambda ep: {"body": "Security fixes @bot #99"},
        )
        self.assertIn("sccache", section)
        self.assertIn("`@bot`", section)
        self.assertIn("`#99`", section)

        self.assertEqual(self.changelog.sanitize_external_markdown("<script>alert(1)</script >ok"), "ok")
        self.assertEqual(
            self.changelog.sanitize_external_markdown('<SCRIPT type="text/javascript">bad()</script\t\nfoo>ok'),
            "ok",
        )
        self.assertEqual(self.changelog.sanitize_external_markdown("<script>unclosed payload"), "")
        nested = self.changelog.sanitize_external_markdown("<scr<script>ipt>alert(1)</script>ok")
        self.assertNotIn("<script", nested.lower())
        self.assertEqual(self.changelog.sanitize_external_markdown("<!-- hidden -->hi<!-- bang --!>there"), "hithere")
        self.assertEqual(
            self.changelog.sanitize_external_markdown(
                '<details open><summary>Title</summary><a href="https://example.com">link</a></details>'
            ),
            "Titlelink",
        )
        preserved = self.changelog.sanitize_external_markdown(
            "See <https://github.com/org/repo/pull/42> and `Vec<Option<String>>`"
        )
        self.assertIn("`#42`", preserved)
        self.assertIn("`Vec<Option<String>>`", preserved)

    def test_verify_toolchain_release_with_host_pgo_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            archive = tdir / "toolchain-host-pgo.tar.zst"
            payload = b"mock-zstd-payload"
            archive.write_bytes(payload)
            digest = sha256_bytes(payload)
            sums = tdir / "SHA256SUMS-toolchain.txt"
            sums.write_text(f"{digest}  {archive.name}\n", encoding="ascii", newline="\n")
            meta = tdir / "toolchain-metadata.json"
            meta.write_text(
                json.dumps({
                    "repository": "tsai82118/ffmpeg-mpv-clang-build",
                    "clang_version": "24",
                    "mingw_commit": "a" * 64,
                    "sccache_version": "v0.23.0",
                    "host_pgo": True,
                    "archives": {archive.name: {"sha256": digest, "size_bytes": len(payload)}},
                }),
                encoding="utf-8",
                newline="\n",
            )
            rc = self.verifier.main([
                "verify-manifest",
                "--sums-file", str(sums),
                "--metadata-file", str(meta),
                "--repo", "tsai82118/ffmpeg-mpv-clang-build",
                "--expected-clang-ver", "24",
                "--require-archive", archive.name,
            ])
            self.assertEqual(rc, 0)
            with self.assertRaises(ValueError):
                self.verifier.audit_verbose_listing(
                    ["lrwxrwxrwx root/root 0 2026-12-28 00:00 bin/bad -> /etc/passwd"],
                    max_files=100,
                )

    def test_bundle_toolchain_licenses_requires_sccache_license(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tc_dir = Path(tmp) / "tc"
            work_dir = Path(tmp) / "work"
            (tc_dir / "clang_root").mkdir(parents=True)
            work_dir.mkdir(parents=True)
            for fname, required, patterns, _url, _comp, _spdx in self.tc_lic.TOOLCHAIN_LICENSE_SPECS:
                if not required:
                    continue
                target = work_dir / patterns[0].replace("*", "x")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f"License text for {fname}\n", encoding="utf-8", newline="\n")
            rc = self.tc_lic.collect_toolchain_licenses(tc_dir, work_dir, False, True, True)
            self.assertEqual(rc, 0)
            self.assertTrue((tc_dir / "LICENSES" / "sccache-LICENSE.txt").is_file())
            self.assertTrue((tc_dir / "clang_root" / "LICENSES-toolchain" / "sccache-LICENSE.txt").is_file())


class ComplianceAndResourceTests(unittest.TestCase):
    def test_bundle_licenses_rejects_mit_for_gpl(self) -> None:
        bl = REPO_ROOT / "scripts" / "bundle_licenses.py"
        with tempfile.TemporaryDirectory() as tmp:
            out_ok = Path(tmp) / "ok"
            out_bad = Path(tmp) / "bad"
            revs = Path(tmp) / "revisions.json"
            revs.write_text(
                json.dumps({"clang_version": "23", "revisions": {"ffmpeg": "a" * 12}, "repo_urls": {"ffmpeg": "https://git.ffmpeg.org/ffmpeg.git"}}),
                encoding="utf-8",
                newline="\n",
            )
            r_bad = subprocess.run([
                sys.executable, str(bl),
                "--repo-license", str(REPO_ROOT / "LICENSE"),
                "--revisions", str(revs),
                "--out-dir", str(out_bad),
                "--package", "ffmpeg",
                "--license", "gpl",
            ], capture_output=True, text=True)
            self.assertNotEqual(r_bad.returncode, 0)

            r_ok = subprocess.run([
                sys.executable, str(bl),
                "--repo-license", str(REPO_ROOT / "licenses" / "GPL-3.0.txt"),
                "--revisions", str(revs),
                "--out-dir", str(out_ok),
                "--package", "ffmpeg",
                "--license", "gpl",
                "--repo-sha", "b" * 40,
            ], capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            tp = (out_ok / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
            self.assertIn("scripts.d/", tp)
            self.assertIn("Mozilla sccache", tp)

    def test_verify_build_pe_guard_cf_and_stray_dll(self) -> None:
        vb = load_module(SCRIPTS_DIR / "verify_build.py", "verify_build")
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            for exe in ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe"):
                p = stage / exe
                make_minimal_pe64(p, guard_cf=True, valid_cfg_table=True)
                add_pe_import(p, "kernel32.dll")
            (stage / "LICENSE.txt").write_text(
                (REPO_ROOT / "licenses" / "GPL-3.0.txt").read_text(encoding="utf-8"),
                encoding="utf-8",
                newline="\n",
            )
            (stage / "THIRD_PARTY_LICENSES.md").write_text("# Notices\n", encoding="utf-8", newline="\n")
            (stage / "revisions.json").write_text(
                json.dumps({"clang_version": "23", "revisions": {"ffmpeg": "a" * 12}}),
                encoding="utf-8",
                newline="\n",
            )
            res = subprocess.run([
                sys.executable, str(SCRIPTS_DIR / "verify_build.py"),
                "--target", str(stage), "--package", "ffmpeg", "--license", "gpl", "--no-report",
            ], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

            (stage / "evil.dll").write_bytes(b"MZ")
            res_stray = subprocess.run([
                sys.executable, str(SCRIPTS_DIR / "verify_build.py"),
                "--target", str(stage), "--package", "ffmpeg", "--license", "gpl", "--no-report",
            ], capture_output=True, text=True)
            self.assertNotEqual(res_stray.returncode, 0)

            bad_zip = Path(tmp) / "slip.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            with self.assertRaises(ValueError):
                vb.resolve_stage_dir(bad_zip, package="ffmpeg")

    def test_pgo_release_and_release_revisions_clean_room(self) -> None:
        pr = load_module(SCRIPTS_DIR / "pgo_release.py", "pgo_release")
        self.assertNotIn("mpv_winbuild_cmake", pr.REQUIRED_UPSTREAM_KEYS)
        digest = "sha256:" + "1" * 64
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            builder = "2" * 64
            msha = "3" * 64
            upstream = {k: "4" * 64 for k in pr.REQUIRED_UPSTREAM_KEYS}
            revs_common = {
                "verification_complete": True,
                "saved_utc": "2026-12-28T12:00:00Z",
                "repo_sha": builder,
                "ffmpeg_commit": upstream["ffmpeg"],
                "toolchain_digest": digest,
                "manifest_sha256": msha,
                "upstream_commits": upstream,
                "revisions": {k: v[:12] for k, v in upstream.items()},
            }
            for arch in ("x86-64-v3", "x86-64"):
                adir = in_dir / f"pgo-{arch}"
                adir.mkdir(parents=True)
                fname = f"pgo-clang-{arch}.profdata"
                blob = f"profdata-{arch}".encode("ascii")
                (adir / fname).write_bytes(blob)
                (adir / "revisions.json").write_text(json.dumps(revs_common), encoding="utf-8", newline="\n")
                (adir / f"pgo-arch-{arch}.json").write_text(
                    json.dumps({
                        "arch": arch,
                        "filename": fname,
                        "size_bytes": len(blob),
                        "sha256": sha256_bytes(blob),
                        "clang_version": "24",
                        "clang_full_version": "24.1.0",
                        "llvm_commit": "5" * 64,
                        "toolchain_digest": digest,
                        "fp_contract_mode": "on",
                        "cfg_enabled": True,
                        "license": pr.PGO_LICENSE,
                        "hot_targets": list(pr.REQUIRED_HOT_TARGETS),
                        "upstream_commits": upstream,
                    }),
                    encoding="utf-8",
                    newline="\n",
                )
            rc, summary = pr.assemble_pgo_release(
                in_dir=in_dir,
                out_dir=out_dir,
                repository="tsai82118/ffmpeg-mpv-clang-build",
                clang_version="24",
                toolchain_digest=digest,
                builder_commit=builder,
                date_tag="20261228",
                built_utc="2026-12-28T13:00:00Z",
                manifest_sha256=msha,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["count"], 2)
            verified = pr.verify_pgo_manifest(
                stage_dir=out_dir,
                sums_file=out_dir / "SHA256SUMS-pgo.txt",
                metadata_file=out_dir / "pgo-metadata.json",
                repo="tsai82118/ffmpeg-mpv-clang-build",
                expected_clang_ver="24",
                expected_toolchain_digest=digest,
            )
            self.assertEqual(verified["status"], "verified")

    def test_detect_vm_resources_tiers(self) -> None:
        vm = load_module(SCRIPTS_DIR / "detect_vm_resources.py", "detect_vm_resources")
        p_tight = vm.compute_profile(2, 12.0, 10.0, 0.0, 40.0)
        self.assertEqual(p_tight["AUTO_VM_TIER"], "TIGHT_FREE")
        p_ci = vm.compute_profile(4, 15.6, 14.0, 6.0, 60.0)
        self.assertEqual(p_ci["AUTO_VM_TIER"], "CI_STANDARD_16G")
        self.assertEqual(p_ci["AUTO_FULL_LTO_TIER"], "0")
        p_high = vm.compute_profile(8, 64.0, 60.0, 4.0, 120.0)
        self.assertEqual(p_high["AUTO_VM_TIER"], "HIGH_RAM")
        self.assertEqual(p_high["AUTO_FULL_LTO_TIER"], "2")


class BuildDiagnosticsTests(unittest.TestCase):
    def test_multiline_cmake_error_annotation(self) -> None:
        bd = load_module(SCRIPTS_DIR / "build_diagnostics.py", "build_diagnostics")
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"}):
            lines = [
                "-- compiler-rt project is disabled",
                "CMake Error at CMakeLists.txt:740 (message):",
                "  LLVM libc is not found at",
                "  /tmp/toolchain-pgo-work/src/llvm/cmake/Modules/../../libc.",
                "",
                "-- Configuring incomplete, errors occurred!",
            ]
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
                script = Path(fh.name)
                fh.write(
                    "import sys\n"
                    + "".join(f"print({ln!r})\n" for ln in lines)
                    + "sys.exit(1)\n"
                )
            try:
                res = subprocess.run(
                    [sys.executable, str(SCRIPTS_DIR / "build_diagnostics.py"), "run", "stage1-host-pgo", sys.executable, str(script)],
                    capture_output=True,
                    text=True,
                    env={**os.environ, "GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"},
                )
                self.assertEqual(res.returncode, 1)
                self.assertIn("::error title=CI failure (stage1-host-pgo)::", res.stdout)
                self.assertIn("CMake Error at CMakeLists.txt:740 (message): LLVM libc is not found at /tmp/toolchain-pgo-work/src/llvm/cmake/Modules/../../libc.", res.stdout)
                self.assertNotIn("Configuring incomplete", res.stdout.splitlines()[-1])
            finally:
                script.unlink(missing_ok=True)
        ex = bd.Excerpt()
        ex.add(1, "CMake Error at CMakeLists.txt:740 (message):")
        ex.add(2, "  LLVM libc is not found at")
        ex.add(3, "  /tmp/libc.")
        ex.add(4, "-- Configuring incomplete, errors occurred!")
        self.assertEqual(
            bd.annotation_cause(ex),
            "CMake Error at CMakeLists.txt:740 (message): LLVM libc is not found at /tmp/libc.",
        )

    def test_secret_redaction_and_tail_fallback(self) -> None:
        secret_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
        lines = [
            f"token={secret_tok}",
            "Authorization: Bearer super_secret_bearer_token",
            "fetch https://example.com/file?token=supersecret",
            "-----BEGIN RSA PRIVATE KEY-----",
            "MIIBOgIBAAJBALeakedKeyDataHere",
            "-----END RSA PRIVATE KEY-----",
            f"error: failed with {secret_tok} and https://example.com/x?sig=secret",
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
            script = Path(fh.name)
            fh.write(
                "import sys\n"
                + "".join(f"print({ln!r})\n" for ln in lines)
                + "sys.exit(2)\n"
            )
        try:
            res = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "build_diagnostics.py"), "run", "stage2-toolchain", sys.executable, str(script)],
                capture_output=True,
                text=True,
                env={**os.environ, "GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"},
            )
            self.assertEqual(res.returncode, 2)
            for forbidden in (secret_tok, "super_secret_bearer_token", "supersecret", "MIIBOgIBAAJBALeakedKeyDataHere", "sig=secret"):
                self.assertNotIn(forbidden, res.stdout)
            self.assertIn("[redacted private key]", res.stdout)
            self.assertIn("::error title=CI failure (stage2-toolchain)::", res.stdout)
        finally:
            script.unlink(missing_ok=True)

        bd = load_module(SCRIPTS_DIR / "build_diagnostics.py", "build_diagnostics")
        ex_no_err = bd.Excerpt()
        ex_no_err.add(1, "[monitor 12:00:00Z +1m | build] load=1.0")
        ex_no_err.add(2, "step one completed")
        ex_no_err.add(3, "step two finished")
        ex_no_err.add(4, "unexpected silent abort")
        self.assertEqual(
            bd.annotation_cause(ex_no_err),
            "step one completed | step two finished | unexpected silent abort",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
