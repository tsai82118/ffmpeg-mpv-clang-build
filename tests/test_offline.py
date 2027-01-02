#!/usr/bin/env python3
"""Clean-room M0 offline verification and unit test suite."""

from __future__ import annotations

import hashlib
import importlib.util
import io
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
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from source_cases import SourceTests
from nonfree_cases import NonfreeTests
from profile_cases import ProfileTests, sample_proof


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
            sh_paths = [
                REPO_ROOT / "scripts" / sh_name
                for sh_name in ("build-toolchain.sh", "fetch-toolchain.sh", "ci_heartbeat.sh", "build-engine.sh")
            ] + sorted((REPO_ROOT / "scripts.d").glob("*.sh"))
            for sh_path in sh_paths:
                res = subprocess.run([bash_bin, "-n", str(sh_path)], capture_output=True, text=True, errors="replace")
                if os.name == "nt" and res.returncode != 0 and "NtCreateDirectoryObject" in (res.stderr + res.stdout):
                    continue
                self.assertEqual(res.returncode, 0, f"bash -n failed for {sh_path.name}: {res.stderr or res.stdout}")

    def test_offline_benchmark_accepts_current_and_historical_reports(self):
        import bench_codecs as bench

        self.assertEqual(bench.lto_mode({"LtoMode": "thin"}), "thin")
        self.assertEqual(bench.lto_mode({"FullLtoTier": "off"}), "thin")
        self.assertEqual(bench.lto_mode({"FullLtoTier": "2"}), "tier-2")
        self.assertEqual(bench.parse_run("frame=2\nframe=9\nprogress=end\n", "bench: rtime=0.085s", 9), 0.085)
        for out, err in (("frame=8\nprogress=end", "rtime=1s"), ("frame=9", "rtime=1s"),
                         ("frame=9\nprogress=end", "rtime=0s"), ("frame=9\nprogress=end", "")):
            with self.assertRaises(ValueError):
                bench.parse_run(out, err, 9)
        with mock.patch.object(bench, "run", return_value=(2, "")) as run, mock.patch("builtins.print"):
            bench.compare(("ref", "candidate"), None, "test", [], 10, 2)
            self.assertEqual([call.args[0] for call in run.call_args_list], ["ref", "candidate", "candidate", "ref"])
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "full.zip"
            digest = hashlib.sha256(b"exe").hexdigest()
            report = dict(RuntimeVerified=True, Profile="full", Package="ffmpeg", License="gpl",
                          SHA256={"ffmpeg.exe": digest})
            with zipfile.ZipFile(src, "w") as archive:
                archive.writestr("build-report.json", json.dumps(report))
                archive.writestr("revisions.json", "{}")
                for name in ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe", "LICENSE.txt", "LICENSES/package/COPYING"):
                    archive.writestr(name, b"exe")
            self.assertEqual(bench.extract(src, Path(tmp) / "check")[1], report)
            bad = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(bad, "w") as archive:
                archive.writestr("build-report.json", json.dumps(report))
                archive.writestr("revisions.json", "{}")
                archive.writestr("ffmpeg.exe", b"changed")
            with self.assertRaisesRegex(ValueError, "verification report"):
                bench.extract(bad, Path(tmp) / "reject")

    def test_workflows_yaml_and_structure(self) -> None:
        wf_files = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
        tmpl_files = sorted((REPO_ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml"))
        self.assertEqual({p.name for p in wf_files}, {"build.yml", "check-updates.yml",
                                                      "m1-build.yml", "toolchain.yml", "toolchain-watch.yml",
                                                      "measure-pgo.yml", "m3-channel.yml"})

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
        self.assertIn("bash scripts/ci-host-bolt.sh", tc_text)
        self.assertNotIn("--clobber", tc_text)
        order = ["Smoke test pinned image", "publish_toolchain.py stage", "Promote verified GHCR",
                 "publish_toolchain.py promote", "Generate complete updated", "git add -- toolchain.lock.json",
                 "git push origin", "publish_toolchain.py retire"]
        self.assertEqual(sorted(order, key=tc_text.index), order)
        self.assertIn("${{ steps.meta.outputs.image_name }}:${{ steps.meta.outputs.date_tag }}", tc_text)
        self.assertNotIn(":llvm", tc_text)
        self.assertIsNone(re.search(r"clang_root_(?:\$|\d)", tc_text))
        self.assertIn("build_diagnostics.py run stage1-host-pgo", tc_text)
        self.assertIn("build_diagnostics.py run stage2-toolchain", tc_text)
        self.assertEqual(tc_text.count("- name: Identify build runner"), 2)
        self.assertEqual(tc_text.count("[cleanup] workers=2"), 2)
        self.assertEqual(tc_text.count("uses: actions/upload-artifact@v7"), 2)
        self.assertIn("/usr/local/.ghcup", tc_text)
        tw_text = (REPO_ROOT / ".github" / "workflows" / "toolchain-watch.yml").read_text(encoding="utf-8")
        self.assertIn("build_diagnostics.py run toolchain-watch", tw_text)
        if yaml is not None:
            tw_doc = yaml.safe_load(tw_text)
            tw_on = tw_doc.get("on") or tw_doc.get(True)
            self.assertEqual(tw_on["push"]["branches"], ["main"])
            for p in (
                "docker/Dockerfile.toolchain",
                "scripts/build-toolchain.sh",
                "toolchain.lock.json",
            ):
                self.assertIn(p, tw_on["push"]["paths"])
            self.assertIn("schedule", tw_on)
            self.assertIn("workflow_dispatch", tw_on)
        add_idx = tc_text.index("git add -- toolchain.lock.json")
        diff_idx = tc_text.index("git diff --cached --quiet -- toolchain.lock.json")
        self.assertLess(add_idx, diff_idx, "git add must run before git diff --cached for lockfile bootstrap")
        if yaml is not None:
            tc_doc = yaml.safe_load(tc_text)
            jobs = tc_doc["jobs"]
            self.assertEqual(set(jobs.keys()), {"resolve-inputs", "train-host-clang-pgo", "build-toolchain"})
            self.assertEqual(jobs["build-toolchain"]["needs"], ["resolve-inputs", "train-host-clang-pgo"])
            pub_step = next(
                s for s in jobs["build-toolchain"]["steps"]
                if s.get("name") == "Publish prebuilt toolchain release (toolchain-latest)"
            )
            pub_env = pub_step["env"]
            self.assertIn("CLANG_FULL_VERSION", pub_env)
            self.assertIn("RUST_TOOLCHAIN", pub_env)
            self.assertIn("LLVM_COMMIT", pub_env)
        m1_text = (REPO_ROOT / ".github" / "workflows" / "m1-build.yml").read_text(encoding="utf-8")
        for token in (
            "toolchain.lock.json",
            "build_metrics.py runner",
            "[cleanup] workers=2",
            "build-engine.sh",
            "--require-smoke",
            "release_revisions.py",
            "actions/cache/restore@v6",
        ):
            self.assertIn(token, m1_text)
        if yaml is not None:
            m1_doc = yaml.safe_load(m1_text)
            m1_jobs = m1_doc["jobs"]
            self.assertEqual(set(m1_jobs.keys()), {"resolve", "build", "verify-cross-arch"})
            self.assertEqual(m1_jobs["verify-cross-arch"]["needs"], ["resolve", "build"])
            for yf in wf_files:
                wf_doc = yaml.safe_load(yf.read_text(encoding="utf-8"))
                for job_name, job_obj in (wf_doc.get("jobs") or {}).items():
                    for step in (job_obj.get("steps") or []):
                        uses = str(step.get("uses") or "")
                        if uses.startswith("actions/upload-artifact"):
                            ret = (step.get("with") or {}).get("retention-days")
                            self.assertIsNotNone(ret, f"Missing retention-days on {yf.name}:{job_name}:{step.get('name')}")
                            self.assertLessEqual(
                                int(ret),
                                1,
                                f"retention-days={ret} exceeds 1 on {yf.name}:{job_name}:{step.get('name')}",
                            )
        self.assertIn("DOCKER_BUILD_NO_SUMMARY", tc_text)
        self.assertIn("actions/artifacts/", tc_text)
        self.assertIn("actions/artifacts/", m1_text)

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
        for token in ("-DLLVM_ENABLE_LTO=Thin", "--emit-relocs", "-lmimalloc",
                      "-DLLVM_PARALLEL_LINK_JOBS=1", "--thinlto-jobs=2", "3lld4coff",
                      'host_bolt.py" instrument', 'host_bolt.py" optimize'):
            self.assertIn(token, bt)
        self.assertEqual(bt.count("-DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF"), 3)
        self.assertIn('mapfile -d \'\' -t link < "$capture"', bt)
        self.assertIn('env -u LLD_IN_TEST LLVM_PROFILE_FILE="$raw" "${link[@]}"', bt)
        self.assertIn('env LLD_IN_TEST=1 LLVM_PROFILE_FILE="$raw" "${link[@]}"', bt)
        self.assertIn('check_link_coverage merged "$HOST_PGO_OUT"', bt)
        self.assertNotIn("export LLD_IN_TEST", bt)
        self.assertIn("run_host_clang_pgo_training_suite bolt-sample", bt)
        self.assertNotIn("LLD_IN_TEST", df)
        self.assertIn('OPT_FLAGS="\\$OPT_FLAGS -fno-lto"', bt)
        ff = (REPO_ROOT / "scripts.d" / "80-ffmpeg.sh").read_text(encoding="utf-8")
        for token in ("--enable-w32threads", "--disable-pthreads", "HAVE_W32THREADS 1", "HAVE_PTHREADS 0"):
            self.assertIn(token, ff)
        video = (REPO_ROOT / "scripts.d" / "55-video.sh").read_text(encoding="utf-8")
        for token in ("HAVE_WIN32THREAD 1", "CONFIG_MULTITHREAD", "set(HAVE_PTHREAD_H 0)",
                      'check_win32_threads "$BUILD_DIR/config/aom_config.h"',
                      'check_win32_threads "$BUILD_DIR/vpx_config.h"'):
            self.assertIn(token, video)
        self.assertNotIn("--disable-multithread", video)
        self.assertIn("-Wl,-Xlink=-opt:lldltopartitions=1", bt)
        self.assertNotIn(" -Xlink=-opt:", bt)
        self.assertIn("CMAKE_C_LINKER_LAUNCHER", bt)
        self.assertIn("CMAKE_CXX_LINKER_LAUNCHER", bt)
        self.assertIn("toolchain_phase_begin", bt)
        self.assertIn("toolchain_phase_end", bt)
        self.assertIn("on_toolchain_exit", bt)
        self.assertIn("CI_LINK_TRACE", bt)
        self.assertIn("smoke-c.exe", bt)
        self.assertIn("smoke-cpp.exe", bt)
        self.assertIn("smoke-pgo.exe", bt)
        host_cc_pos = bt.index('HOST_CC="$(command -v clang || true)"')
        path_prepend_pos = bt.index('export PATH="$CLANG_ROOT/bin:$PATH"')
        self.assertLess(host_cc_pos, path_prepend_pos, "HOST_CC must be captured before prepending $CLANG_ROOT/bin")

        hb = (REPO_ROOT / "scripts" / "ci_heartbeat.sh").read_text(encoding="utf-8")
        for token in ("_hb_cgroup_dir", "_hb_cgroup_peak_ram", "_hb_max_rss_summary", "peak_ram=", "max_rss="):
            self.assertIn(token, hb)

        self.assertIn('org.opencontainers.image.source="https://github.com/tsai82118/ffmpeg-mpv-clang-build"', df)
        self.assertIn("install -m 0755 /opt/toolchain/rustup/.cargo/bin/sccache /usr/local/bin/sccache", df)
        self.assertIn("sccache --version", df)

        sync_issue = load_module(SCRIPTS_DIR / "sync_toolchain_watch_issue.py", "sync_toolchain_watch_issue")
        self.assertEqual(
            [item["id"] for item in sync_issue.detect_pending_phase2_enhancements(REPO_ROOT)],
            ["relocatable-cross-wrappers"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "scripts").mkdir()
            (fake_root / "docker").mkdir()
            (fake_root / "scripts" / "build-toolchain.sh").write_text(
                '-DCOMPILER_RT_BUILD_PROFILE=ON\nPROG="$SCRIPT_DIR/clang"\n',
                encoding="utf-8",
                newline="\n",
            )
            (fake_root / "docker" / "Dockerfile.toolchain").write_text(
                "RUN install -m 0755 /tmp/sccache /usr/local/bin/sccache\n",
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(sync_issue.detect_pending_phase2_enhancements(fake_root), [])
        rendered_issue = sync_issue.render_issue_body(
            {"markdown_body": "body", "updates": []},
            repo_root=REPO_ROOT,
        )
        self.assertIn(sync_issue.PHASE2_START, rendered_issue)
        self.assertIn("install_cross_wrappers", rendered_issue)

        engine_text = (SCRIPTS_DIR / "build-engine.sh").read_text(encoding="utf-8")
        self.assertNotIn('"llvm-rc:${TARGET_ARCH}-windres"', engine_text)
        self.assertIn("${TARGET_ARCH}-rc-cpp", engine_text)
        self.assertIn('--preprocessor="${BIN_DIR}/${TARGET_ARCH}-rc-cpp"', engine_text)
        self.assertIn('exec -a "${BIN_DIR}/${TARGET_ARCH}-windres" "${CLANG_ROOT}/bin/llvm-rc"', engine_text)
        self.assertIn('ln -sfn "${TARGET_ARCH}-clang" "$BIN_DIR/${TARGET_ARCH}-cc"', engine_text)
        self.assertIn("pkg-config = '${BIN_DIR}/${TARGET_ARCH}-pkg-config'", engine_text)
        self.assertNotIn("pkgconfig = ", engine_text)
        self.assertIn("sanitize_and_verify_pkgconfig", engine_text)

        vk_sh = (REPO_ROOT / "scripts.d" / "25-vulkan-shim-loader.sh").read_text(encoding="utf-8")
        self.assertIn('cmake -S "$SRC_DIR/Vulkan-Headers"', vk_sh)
        self.assertIn('"$PREFIX/include/vulkan/vulkan.h"', vk_sh)
        self.assertIn('"$PREFIX/include/vk_video/vulkan_video_codec_h264std.h"', vk_sh)

        shaderc_sh = (REPO_ROOT / "scripts.d" / "30-shaderc.sh").read_text(encoding="utf-8")
        self.assertIn("SPIRV-Tools-shared.pc", shaderc_sh)

        sdl2_sh = (REPO_ROOT / "scripts.d" / "42-sdl2.sh").read_text(encoding="utf-8")
        self.assertIn("Libs: -L${libdir} -lSDL2 ", sdl2_sh)

        m1_wf = (REPO_ROOT / ".github" / "workflows" / "m1-build.yml").read_text(encoding="utf-8")
        self.assertIn("!cancelled() && steps.build.outcome != 'skipped'", m1_wf)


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

    def test_toolchain_candidate_requires_exact_asset_hashes_and_identity(self) -> None:
        pub = load_module(SCRIPTS_DIR / "publish_toolchain.py", "publish_toolchain_test")
        with tempfile.TemporaryDirectory() as tmp:
            pub.DIST = Path(tmp)
            assets = []
            for name in sorted(pub.ASSETS):
                path = pub.DIST / name
                path.write_bytes(name.encode())
                assets.append(dict(state="uploaded", size=path.stat().st_size, name=name, digest=pub.sha(path)))
            draft = dict(id=45, tag_name="toolchain-build-test", draft=True, prerelease=False, assets=assets)
            pub.verify(draft, draft["tag_name"], 45, public=False)
            for change in (dict(id=10), dict(draft=False), dict(assets=assets[:-1]),
                           dict(assets=assets + [assets[0]]), dict(tag_name="stable")):
                with self.assertRaises(RuntimeError):
                    pub.verify({**draft, **change}, draft["tag_name"], 45, public=False)
            (pub.DIST / assets[0]["name"]).write_bytes(b"X" * assets[0]["size"])
            with self.assertRaises(RuntimeError):
                pub.verify(draft, draft["tag_name"], 45, public=False)

    def test_rolling_promotion_resumes_after_interruption(self) -> None:
        pub = load_module(SCRIPTS_DIR / "publish_toolchain.py", "pub_resume")
        previous, head = "b" * 40, "a" * 64
        tag, backup = "toolchain-build-200-1", "toolchain-build-100-1"
        state = dict(tag=tag, previous=previous, old=1, id=2)
        refs = {tag: head, pub.CHANNEL: previous, backup: previous}
        releases = {1: pub.CHANNEL, 2: tag}
        changes = []

        def fake_api(path, method="GET", **data):
            if method == "PATCH":
                self.assertEqual(set(data), {"tag_name", "make_latest"})
                self.assertIn(data["tag_name"], refs)
                self.assertEqual(data["make_latest"], "false")
                if path == 2 and changes == [1]:
                    changes.append("interrupted")
                    raise RuntimeError("interrupted")
                releases[path] = data["tag_name"]
                changes.append(path)
            else:
                self.assertEqual(method, "GET")
            rid = path if isinstance(path, int) else next(i for i, t in releases.items() if path == "tags/" + t)
            return dict(id=rid, tag_name=releases[rid], draft=False, prerelease=False, immutable=False)

        def advance(old, new):
            self.assertEqual((old, new), (previous, head))
            refs[pub.CHANNEL] = new

        with mock.patch.object(pub, "api", side_effect=fake_api), \
             mock.patch.object(pub, "revision", side_effect=lambda t: refs.get(t, "")), \
             mock.patch.object(pub, "backup_tag", return_value=backup), \
             mock.patch.object(pub, "advance_channel", side_effect=advance), \
             mock.patch.object(pub, "verify") as verify:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                pub.promote(tag, head, state)
            self.assertEqual(releases, {1: backup, 2: tag})
            pub.promote(tag, head, state)
            pub.promote(tag, head, state)
            self.assertEqual(changes, [1, "interrupted", 2])
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(releases, {1: backup, 2: pub.CHANNEL})
            refs[pub.CHANNEL] = "d" * 64
            with self.assertRaisesRegex(RuntimeError, "Unexpected rolling"):
                pub.promote(tag, head, state)

    def test_retirement_requires_an_exact_pushed_lock_and_unchanged_channel(self) -> None:
        pub = load_module(SCRIPTS_DIR / "publish_toolchain.py", "pub_retire")
        head, tip, previous = "a" * 64, "b" * 64, "c" * 40
        ref = "refs/heads/ci/test"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pub, "DIST", Path(tmp)):
            path = pub.DIST / "toolchain.lock.json"
            meta = dict(builder_commit=head, image_digest="sha256:" + "d" * 64)
            (pub.DIST / "toolchain-metadata.json").write_text(json.dumps(meta))
            sums = pub.DIST / "SHA256SUMS-toolchain.txt"
            sums.write_bytes(b"fixture")
            lock = dict(meta, sums_sha256=pub.sha(sums)[7:])
            path.write_bytes(json.dumps(lock).encode())
            with mock.patch.object(pub, "command", side_effect=["", tip, previous + " " + ref]):
                with self.assertRaisesRegex(RuntimeError, "not pushed"):
                    pub.published_lock(path, "ci/test")
            with mock.patch.object(pub, "command", side_effect=["", tip, tip + " " + ref] * 2), \
                 mock.patch.object(subprocess, "check_output", side_effect=[b"{}", path.read_bytes()]):
                with self.assertRaisesRegex(RuntimeError, "committed lock"):
                    pub.published_lock(path, "ci/test")
                self.assertEqual(pub.published_lock(path, "ci/test"), lock)
            state = dict(old=1, id=2, tag="toolchain-build-2-1", previous=previous)
            with mock.patch.object(pub, "revision", side_effect=[head, previous, tip]), \
                 mock.patch.object(pub, "verify"), mock.patch.object(pub, "backup_tag", return_value="backup"), \
                 mock.patch.object(pub, "api", return_value=dict(id=2, tag_name="backup")) as api:
                with self.assertRaisesRegex(RuntimeError, "channel changed"):
                    pub.retire(state, head, lock)
                self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))

    def test_recovery_uses_the_builder_tree_and_no_live_versions(self) -> None:
        base = json.loads((REPO_ROOT / "toolchain.lock.json").read_bytes())
        fields = ("clang_version", "clang_full_version", "llvm_commit", "mingw_commit", "rust_toolchain",
                  "toolchain_builder", "host_pgo", "sccache_version", "image_repo")
        args = {k: base[k] for k in fields}
        args.update(repo_root=REPO_ROOT, builder_commit="a" * 64, pinned=True,
                    image_digest="sha256:" + "d" * 64, sums_sha256="e" * 64)
        with mock.patch.object(self.checker, "latest_tracking_versions", side_effect=AssertionError), \
             mock.patch.object(subprocess, "check_output", return_value=b"builder bytes") as show:
            lock = self.updater.build_updated_lock(base, **args)
            self.assertEqual(lock["definition_sha256"], hashlib.sha256(b"\n".join([b"builder bytes"] * 4)).hexdigest())
            self.assertEqual(lock["cargo_c_version"], base["cargo_c_version"])
            self.assertTrue(all(call.args[0][-1].startswith("a" * 64 + ":") for call in show.call_args_list))
            args["llvm_commit"] = "b" * 40
            with self.assertRaisesRegex(ValueError, "pinned input llvm_commit"):
                self.updater.build_updated_lock(base, **args)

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
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("Missing mandatory notice", res.stderr)
            third_party = stage / "LICENSES/third-party"
            third_party.mkdir(parents=True)
            for name in ("vvenc-LICENSE.txt", "vvdec-LICENSE.txt", "lcevcdec-LICENSE.md", "lcevcdec-COPYING.txt"):
                (third_party / name).write_bytes(b"fixture notice")
            complete = subprocess.run(res.args, capture_output=True, text=True)
            self.assertEqual(complete.returncode, 0, complete.stderr)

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
            upstream["zlib"] = json.loads((REPO_ROOT / "packages/manifest.json").read_bytes())["packages"]["zlib"]["sha256"]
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
                pin = dict(packages={k: dict(commit=v) for k, v in upstream.items()})
                DistributionTests.source_fixture(pin, revs_common, arch, "run-1")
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
                        "auto_init_flags": pr.AUTO_INIT_FLAGS,
                        "cfg_enabled": True,
                        "license": pr.PGO_LICENSE,
                        "hot_targets": list(pr.REQUIRED_HOT_TARGETS),
                        "upstream_commits": upstream,
                    }),
                    encoding="utf-8",
                    newline="\n",
                )
            rc, summary = pr.assemble_pgo_release(
                pin=pin, stamp="run-1",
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

    def test_profile_description_rejects_wrong_build(self):
        import pgo_release as pr
        lock_file = REPO_ROOT / "toolchain.lock.json"
        lock = json.loads(lock_file.read_bytes())
        rev = dict(profile="full", license="gpl", verification_complete=True,
                   clang_version=lock["clang_version"], toolchain_digest=lock["image_digest"],
                   upstream_commits={n: "a" * 40 for n in pr.REQUIRED_UPSTREAM_KEYS})
        rev["upstream_commits"]["zlib"] = json.loads((REPO_ROOT / "packages/manifest.json").read_bytes())["packages"]["zlib"]["sha256"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for arch in pr.VALID_ARCHES:
                data = root / f"pgo-clang-{arch}.profdata"
                data.write_bytes(arch.encode("ascii"))
                (root / "revisions.json").write_text(json.dumps(rev))
                data.with_suffix(".coverage.json").write_text(json.dumps(sample_proof(pr.sha256_file(data))))
                pr.describe_profile(root, arch, lock_file, pr.AUTO_INIT_FLAGS)
                with self.assertRaisesRegex(ValueError, "auto-init"):
                    pr.describe_profile(root, arch, lock_file, "")
                desc = json.loads((root / f"pgo-arch-{arch}.json").read_bytes())
                self.assertEqual(desc["auto_init_flags"], pr.AUTO_INIT_FLAGS)
                self.assertEqual(desc["license"], "gplv3-synthetic-lavfi")
                self.assertEqual(desc["sha256"], pr.sha256_file(data))
                self.assertEqual(desc["hot_targets"], list(pr.REQUIRED_HOT_TARGETS))
                for field, value in (("license", "nonfree"), ("profile", "minimal"),
                                     ("verification_complete", False), ("toolchain_digest", "wrong")):
                    (root / "revisions.json").write_text(json.dumps({**rev, field: value}))
                    with self.assertRaises(ValueError):
                        pr.describe_profile(root, arch, lock_file, pr.AUTO_INIT_FLAGS)

    def test_target_auto_init_policy(self):
        import pgo_release as pr
        engine = (SCRIPTS_DIR / "build-engine.sh").read_text()
        self.assertIn(f'AUTO_INIT_FLAGS="{pr.AUTO_INIT_FLAGS}"', engine)
        self.assertIn('--auto-init-flags="$AUTO_INIT_FLAGS"', engine)
        self.assertIn('if [[ "$compiler" == as ]]; then init_flags=""; fi', engine)
        wrapper = engine.split("<<CC_EOF")[1].split("CC_EOF")[0]
        probe, normal = wrapper.split("else", 1)
        self.assertNotIn("$init_flags", probe)
        self.assertIn('OPT_FLAGS="-O3 -mguard=cf $init_flags"', normal)
        self.assertEqual(normal.count("$init_flags"), 1)

    def test_thinlto_and_instrumentation(self):
        import target_policy as policy
        engine = (SCRIPTS_DIR / "build-engine.sh").read_text()
        ld = engine.split("<<LD_EOF")[1].split("LD_EOF")[0]
        probe, product = ld.split("else", 1)
        self.assertIn("--lto-O0 --lto-CGO0", probe)
        self.assertIn("--lto-O3 --lto-CGO3", product)
        self.assertIn("terminal_build.py", ld)
        for path in ("scripts/build-engine.sh", "scripts/cross-build.sh", "scripts/build-options.sh",
                     "scripts/ci-full.sh", "scripts/detect_vm_resources.py", ".github/workflows/build.yml"):
            self.assertNotRegex((REPO_ROOT / path).read_text(), r"(?i)full[-_]lto|-flto=full|lldltopartitions")
        for flag in ("-flto=thin", "--thinlto-import-flags", "--pgo-packages",
                     "-fno-profile-generate", "win32-console-wrapper.c", "--require-avx2", "verify-manifest"):
            self.assertIn(flag, engine)
        self.assertLess(engine.index("pgo_train.host_supports_avx2()"), engine.index("stage_options "))
        self.assertIn('target_policy.py" --pgo-stages "$WORK_DIR/stages.tsv"', engine)
        self.assertIn('target_policy.py" --import-flags', engine)
        self.assertIn('",$PGO_PACKAGES," == *",$name,"*', (SCRIPTS_DIR / "build-options.sh").read_text())
        self.assertIn('ffmpeg|mpv) LTO_OPT=', product)
        self.assertNotIn("$THIN_IMPORT_FLAGS", probe)
        self.assertIn("$THIN_IMPORT_FLAGS", product)
        self.assertEqual(policy.THINLTO_IMPORT_FLAGS, (
            "--mllvm=-import-instr-limit=40", "--mllvm=-import-hot-multiplier=50",
            "--mllvm=-import-cold-multiplier=0.0",
        ))
        cargo = (SCRIPTS_DIR / "cross-build.sh").read_text()
        self.assertIn("CARGO_PROFILE_RELEASE_LTO=off", cargo)
        self.assertIn("-C linker-plugin-lto", cargo)

    def test_detect_vm_resources_tiers(self) -> None:
        vm = load_module(SCRIPTS_DIR / "detect_vm_resources.py", "detect_vm_resources")
        p_tight = vm.compute_profile(2, 12.0, 10.0, 0.0, 40.0)
        self.assertEqual(p_tight["AUTO_VM_TIER"], "TIGHT_FREE")
        p_ci = vm.compute_profile(4, 15.6, 14.0, 6.0, 60.0)
        self.assertEqual(p_ci["AUTO_VM_TIER"], "CI_STANDARD_16G")
        p_high = vm.compute_profile(8, 64.0, 60.0, 4.0, 120.0)
        self.assertEqual(p_high["AUTO_VM_TIER"], "HIGH_RAM")
        for plan in (p_tight, p_ci, p_high):
            self.assertNotIn("AUTO_FULL_LTO_TIER", plan)
            self.assertGreaterEqual(plan["AUTO_THINLTO_JOBS"], 1)
            self.assertEqual(plan["AUTO_RUST_LTO"], "thin")


class BuildDiagnosticsTests(unittest.TestCase):
    def test_only_host_generated_enum_diagnostics_are_grouped(self) -> None:
        bd = load_module(SCRIPTS_DIR / "build_diagnostics.py", "host_output")
        warning = "/work/build-llvm-host/tools/clang/include/clang/Options/Options.inc:23:4: warning: " \
                  "enum types [-Wdeprecated-enum-enum-conversion]"
        context = ["  23 | EXAMPLE", "  | ^", "macro.h:3:8: note: expanded from macro 'EXAMPLE'"]
        keep = ["[monitor 12:00:00Z]", "clang: warning: ignored [-Wprofile-instr-out-of-date]",
                "BOLT-ERROR: failed", "ld.lld: error: undefined symbol", "error: ThinLTO",
                warning.replace("warning:", "error:"), warning.replace("/work/build-llvm-host", "/target")]
        lines = [warning, *context, warning, *context, *keep]
        for stage in ("stage1-host-pgo", "stage2-toolchain"):
            result = list(bd.group_host_enum_warnings(stage, lines))
            self.assertEqual(result[:-1], [warning, *context, *keep])
            self.assertIn("Options.inc=2", result[-1])
        self.assertEqual(list(bd.group_host_enum_warnings("full-x86-64", lines)), lines)

    def test_heartbeat_waits_for_multiple_quiet_signals(self) -> None:
        hb = load_module(SCRIPTS_DIR / "ci_ninja_progress.py", "ninja_progress")
        def sample(n=7, cpu=8, io=500, pid="42"):
            return {"outputs": n, "tasks": {pid: [cpu, io]}, "oldest_compile": 29, "oldest_link": 422}
        prev = sample()
        for _ in range(2):
            cur = sample()
            self.assertNotIn("NOTICE", hb.summarize(prev, cur, 100))
            prev = cur
        self.assertIn("observing only", hb.summarize(prev, sample(), 100))
        for cur in (sample(n=9), sample(cpu=9), sample(io=600), sample(io=None), sample(pid="43"), sample(n=None)):
            self.assertNotIn("NOTICE", hb.summarize(prev, cur, 100))
            self.assertEqual(cur["quiet"], 0)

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

    def test_ci_failure_toolchain_location_and_telemetry_ignored(self) -> None:
        bd = load_module(SCRIPTS_DIR / "build_diagnostics.py", "build_diagnostics")
        ex = bd.Excerpt()
        for idx, line in enumerate(
            (
                "[link-summary] phase=llvm-host links=2 total_wall_s=1.000 total_cpu_s=2.000 max_rss_mib=100.00 slowest=clang:0.800s failed=1",
                "[build-perf] phase=llvm-host wall_s=10.00 avg_cpus=2.00 nr_throttled=0 throttled_usec=0 oom=0 oom_kill=0 cgroup_memory.peak_MiB=512 cgroup_memory.swap.peak_MiB=0",
                "[toolchain-phases] phases=1 total_wall_s=10.00 max_cgroup_peak_mib=512 max_link_rss_mib=100.00 total_links=2 total_compile_targets=10",
                "[resources] cgroup counters (cumulative) oom=0 oom_kill=0 oom_group_kill=0 peak_MiB=512",
                "fatal error: real failure",
            ),
            1,
        ):
            ex.add(idx, line)
        self.assertEqual(ex.cause, "fatal error: real failure")

        ex_tail = bd.Excerpt()
        ex_tail.add(1, "actual trailing message")
        ex_tail.add(2, "[build-perf] phase=llvm-host wall_s=1.00 avg_cpus=n/a")
        ex_tail.add(3, "[link-summary] phase=llvm-host links=1 total_wall_s=0.100 total_cpu_s=0.100 max_rss_mib=1.00 slowest=a:0.100s failed=0")
        ex_tail.add(4, "[toolchain-phases] phases=1 total_wall_s=1.00")
        self.assertEqual(bd.annotation_cause(ex_tail), "actual trailing message")

        ex_warn = bd.Excerpt()
        ex_warn.add(1, "aclocal: warning: couldn't open directory 'm4': No such file or directory")
        ex_warn.add(2, "gcc: warning: x86_64-w64-mingw32: linker input file unused because linking not done")
        ex_warn.add(3, "gcc: error: x86_64-w64-mingw32: linker input file not found: No such file or directory")
        self.assertEqual(
            ex_warn.cause,
            "gcc: error: x86_64-w64-mingw32: linker input file not found: No such file or directory",
        )

        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
            script = Path(fh.name)
            fh.write(
                "import sys\n"
                "print('[ci-failure] stage=toolchain:host-pgo-suite file=build-toolchain.sh line=123 exit_code=1')\n"
                "print('[ci-cause] clang++: error: boom')\n"
                "sys.exit(1)\n"
            )
        try:
            res = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "build_diagnostics.py"), "run", "stage1-host-pgo", sys.executable, str(script)],
                capture_output=True,
                text=True,
                env={**os.environ, "GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"},
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("::error title=CI failure (toolchain:host-pgo-suite build-toolchain.sh:123)::", res.stdout)
        finally:
            script.unlink(missing_ok=True)


class BuildMetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.metrics = load_module(SCRIPTS_DIR / "build_metrics.py", "build_metrics")
        load_module(SCRIPTS_DIR / "terminal_thinlto.py", "terminal_thinlto")
        load_module(SCRIPTS_DIR / "terminal_build.py", "terminal_build")

    def test_runner_and_root_disk_allowlist(self) -> None:
        import io
        import contextlib

        def fake_probe(*cmd):
            if cmd[0] == "findmnt":
                return "/dev/nvme0n1p1 ext4\n"
            if cmd[0] == "df":
                return "Filesystem Type 1024-blocks Used Available Capacity Mounted on\n/dev/nvme0n1p1 ext4 1 1 1 50% /\n"
            if cmd[0] == "lscpu":
                return "Model name: AMD EPYC 7763 64-Core Processor\nThread(s) per core: 2\n"
            return ""

        with mock.patch.object(self.metrics, "probe", side_effect=fake_probe), \
             mock.patch.dict(os.environ, {"ImageVersion": "20261228.1.0", "SECRET_TOKEN": "do_not_leak"}):
            self.assertEqual(self.metrics.root_disk(), ("nvme", "ext4"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.metrics.runner()
        out = buf.getvalue()
        self.assertIn('[runner] image_version=20261228.1.0 cpu="AMD EPYC 7763 64-Core Processor"', out)
        self.assertIn("threads_per_core=2 root=nvme fs=ext4", out)
        self.assertNotIn("do_not_leak", out)

    def test_resolve_cgroup_dir_from_proc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cg_root = Path(tmp) / "cgroup"
            leaf = cg_root / "actions.slice" / "job1.scope"
            leaf.mkdir(parents=True)
            (leaf / "cpu.stat").write_text("usage_usec 123\n", encoding="ascii")
            orig_read = self.metrics.read

            def fake_read(path: Path) -> str:
                if path == Path("/proc/self/cgroup"):
                    return "0::/actions.slice/job1.scope\n"
                return orig_read(path)

            with mock.patch.object(self.metrics, "read", side_effect=fake_read):
                self.assertEqual(self.metrics.resolve_cgroup_dir(cg_root), leaf)

    def test_measure_link_skips_probes_and_records_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "links.trace"
            rc_probe = self.metrics.measure_link(
                "llvm-host",
                trace,
                [sys.executable, "-c", "pass", "-o", "/tmp/cmTC_12345/cmTC_12345"],
            )
            self.assertEqual(rc_probe, 0)
            self.assertFalse(trace.exists())

            rc = self.metrics.measure_link(
                "host-pgo-suite",
                trace,
                [sys.executable, "-c", "import sys; sys.exit(7)", "-o", "/tmp/out/train full$v3.exe"],
            )
            self.assertEqual(rc, 7)
            lines = trace.read_text(encoding="ascii").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIsNotNone(self.metrics.LINK_MEAS.fullmatch(lines[0]), lines[0])
            self.assertIn("link_meas host-pgo-suite train_full_v3.exe ", lines[0])
            self.assertTrue(lines[0].endswith(" 7"))

    def test_ninja_compile_stats_after_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nlog = Path(tmp) / ".ninja_log"
            prefix = "# ninja log v5\n0\t1000\t1\told.o\t111\n"
            nlog.write_text(prefix, encoding="utf-8", newline="\n")
            cursor = [nlog.stat().st_ino, nlog.stat().st_size]
            with nlog.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write("1000\t3000\t2\tsrc/a.cpp.o\t222\n")
                fh.write("2000\t5000\t2\tsrc/b.cpp.o\t333\n")
                fh.write("5000\t7500\t2\tbin/clang\t444\n")
            stats = self.metrics.ninja_compile_stats(nlog, cursor)
            self.assertIsNotNone(stats)
            self.assertEqual(stats["targets"], 3)
            self.assertEqual(stats["compile_targets"], 2)
            self.assertAlmostEqual(stats["compile_wall_s"], 4.0, places=3)
            self.assertAlmostEqual(stats["compile_edge_sum_s"], 5.0, places=3)
            self.assertAlmostEqual(stats["max_compile_s"], 3.0, places=3)
            self.assertEqual(stats["link_targets"], 1)
            self.assertAlmostEqual(stats["link_wall_s"], 2.5, places=3)
            self.assertAlmostEqual(stats["max_link_s"], 2.5, places=3)

    def test_link_report_terminal_report_and_phase_summary(self) -> None:
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            summary = self.metrics.link_report(
                "host-pgo-suite",
                [
                    "link_meas host-pgo-suite a.exe 1.250000 2.500000 2048 0",
                    "link_meas host-pgo-suite b.exe 0.500000 0.750000 4096 1",
                    "link_meas host-pgo-suite bad.exe 1.0 1.0 100 0 ::error::secret",
                    "link_meas other-phase c.exe 9.000000 9.000000 9999 0",
                ],
            )
            self.metrics.terminal_report(
                "main",
                [
                    "cc ffmpeg 10.0 2.0 1.5 0.5",
                    "cc ffmpeg 11.0 2.0 1.5 0.5",
                    "link ffmpeg 3 available 3.000000 8.000000 2048 1.200000 0",
                    "build ffmpeg 3 available 1.100000 12 3 0",
                    "build ffmpeg 3 token=secret 1.000000 0 0 0",
                ],
            )
        out = buf.getvalue()
        self.assertEqual(summary["links"], 2)
        self.assertEqual(summary["failed"], 1)
        self.assertAlmostEqual(summary["max_rss_mib"], 4.0, places=2)
        self.assertIn("[link-summary] phase=host-pgo-suite links=2 total_wall_s=1.750 total_cpu_s=3.250 max_rss_mib=4.00 slowest=a.exe:1.250s failed=1", out)
        self.assertIn("[terminal-compile] phase=main target=ffmpeg jobs=3 reason=available", out)
        self.assertIn("calls=2 wall_s=3.000 span_s=3.000 cpu_s=4.000 avg_cpus=1.33", out)
        self.assertIn("[thinlto-summary] phase=main target=ffmpeg links=1 total_wall_s=3.000 max_rss_mib=2.00 fallback_count=0 failed=0", out)
        self.assertNotIn("secret", out)

        with tempfile.TemporaryDirectory() as tmp:
            plog = Path(tmp) / "phases.log"
            plog.write_text(
                "phase llvm-host 100.50 3.80 4096 1024.50 12 500\n"
                "phase host-pgo-suite 20.25 1.50 2048 512.00 3 6\n"
                "phase injected token=secret 1.00 1.00 1 1.00 1 1\n",
                encoding="ascii",
                newline="\n",
            )
            pbuf = io.StringIO()
            with contextlib.redirect_stdout(pbuf):
                self.metrics.phase_summary(plog)
            pout = pbuf.getvalue()
            self.assertIn("[toolchain-phase] phase=llvm-host wall_s=100.50 avg_cpus=3.80 cgroup_peak_mib=4096 link_max_rss_mib=1024.50 links=12 compile_targets=500", pout)
            self.assertIn("[toolchain-phases] phases=2 total_wall_s=120.75 max_cgroup_peak_mib=4096 max_link_rss_mib=1024.50 total_links=15 total_compile_targets=506", pout)
            self.assertNotIn("secret", pout)


class M1BuildEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mt = load_module(SCRIPTS_DIR / "manifest_tool.py", "manifest_tool")
        self.rr = load_module(SCRIPTS_DIR / "release_revisions.py", "release_revisions")
        self.manifest = REPO_ROOT / "packages" / "manifest.json"

    def test_manifest_valid_both_channels(self) -> None:
        pkgs_n, sha_n, order_n = self.mt.validate_manifest(
            self.manifest,
            profile="minimal",
            license_mode="gpl",
            channel="nightly",
            repo_root=REPO_ROOT,
        )
        pkgs_s, sha_s, order_s = self.mt.validate_manifest(
            self.manifest,
            profile="minimal",
            license_mode="gpl",
            channel="stable",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(sha_n, sha_s)
        self.assertEqual(len(order_n), 17)
        self.assertEqual(order_n, order_s)
        self.assertEqual(pkgs_n["ffmpeg"]["ref"], "master")
        self.assertEqual(pkgs_n["mpv"]["ref"], "master")
        self.assertEqual(pkgs_s["ffmpeg"]["ref"], "n9.1")
        self.assertEqual(pkgs_s["mpv"]["ref"], "v0.42.0")
        self.assertEqual(pkgs_s["libplacebo"]["ref"], "v7.387.0")
        self.assertEqual(len(pkgs_n["libiconv"]["sha256"]), 64)
        self.assertEqual(pkgs_n["vulkan-shim-loader"]["extra_repos"][0]["name"], "vulkan-headers")

    def test_manifest_license_and_dag_gates(self) -> None:
        base = json.loads(self.manifest.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # Nonfree package rejected in gpl mode.
            m_nf = json.loads(json.dumps(base))
            m_nf["packages"]["zlib"]["nonfree_only"] = True
            p_nf = tdir / "nf.json"
            p_nf.write_text(json.dumps(m_nf), encoding="utf-8", newline="\n")
            with self.assertRaises(self.mt.ManifestError):
                self.mt.validate_manifest(p_nf, profile="minimal", license_mode="gpl", channel="nightly", repo_root=REPO_ROOT)

            # GPL-2.0-only rejected.
            m_g2 = json.loads(json.dumps(base))
            m_g2["packages"]["zlib"]["license"] = "GPL-2.0-only"
            p_g2 = tdir / "g2.json"
            p_g2.write_text(json.dumps(m_g2), encoding="utf-8", newline="\n")
            with self.assertRaises(self.mt.ManifestError):
                self.mt.validate_manifest(p_g2, profile="minimal", license_mode="gpl", channel="nightly", repo_root=REPO_ROOT)

            # Out-of-order dependency rejected.
            m_dag = json.loads(json.dumps(base))
            m_dag["profiles"]["minimal"] = ["freetype", "zlib", *m_dag["profiles"]["minimal"][2:]]
            p_dag = tdir / "dag.json"
            p_dag.write_text(json.dumps(m_dag), encoding="utf-8", newline="\n")
            with self.assertRaises(self.mt.ManifestError):
                self.mt.validate_manifest(p_dag, profile="minimal", license_mode="gpl", channel="nightly", repo_root=REPO_ROOT)

    def test_manifest_write_revisions_compatible_with_release_revisions(self) -> None:
        import source_evidence as evidence
        sg = self.mt.sg
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pin_path = tdir / "pinned.json"
            args = ["--manifest", str(self.manifest), "--profile", "minimal",
                    "--channel", "nightly", "--license", "gpl"]
            with mock.patch.object(sg, "lookup", return_value=("branch", "a" * 40)), mock.patch("builtins.print"):
                self.assertEqual(self.mt.main(["resolve-commits", *args, "--out", str(pin_path)]), 0)
            pin = json.loads(pin_path.read_bytes())
            paths = {}
            builder, digest = "f" * 64, "sha256:" + "1" * 64
            for arch in ("x86-64-v3", "x86-64"):
                root = tdir / arch
                root.mkdir()
                paths[arch] = root / "revisions.json"
                cli = ["write-revisions", *args, "--pinned", str(pin_path), "--out", str(paths[arch]),
                       "--clang-version", "23", "--repo-sha", builder, "--toolchain-digest", digest,
                       "--arch", arch, "--stamp", "run-1", "--evidence-dir", str(root)]
                opts = self.mt.build_parser().parse_args(cli)
                for name, pkg in pin["packages"].items():
                    receipts = {e["name"]: dict(head=e["commit"], source=e.get("repo", e.get("url")),
                                                attempts=1, submodules={"child": "a" * 40} if e.get("submodules") else {})
                                for e in evidence.entries(pkg)}
                    file = root / (name + ".base")
                    evidence.write_once(file, dict(identity=evidence.identity(opts, pin), receipts=receipts,
                                                   package=pkg))
                    patch = {}
                    if pkg.get("source_patch"):
                        patch[name] = dict(head=pkg["commit"], paths=[], digest="")
                        evidence.write_once(root / (name + ".patch"), patch)
                    evidence.write_once(root / (name + ".done"), dict(
                        receipt_sha256=sha256_bytes(file.read_bytes()), patch=patch))
                self.assertEqual(self.mt.main(cli), 0)
            merged = self.rr.merge_revisions(paths, builder=builder, digest=digest, stamp="run-1", pin=pin,
                                              ffmpeg=pin["ffmpeg_commit"], manifest_sha256=pin["manifest_sha256"])
            self.assertEqual(merged["manifest_sha256"], pin["manifest_sha256"])
            self.assertIn("vulkan-headers", merged["upstream_commits"])

    def test_verify_build_minimal_profile_report_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            stage = tdir / "stage"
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
            cfg_ok = tdir / "config.mak"
            cfg_lines = [
                "CONFIG_GPL=yes",
                "CONFIG_VERSION3=yes",
                "CONFIG_LIBASS=yes",
                "CONFIG_LIBFREETYPE=yes",
                "CONFIG_LIBFRIBIDI=yes",
                "CONFIG_LIBHARFBUZZ=yes",
                "CONFIG_LIBPLACEBO=yes",
                "CONFIG_VULKAN=yes",
                "CONFIG_D3D11VA=yes",
                "CONFIG_D3D12VA=yes",
                "CONFIG_DXVA2=yes",
                "CONFIG_NVENC=yes",
                "CONFIG_NVDEC=yes",
                "CONFIG_CUDA_LLVM=yes",
                "CONFIG_SDL2=yes",
                "EXTRALIBS-ffmpeg=--enable-lto=thin",
            ]
            cfg_ok.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8", newline="\n")
            msha = "2" * 64
            res = subprocess.run([
                sys.executable, str(SCRIPTS_DIR / "verify_build.py"),
                "--target", str(stage),
                "--package", "ffmpeg",
                "--profile", "minimal",
                "--license", "gpl",
                "--config-mak", str(cfg_ok),
                "--manifest-sha256", msha,
            ], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            report = json.loads((stage / "build-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["Profile"], "minimal")
            self.assertEqual(report["ManifestSha256"], msha)

            cfg_missing = tdir / "config-missing.mak"
            cfg_missing.write_text(
                "\n".join(ln for ln in cfg_lines if "LIBPLACEBO" not in ln) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            res_miss = subprocess.run([
                sys.executable, str(SCRIPTS_DIR / "verify_build.py"),
                "--target", str(stage),
                "--package", "ffmpeg",
                "--profile", "minimal",
                "--license", "gpl",
                "--config-mak", str(cfg_missing),
                "--no-report",
            ], capture_output=True, text=True)
            self.assertNotEqual(res_miss.returncode, 0)

            cfg_leak = tdir / "config-leak.mak"
            cfg_leak.write_text("\n".join([*cfg_lines, "CONFIG_NONFREE=yes"]) + "\n", encoding="utf-8", newline="\n")
            res_leak = subprocess.run([
                sys.executable, str(SCRIPTS_DIR / "verify_build.py"),
                "--target", str(stage),
                "--package", "ffmpeg",
                "--profile", "minimal",
                "--license", "gpl",
                "--config-mak", str(cfg_leak),
                "--no-report",
            ], capture_output=True, text=True)
            self.assertNotEqual(res_leak.returncode, 0)

    def test_build_diagnostics_engine_failure_and_ps1_minimal(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
            script = Path(fh.name)
            fh.write(
                "import sys\n"
                "print('[ci-failure] stage=engine:ffmpeg file=build-engine.sh line=42 exit_code=1')\n"
                "print('[ci-cause] configure failed')\n"
                "sys.exit(1)\n"
            )
        try:
            res = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "build_diagnostics.py"), "run", "m1-x86-64-v3", sys.executable, str(script)],
                capture_output=True,
                text=True,
                env={**os.environ, "GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"},
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("::error title=CI failure (engine:ffmpeg build-engine.sh:42)::", res.stdout)
        finally:
            script.unlink(missing_ok=True)

        ps1 = (SCRIPTS_DIR / "Verify-WindowsBuild.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("[ValidateSet('full', 'minimal')]", ps1)
        self.assertIn("$isMinimal = ($Profile -eq 'minimal')", ps1)
        self.assertIn("minimal_testsrc2", ps1)

        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
            stage_script = Path(fh.name)
            fh.write(
                "import sys\n"
                "print('==> [engine:gpl:x86-64] Stage: libunibreak (scripts.d/18-libunibreak.sh)')\n"
                "print(\"aclocal: warning: couldn't open directory 'm4': No such file or directory\")\n"
                "print('error: recovered earlier stage line')\n"
                "print('==> [engine:gpl:x86-64] Stage: luajit (scripts.d/40-luajit.sh)')\n"
                "print('gcc: error: real luajit failure')\n"
                "print('[ci-failure] stage=engine:luajit file=build-engine.sh line=538 exit_code=2')\n"
                "sys.exit(2)\n"
            )
        try:
            res_stage = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "build_diagnostics.py"), "run", "m1-x86-64", sys.executable, str(stage_script)],
                capture_output=True,
                text=True,
                env={**os.environ, "GITHUB_ACTIONS": "true", "CI_RETRIES_LEFT": "0"},
            )
            self.assertEqual(res_stage.returncode, 2)
            ann_lines = [ln for ln in res_stage.stdout.splitlines() if ln.startswith("::error ")]
            self.assertEqual(len(ann_lines), 1)
            self.assertIn("gcc: error: real luajit failure", ann_lines[0])
            self.assertNotIn("aclocal: warning", ann_lines[0])
        finally:
            stage_script.unlink(missing_ok=True)

        luajit_sh = (REPO_ROOT / "scripts.d" / "40-luajit.sh").read_text(encoding="utf-8")
        self.assertIn('if [[ "$PROFILE" == full ]]; then lua_lto=1; fi', luajit_sh)
        self.assertEqual(luajit_sh.count('env -u TARGET_ARCH LTO="$lua_lto" make'), 2)
        self.assertNotIn('TARGET_ARCH=""', luajit_sh)

    def test_mpv_com_cfg_patcher_in_90_mpv(self) -> None:
        mpv_sh = (REPO_ROOT / "scripts.d" / "90-mpv.sh").read_text(encoding="utf-8")
        m = re.search(r"<<'PY_MPV_COM_CFG'\n(.*?)\nPY_MPV_COM_CFG\n", mpv_sh, flags=re.S)
        self.assertIsNotNone(m, "PY_MPV_COM_CFG block missing in scripts.d/90-mpv.sh")
        patcher_src = m.group(1)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # Case 1: inline link_args list with -nodefaultlibs (plus idempotency)
            meson_inline = tdir / "meson-inline.build"
            meson_inline.write_text(
                "executable('mpv', 'osdep/win32-console-wrapper.c',\n"
                "    link_args: ['-municode', '-nostartfiles', '-nodefaultlibs', '-Wl,--subsystem,console'],\n"
                "    name_suffix: 'com')\n",
                encoding="utf-8",
                newline="\n",
            )
            r1 = subprocess.run([sys.executable, "-c", patcher_src, str(meson_inline)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
            once = meson_inline.read_text(encoding="utf-8")
            self.assertIn("'-nodefaultlibs', '-Wl,-u,_load_config_used', '-lmingwex'", once)
            r2 = subprocess.run([sys.executable, "-c", patcher_src, str(meson_inline)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
            self.assertEqual(meson_inline.read_text(encoding="utf-8"), once)

            # Case 2: expression link_args variable
            meson_expr = tdir / "meson-expr.build"
            meson_expr.write_text(
                "executable('mpv', 'osdep/win32-console-wrapper.c',\n"
                "    link_args: wrapper_args,\n"
                "    name_suffix: 'com')\n",
                encoding="utf-8",
                newline="\n",
            )
            r3 = subprocess.run([sys.executable, "-c", patcher_src, str(meson_expr)], capture_output=True, text=True)
            self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
            self.assertIn(
                "link_args: wrapper_args + ['-Wl,-u,_load_config_used', '-lmingwex'],",
                meson_expr.read_text(encoding="utf-8"),
            )

    def test_ffmpeg_vk_compat_patcher_in_80_ffmpeg(self) -> None:
        ff_sh = (REPO_ROOT / "scripts.d" / "80-ffmpeg.sh").read_text(encoding="utf-8")
        m = re.search(r"<<'PY_FFMPEG_VK_COMPAT'\n(.*?)\nPY_FFMPEG_VK_COMPAT\n", ff_sh, flags=re.S)
        self.assertIsNotNone(m, "PY_FFMPEG_VK_COMPAT block missing in scripts.d/80-ffmpeg.sh")
        patcher_src = m.group(1)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            vk_new = tdir / "vk_new"
            vk_new.mkdir()
            (vk_new / "vulkan_beta.h").write_text("// no portability subset macro\n", encoding="utf-8", newline="\n")

            # Case 1: Vulkan-Headers >= 1.4.370 + FFmpeg n9.1 macro entry (plus idempotency)
            src_n91 = tdir / "hwcontext_n91.c"
            src_n91.write_text(
                "static const VulkanOptExtension optional_device_exts[] = {\n"
                "    { VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME, FF_VK_EXT_PORTABILITY_SUBSET },\n"
                "};\n",
                encoding="utf-8",
                newline="\n",
            )
            r1 = subprocess.run([sys.executable, "-c", patcher_src, str(src_n91), str(vk_new)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
            once = src_n91.read_text(encoding="utf-8")
            self.assertIn('{ "VK_KHR_portability_subset", FF_VK_EXT_PORTABILITY_SUBSET }', once)
            self.assertNotIn("VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME", once)
            r2 = subprocess.run([sys.executable, "-c", patcher_src, str(src_n91), str(vk_new)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
            self.assertEqual(src_n91.read_text(encoding="utf-8"), once)

            # Case 2: FFmpeg master already uses string literal -> untouched no-op
            src_master = tdir / "hwcontext_master.c"
            master_txt = '    { "VK_KHR_portability_subset", FF_VK_EXT_PORTABILITY_SUBSET },\n'
            src_master.write_text(master_txt, encoding="utf-8", newline="\n")
            r3 = subprocess.run([sys.executable, "-c", patcher_src, str(src_master), str(vk_new)], capture_output=True, text=True)
            self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
            self.assertEqual(src_master.read_text(encoding="utf-8"), master_txt)

            # Case 3: Older Vulkan-Headers <= 1.4.369 defines macro -> untouched no-op
            vk_old = tdir / "vk_old"
            vk_old.mkdir()
            (vk_old / "vulkan_beta.h").write_text(
                '#define VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME "VK_KHR_portability_subset"\n',
                encoding="utf-8",
                newline="\n",
            )
            src_old = tdir / "hwcontext_old.c"
            old_txt = "    { VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME, FF_VK_EXT_PORTABILITY_SUBSET },\n"
            src_old.write_text(old_txt, encoding="utf-8", newline="\n")
            r4 = subprocess.run([sys.executable, "-c", patcher_src, str(src_old), str(vk_old)], capture_output=True, text=True)
            self.assertEqual(r4.returncode, 0, r4.stderr + r4.stdout)
            self.assertEqual(src_old.read_text(encoding="utf-8"), old_txt)


class ArchiveTests(unittest.TestCase):
    def test_ladspa_real_header_and_notice_without_doc_symlink(self):
        import manifest_tool as mt

        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "sdk.tgz"
            dest = Path(tmp) / "extracted"
            for target in ("../src/ladspa.h", "../../outside", "/absolute"):
                with self.subTest(target=target), tarfile.open(archive, "w:gz") as tf:
                    for rel in ("src/ladspa.h", "doc/COPYING"):
                        item = tarfile.TarInfo("ladspa_sdk_1.17/" + rel)
                        item.size = 3
                        tf.addfile(item, io.BytesIO(b"sdk"))
                    link = tarfile.TarInfo("ladspa_sdk_1.17/doc/ladspa.h.txt")
                    link.type = tarfile.SYMTYPE
                    link.linkname = target
                    tf.addfile(link)
                if target == "../src/ladspa.h":
                    mt._extract_tarball_safe(archive, dest)
                    self.assertEqual((dest / "src/ladspa.h").read_bytes(), b"sdk")
                    self.assertEqual((dest / "doc/COPYING").read_bytes(), b"sdk")
                    self.assertFalse((dest / "doc/ladspa.h.txt").is_symlink())
                    self.assertFalse((dest / "doc/ladspa.h.txt").exists())
                else:
                    with self.assertRaisesRegex(mt.ManifestError, "Unsafe tar link"):
                        mt._extract_tarball_safe(archive, dest)


class FullBuildTests(unittest.TestCase):
    def setUp(self):
        import argparse
        import manifest_tool as mt
        self.mt = mt
        self.args = argparse.Namespace(manifest=REPO_ROOT / "packages/manifest.json", profile="full",
                                       license="gpl", channel="stable", repo_root=REPO_ROOT, ffmpeg_ref="", mpv_ref="")
        self.manifest = json.loads(self.args.manifest.read_bytes())

    def test_full_profiles_and_required_stages(self):
        for channel in ("stable", "nightly"):
            pkgs, _, order = self.mt.validate_manifest(self.args.manifest, profile="full", license_mode="gpl",
                                                       channel=channel, repo_root=REPO_ROOT)
            self.assertEqual(order[-1], "mpv")
            self.assertEqual([n for n in order if not pkgs[n]["stage"].endswith("85-player.sh")][-2:],
                             ["ffmpeg", "mpv"])
            self.assertTrue(all(pkgs[n]["stage"].endswith("85-player.sh") for n in order[order.index("ffmpeg")+1:-1]))
            self.assertEqual(pkgs["mujs"]["git_mirrors"], ["https://github.com/ArtifexSoftware/mujs.git"])
            self.assertFalse(pkgs["x264"]["git_mirrors"])
            self.assertEqual(len(self.manifest["profiles"]["minimal"]), 17)
            self.assertLess(set(self.manifest["profiles"]["minimal"]), set(order))
            self.assertEqual(set(order), set(self.manifest["packages"]))
            self.assertTrue({"x264", "x265", "vpx", "rav1e", "vmaf", "vvenc", "vvdec", "lcevcdec", "liblc3",
                             "libvpl", "librsvg", "lilv", "cairo", "whisper", "opencolorio", "opencl-icd",
                             "chromaprint", "libcdio-paranoia", "libflite", "liblensfun", "librist",
                             "libzmq", "librabbitmq", "libcaca", "libqrencode", "libquirc", "libvidstab",
                             "frei0r", "ladspa", "curl", "gmp"}.issubset(pkgs["ffmpeg"]["depends"]))
            self.assertEqual(pkgs["ffmpeg"]["ref"], self.manifest["channels"][channel]["ffmpeg"]["ref"])
            self.assertEqual(pkgs["mpv"]["ref"], self.manifest["channels"][channel]["mpv"]["ref"])
            self.assertFalse(any(p["nonfree_only"] for p in pkgs.values()))
        script = (REPO_ROOT / "scripts.d/80-ffmpeg.sh").read_text()
        for feature in ("gmp libcurl frei0r ladspa opencl libvidstab libqrencode libquirc chromaprint "
                        "librist libzmq librabbitmq libcaca libcdio libflite lv2 cairo liblensfun librsvg "
                        "libopencolorio whisper libvmaf libvvdec liblcevc-dec libx264 libx265 libvpx librav1e").split():
            self.assertIn(f"--enable-{feature}", script)
        self.assertIn("--bit-depth=all", (REPO_ROOT / "scripts.d/55-video.sh").read_text())
        self.assertIn("-DENABLE_MULTILIB=ON", (REPO_ROOT / "scripts.d/55-video.sh").read_text())

    def test_suite_notice_coverage(self):
        from bundle_licenses import SUITE_PACKAGES, require_suite_notices
        self.assertEqual(set(SUITE_PACKAGES), {key for key, spec in self.manifest["packages"].items()
                                              if spec.get("stage") == "scripts.d/76-suite.sh"})
        names = {p + "-LICENSE.txt" for p in SUITE_PACKAGES}
        names.update({"libpsl-LICENSE.chromium", "libopenmpt-LICENSE.BSD-3-Clause.txt",
                      "libopenmpt-LICENSE.BSL-1.0.txt", "shaderc-LICENSE-glslang.txt",
                      "shaderc-LICENSE-spirv-headers.txt", "shaderc-LICENSE-spirv-tools.txt"})
        require_suite_notices(names)
        for name in ("libtheora-LICENSE.txt", "libpsl-LICENSE.chromium", "libopenmpt-LICENSE.BSL-1.0.txt"):
            with self.assertRaises(RuntimeError):
                require_suite_notices(names - {name})

    def test_teletext_subset_fail_closed(self):
        import teletext_smoke as smoke
        import zvbi_subset as z
        for bad in [*z.EXCLUDED, "vbi_decode_teletext_8301_local_time",
                    "vbi_decode_teletext_8302_pdc", "vbi_program_id"]:
            self.assertRegex(bad, z.BAD)
        with self.assertRaises(ValueError):
            z.check_objects(["pdc.o"], "")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            root = work / "src/zvbi"
            (root / "src").mkdir(parents=True)
            untouched = root / "src/pdc.c"
            untouched.write_bytes(b"unknown release")
            with self.assertRaisesRegex(ValueError, "unreviewed"):
                z.prepare(root, work)
            self.assertTrue(untouched.exists())
            for status, output in [(0, ""), (0, smoke.TEXT), (1, smoke.TEXT)]:
                with self.assertRaises(RuntimeError):
                    smoke.check(work, lambda exe, args: subprocess.CompletedProcess(args, status, output, ""))
            self.assertEqual((work / "teletext.ts").stat().st_size, 32 * 188)

    def test_suite_inventory_and_source_order(self):
        import ffmpeg_inventory as inv
        order = self.manifest["profiles"]["full"]
        minimal = self.manifest["profiles"]["minimal"]
        packages = self.manifest["packages"]
        for key in ("libdvdnav libdvdread libbluray libudfread libva rubberband openal-soft "
                    "libwebp libtheora xvidcore davs2 xavs2 uavs3d astc libssh srt bzip2 xz-utils "
                    "libzstd opencore-amr vo-amrwbenc libgsm libopenmpt libmodplug game-music-emu "
                    "libbs2b libmysofa snappy zvbi").split():
            self.assertLess(order.index(key), order.index("ffmpeg"))
            self.assertNotIn(key, minimal)
        self.assertTrue({"libpsl", "nghttp2", "nghttp3", "ngtcp2", "libzstd", "brotli"}
                        <= set(packages["curl"]["depends"]))
        import zvbi_subset as z
        self.assertEqual(packages["zvbi"]["sha256"], z.ARCHIVE)
        self.assertIn("zvbi", packages["ffmpeg"]["full_depends"])
        self.assertIn("libzvbi_teletextdec", inv.REQUIRED["decoders"].split())
        self.assertEqual(inv.names("formats", " D. = Demux\n DE mov,mp4  Movie"), ["mov", "mp4"])
        self.assertEqual(inv.names("filters", " T. = timeline\n .. rubberband A->A"), ["rubberband"])
        self.assertEqual(inv.names("protocols", "Input:\n  srt\nOutput:\n  srt"), ["srt"])
        with self.assertRaises(ValueError):
            inv.names("decoders", " V..... = Video")
        registry = {t: inv.REQUIRED.get(t, "sample").split() for t in [*inv.TABLES, "buildconf"]}
        base = dict(commit="a" * 40, arch="x86-64", license="gpl", registry=registry)
        self.assertTrue(inv.compare(base, base)["matched"])
        candidate = dict(base, commit="b" * 40, registry=dict(registry, hwaccels=[]))
        compared = inv.compare(base, candidate)
        self.assertFalse(compared["matched"])
        self.assertEqual(compared["delta"]["hwaccels"]["removed"], ["vaapi"])
        self.assertEqual(inv.missing(candidate["registry"]), {"hwaccels": ["vaapi"]})

    def test_decoder_inventories(self):
        from verify_build import decoder_names
        ff = [" V..... = Video", " A....D aac   AAC", " V....D h264  H.264", " V..... libdav1d AV1"]
        mpv = ["Video decoders:", "    libdav1d (av1) - AV1", "    h264 - H.264"]
        self.assertEqual(decoder_names(ff, "V"), decoder_names(mpv, "V", player=True))
        self.assertEqual(decoder_names(ff, "A"), ["aac"])
        with self.assertRaises(ValueError):
            decoder_names([" A..... = Audio"], "A")

    def test_full_player_features_sdk_and_shader_templates(self):
        import sync_mpv_shaders as shaders
        import verify_build as verify
        opts = (REPO_ROOT / "scripts.d/90-mpv.sh").read_text()
        for feature in ("javascript", "libarchive", "cdda", "dvda", "dvdnav", "libbluray",
                        "subrandr", "openal", "sixel", "uchardet", "rubberband", "vaapi-win32",
                        "sdl2-gamepad", "sdl2-audio", "sdl2-video"):
            self.assertIn(f'-D{feature}="$extras"', opts)
            self.assertIn(feature, verify.PLAYER_FEATURES)
        self.assertIn("CI_PGO_CLANG_FLAGS=", opts)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in (*verify.PLAYER_SDK, "libmpv-2.dll"):
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                (root / name).write_bytes(b"fixture")
            exe = root / "mpv.exe"
            exe.write_bytes(b"List of enabled features: " + " ".join(sorted(verify.PLAYER_FEATURES)).encode())
            self.assertEqual(verify.player_suite(root)["DLL"], "libmpv-2.dll")
            exe.write_bytes(exe.read_bytes().replace(b"javascript", b""))
            with self.assertRaisesRegex(ValueError, "javascript"):
                verify.player_suite(root)
            (root / "include/mpv/client.h").unlink()
            with self.assertRaisesRegex(ValueError, "SDK"):
                verify.player_suite(root)
        template = shaders.INPUT_SHADERS_CONF_NO_INPUT_PLUS
        self.assertNotRegex(template, r"(?m)^(Alt\+g|Ctrl\+Alt\+)")
        anime = shaders.PRESETS_CONF.split("[shader-anime]")[1].split('glsl-shaders="')[1].split('"')[0]
        self.assertIn("CfL_Prediction_Lite", anime)
        for text in (template, shaders.INPUT_SHADERS_CONF,
                     (SCRIPTS_DIR / "Sync-MpvShaders.ps1").read_text(encoding="utf-8-sig")):
            self.assertIn(f'Ctrl+3 no-osd change-list glsl-shaders set "{anime}"', text)

    def test_caption_symbols_are_private_to_the_c_and_cpp_build(self):
        recipe = (REPO_ROOT / "scripts.d/51-foundations.sh").read_text()
        caption = recipe.split("    libaribcaption)", 1)[1].split("    libaribb24)", 1)[0]
        for name in ("Init", "Update", "Final"):
            define = f"-DMD5_{name}=aribcc_MD5_{name}"
            self.assertEqual(recipe.count(define), 1)
            self.assertIn(define, caption)
        for lang in ("C", "CXX"):
            self.assertIn(f'"-DCMAKE_{lang}_FLAGS=$private"', caption)
        self.assertIn('"$TARGET_ARCH-nm" -g "$PREFIX/lib/libaribcaption.a"', caption)
        self.assertIn("MD5_(Init|Update|Final)$", caption)
        self.assertNotIn("--allow-multiple-definition", recipe)

    def test_amf_checkout_fetches_header_cone_and_verifies_head(self):
        sg = self.mt.sg
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("amf", "libvpl"):
                entry = dict(name=name, source_type="git", repo="https://example.org/sample.git",
                             ref="master", git_mirrors=[], ref_kind="branch", extra_repos=[])
                with mock.patch.object(sg, "lookup", return_value=("branch", "d" * 64)):
                    entry.update(sg.resolve(entry))
                pin = {"packages": {name: entry}}
                args = mock.Mock(package=name, dest=Path(tmp) / name)
                with mock.patch.object(self.mt, "_load_pinned", return_value=pin), \
                     mock.patch.object(self.mt, "validate_pins"), mock.patch.object(self.mt.evidence, "record"), \
                     mock.patch.object(sg, "git", return_value=entry["commit"]) as git:
                    self.assertEqual(self.mt.cmd_fetch(args), 0)
                    calls = [call.args[0] for call in git.call_args_list]
                    cone = ["sparse-checkout", "set", "--cone", "amf/public/include"]
                    checkout = ["checkout", "--detach", "FETCH_HEAD"]
                    if name == "amf":
                        self.assertLess(calls.index(cone), calls.index(checkout))
                    else:
                        self.assertNotIn(cone, calls)
                    self.assertEqual(calls[-1], ["rev-parse", "HEAD"])
                    git.return_value = "e" * 64
                    with self.assertRaisesRegex(self.mt.ManifestError, "Fetched commit mismatch"):
                        self.mt.cmd_fetch(args)

    def test_win64_abi_and_shallow_version_generation(self):
        video = (REPO_ROOT / "scripts.d/55-video.sh").read_text().split("    x265)")[0]
        self.assertIn("-mstack-alignment=16", video)
        self.assertIn("-fno-strict-aliasing", video)
        for flag in ("#define STACK_ALIGNMENT 16", "-DSTACK_ALIGNMENT=16"):
            self.assertLess(video.index(flag), video.index("make -j"))
        self.assertNotIn("-fno-lto", video)
        avs = (REPO_ROOT / "scripts.d/64-accelerators.sh").read_text().split("    vapoursynth)")[0]
        x265 = (REPO_ROOT / "scripts.d/55-video.sh").read_text().split("    x265)")[1].split("    svt-av1)")[0]
        for stage in (avs, x265):
            self.assertLess(stage.index("fetch_pinned_tag"), stage.index("cross_cmake"))
        self.assertIn('--exists x265', x265)
        helper = (SCRIPTS_DIR / "cross-build.sh").read_text().split("cross_configure()")[0]
        self.assertIn('tag="refs/tags/$PKG_REF"', helper)
        self.assertIn('fetch --no-tags --depth=1 origin "$tag:$tag"', helper)
        self.assertIn('rev-parse "$tag^{commit}"', helper)
        self.assertIn("rev-parse HEAD", helper)
        self.assertIn("return 1", helper)
        engine = (SCRIPTS_DIR / "build-engine.sh").read_text()
        self.assertIn("TARGET_OPTS+=(-lclang_rt.profile)", engine)
        self.assertIn('-c|-E|-S|-M|-MM|-fsyntax-only', engine)

    def test_pinned_input_bound_to_profile_license_and_sources(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.args
            a.out = Path(td) / "pin.json"
            a.github_output = None
            with mock.patch.object(self.mt.sg, "lookup", side_effect=lambda url, ref, kind:
                                   ("tag" if kind == "auto" else kind, "a" * 40)), \
                 mock.patch("builtins.print"):
                self.mt.cmd_resolve_commits(a)
            data = json.loads(a.out.read_bytes())
            self.mt.validate_pins(data, a)
            for path, replacement in (
                (["license"], "nonfree"), (["profile"], "minimal"), (["channel"], "nightly"),
                (["packages", "dav1d", "transport", "preferred"], "https://example.org/other"),
                (["packages", "vpx", "transport", "verified"], {"https://example.org/other": "a" * 40}),
                (["packages", "x264", "git_mirrors"], ["https://example.org/other"]),
                (["packages", "vvdec", "extra_repos", 0, "commit"], "b"*40),
                (["packages", "lame", "commit"], "c"*64), (["ffmpeg_commit"], "e"*40),
                (["packages", "mpv", "stage"], "scripts.d/05-zlib.sh"),
                (["packages", "x264", "nonfree_only"], True), (["order"], data["order"][:-1]),
            ):
                damaged = json.loads(a.out.read_bytes())
                node = damaged
                for item in path[:-1]:
                    node = node[item]
                node[path[-1]] = replacement
                with self.subTest(path=path), self.assertRaises(self.mt.ManifestError):
                    self.mt.validate_pins(damaged, a)

    def test_nonfree_aliases_and_notice_retention(self):
        import bundle_licenses
        engine = (SCRIPTS_DIR / "build-engine.sh").read_text()
        self.assertLess(engine.index('collect_notices "$pkg"'), engine.index('rm -rf "$pkg_build" "$pkg_src"'))
        helper = (SCRIPTS_DIR / "build-options.sh").read_text()
        for rel in ("avisynthdoc/license.rst", "LICENSES/LGPL-2.1-or-later.txt", "docs/lgpl-3.0.txt", "doc/COPYING"):
            self.assertIn(rel, helper)
        for name in ("libfdk_aac", "fdk-aac", "libfdk_xhe_aac", "libmpeghdec", "libnpp",
                     "cuda-nvcc", "decklink", "libndi_newtek"):
            with self.assertRaises(self.mt.ManifestError):
                self.mt.check_license_policy(name, "MIT", nonfree_only=False, license_mode="gpl")
        with tempfile.TemporaryDirectory() as td:
            src, dest = Path(td) / "source", Path(td) / "dest"
            for rel in ("vvenc/LICENSE.txt", "vvdec/LICENSE.txt", "lcevcdec/COPYING", "lcevcdec/LICENSE.md",
                        "libunibreak/LICENCE", "luajit/COPYRIGHT", "other/License.md"):
                (src / rel).parent.mkdir(parents=True, exist_ok=True)
                (src / rel).write_bytes(b"retain\r\nverbatim")
            copied = bundle_licenses.copy_third_party_notices(src, dest)
            self.assertEqual(len(copied), 7)
            for name in copied:
                self.assertEqual((dest / "LICENSES/third-party" / name).read_bytes(), b"retain\r\nverbatim")

    def test_prune_requires_nonempty_replacement_on_matching_ref(self):
        import cache_policy
        def row(i, arch, run, size=1, ref="refs/heads/ci"):
            return dict(id=i, key=f"full-stable-{arch}-{'a'*64}-{run}-1", size_in_bytes=size, ref=ref)
        rows = [row(1, "x86-64", 1), row(2, "x86-64-v3", 1), row(3, "x86-64", 2),
                row(4, "x86-64-v3", 2, 0), row(5, "x86-64", 1, ref="refs/heads/main"), row(6, "x86-64", 3)]
        self.assertEqual(cache_policy.stale_ids(rows, "refs/heads/ci", 2, 1), [1])

    def test_shared_cache_capacity(self):
        import cache_policy
        self.assertEqual(cache_policy.budget_mib(0), 900)
        for invalid in (None, -1, 9_000_000_000, 10_000_000_000):
            self.assertEqual(cache_policy.budget_mib(invalid), 0)
        usage = 7_000_000_000
        self.assertLessEqual(usage + 4 * cache_policy.budget_mib(usage) * 1024**2, 9_000_000_000)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "output"
            with mock.patch.dict(os.environ, GITHUB_REPOSITORY="example/build", GITHUB_OUTPUT=str(out)), \
                    mock.patch("subprocess.check_output", side_effect=OSError), mock.patch("builtins.print", wraps=print):
                cache_policy.plan_budget()
            self.assertEqual(out.read_text().strip(), "cache_mib=0")

    def test_curl_wine_prefix_is_private_to_stage(self):
        recipe = (REPO_ROOT / "scripts.d/66-filters.sh").read_text().split("    curl)", 1)[1].split(";;", 1)[0]
        self.assertIn('mktemp -d "$BUILD_DIR/curl-wine.XXXXXXXX"', recipe)
        self.assertNotIn("$WORK_DIR/curl-wine", recipe)
        self.assertLess(recipe.index("export WINEPREFIX"), recipe.index('wine "$BUILD_DIR/check-curl.exe"'))
        self.assertIn("timeout 60s wineserver -w", recipe)

    def test_native_shader_compiler_environment(self):
        recipe = (REPO_ROOT / "scripts.d/30-shaderc.sh").read_text()
        host, target = recipe.split('\ncmake -S "$SRC_DIR"')
        self.assertIn('env -u CMAKE_TOOLCHAIN_FILE -u PKG_CONFIG_LIBDIR cmake -S', host)
        self.assertIn('env -u CMAKE_TOOLCHAIN_FILE cmake --build', host)
        self.assertLess(host.index('"$host/StandAlone/glslang" --version'), host.index("install -Dm755"))
        self.assertIn('-DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE"', target)

    def test_full_workflow_publish_and_smoke_gates(self):
        wf = "".join((REPO_ROOT / ".github/workflows" / name).read_text() for name in ("build.yml", "m3-channel.yml"))
        for phrase in ("--profile full", "actions/artifacts/", "always()", "inputs.publish",
                       "github.ref == 'refs/heads/main'", "retention-days: 1", "m3-pass.sh"):
            self.assertIn(phrase, wf)
        engine = (SCRIPTS_DIR / "build-engine.sh").read_text()
        for flag in ("--mingw-prefix", "--expect-wave3", "--expect-curated-shaders",
                     "--mode Official --skip-input-plus", "--src-dir"):
            self.assertIn(flag, engine)
        self.assertNotIn("--allow-no-", engine)
        self.assertIn("--require-smoke", (SCRIPTS_DIR / "ci-full.sh").read_text())
        self.assertIn('collect_notices "$pkg" "$pkg_src" "$NOTICE_DIR/$pkg"', engine)
        self.assertIn('cp "$notice" "$dest/"', (SCRIPTS_DIR / "build-options.sh").read_text())


class DistributionTests(unittest.TestCase):
    @staticmethod
    def source_fixture(pin, rev, arch, stamp):
        pin.update(resolution_id="f" * 32, ffmpeg_commit=rev["ffmpeg_commit"])
        for name, item in pin["packages"].items():
            item.update(name=name, url=f"https://example.org/{name}", mirrors=[])
        rev.update(resolution_id=pin["resolution_id"], source_arch=arch, source_stamp=stamp,
                   repo_urls={k: v["url"] for k, v in pin["packages"].items()},
                   source_receipts={k: dict(head=v["commit"], source=v["url"], attempts=1, submodules={})
                                    for k, v in pin["packages"].items()})

    def test_upstream_versions_and_digests(self):
        import check_updates as updates
        self.assertEqual(updates.newest("ffmpeg", "n8.9", ["n8.10.1", "n9.0-rc1", "v99"]), "n8.10.1")
        self.assertEqual(updates.newest("mpv", "v1.2.3", ["v1.2.4", "v2.0", "v3.0.0-rc"]), "v1.2.4")
        self.assertEqual(updates.newest("libplacebo", "v8.9.9", ["v8.11.0", "v9.0"]), "v8.11.0")
        self.assertEqual(updates.newest("sdl2", "release-2.0.1", ["release-3.1.1"]), "release-2.0.1")
        self.assertEqual(updates.newest("libvpl", "v2.1.0", ["v2023.1.0", "v2.10.0"]), "v2.10.0")
        self.assertEqual(updates.newest("curl", "curl-1_1_1", ["curl-1_11_1"]), "curl-1_11_1")
        items = list(updates.inventory(REPO_ROOT / "packages/manifest.json"))
        for channel in ("stable", "nightly"):
            self.assertEqual({e["name"] for scope, e in items if scope == channel}, {"mpv", "ffmpeg", "libplacebo"})
        tar = next(item for item in items if item[1].get("source_type") == "tarball")
        with mock.patch.object(updates, "archive_digest", return_value="0" * 64):
            self.assertEqual(updates.check(tar)["status"], "mismatch")

    def test_distinct_stable_retention(self):
        import publish_release as release
        groups = {}
        for i, version in enumerate(["n1.0", "n2.0", "n2.0", "n3.0"]):
            groups[i] = release.product_names("ffmpeg", f"{version}-2026010{i+1}-120000-11-1")
        mpv = release.product_names("mpv", "v1.2.3-20260101-120000-11-1")
        names = {name: {"state": "uploaded", "size": 1} for name in sum(groups.values(), []) + mpv + ["foreign.zip"]}
        self.assertEqual(set(release.stable_prune(names)), set(groups[0] + groups[1]))
        names[groups[3][0]]["state"] = "starter"
        self.assertEqual(set(release.stable_prune(names)), set(groups[1]))
        del names[groups[3][0]]
        self.assertEqual(set(release.stable_prune(names)), set(groups[1]))
        daily = [f"daily-202601{i:02d}-120000-11-1" for i in range(1, 17)]
        others = ["stable", "toolchain-latest", "pgo-latest", "manual", "daily-malformed"]
        rows = [dict(tag_name=t, draft=False) for t in daily + others]
        self.assertEqual(release.daily_prune(rows), daily[:2][::-1])

    def test_release_payload_cross_checks_and_corruption(self):
        import full_build as full
        import publish_release as release
        manifest = REPO_ROOT / "packages/manifest.json"
        lock = json.loads((REPO_ROOT / "toolchain.lock.json").read_bytes())
        builder, stamp = "b" * 64, "20261229-030000-43-1"
        refs = json.loads(manifest.read_bytes())["channels"]["stable"]
        pin = dict(license="gpl", profile="full", channel="stable", manifest_sha256=full.sha256_file(manifest),
                   ffmpeg_ref=refs["ffmpeg"]["ref"], ffmpeg_commit="1" * 40,
                   mpv_ref=refs["mpv"]["ref"], mpv_commit="2" * 64)
        commits = {p: pin[p + "_commit"] for p in full.PRODUCTS}
        rev = dict(**pin, verification_complete=True, saved_utc="2026-12-29T02:00:00Z",
                   repo_sha=builder, toolchain_digest=lock["image_digest"],
                   revisions={k: v[:12] for k, v in commits.items()}, upstream_commits=commits)
        pin["packages"] = {name: dict(commit=sha, extra_repos=[]) for name, sha in commits.items()}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dest = root / "dist"
            dest.mkdir()
            for arch in full.ARCHES:
                folder = root / arch
                folder.mkdir()
                self.source_fixture(pin, rev, arch, stamp)
                (folder / "revisions.json").write_bytes(json.dumps(rev).encode())
                sums = []
                for product in full.PRODUCTS:
                    name = full.archive_name(product, arch, stamp)
                    path = folder / name
                    files = ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe") if product == "ffmpeg" else ("mpv.exe", "mpv.com", "libmpv-2.dll")
                    report = dict(Package=product, Profile="full", License="gpl", RuntimeVerified=True,
                                  GccArch=f"clang-{arch}", FFmpegCommit=rev["ffmpeg_commit"],
                                  ManifestSha256=rev["manifest_sha256"], ToolchainDigest=rev["toolchain_digest"],
                                  LtoMode="thin", ThinLtoImportFlags=list(full.THINLTO_IMPORT_FLAGS),
                                  OptimizationProfile="pgo", PgoPackages=list(full.PGO_PACKAGES),
                                  HasWave3Parity=True, HasLibvmaf=True,
                                  X264BitDepthMultilib=True, CuratedShaders={"GlslCount": 25},
                                  SHA256={key: sha256_bytes(key.encode()) for key in files})
                    report["WineSmoke"] = dict(Decoders=dict(V=["h264"], A=["aac"]))
                    if product == "ffmpeg":
                        from ffmpeg_inventory import TABLES, REQUIRED
                        report["WineSmoke"]["SmokeTests"] = {"teletext": "7 exact DVB Teletext cues"}
                        report["WineSmoke"]["Registry"] = {t: REQUIRED.get(t, "sample").split() for t in TABLES}
                    if product == "mpv":
                        report["WineSmoke"]["Mpv"] = dict(MuJSPlayback=True, LuaAutoProfile=True, ClientInitialized=True)
                        report["PlayerSuite"] = dict(DLL=files[-1], Features=sorted(full.PLAYER_FEATURES),
                                                     SDK={k: sha256_bytes(k.encode()) for k in full.PLAYER_SDK})
                    with zipfile.ZipFile(path, "w") as archive:
                        for rel in report.get("PlayerSuite", {}).get("SDK", {}):
                            archive.writestr(rel, rel)
                        archive.write(folder / "revisions.json", "revisions.json")
                        archive.write(REPO_ROOT / "licenses/GPL-3.0.txt", "LICENSE.txt")
                        archive.writestr("THIRD_PARTY_LICENSES.md", arch)
                        archive.writestr("build-report.json", json.dumps(report))
                        for key in files:
                            archive.writestr(key, key)
                        if product == "mpv":
                            for i in range(25):
                                archive.writestr(f"portable_config/shaders/{i}.glsl", str(i))
                    sums.append(f"{full.sha256_file(path)}  {name}")
                (folder / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n")
                summary = full.inspect_build(folder, arch, stamp)
                (folder / "summary.json").write_text(json.dumps(summary))
            with mock.patch("builtins.print"):
                release.prepare(root, pin, builder, stamp, dest)
            self.assertEqual(len(list(dest.iterdir())), 12)
            self.assertEqual(summary["optimization"], "pgo")
            (folder / "summary.json").write_text(json.dumps({**summary, "optimization": "default"}))
            with mock.patch("builtins.print"), self.assertRaisesRegex(ValueError, "cross-arch PGO mismatch"):
                full.compare(root, pin, builder, stamp, False)
            (folder / "summary.json").write_text(json.dumps(summary))
            for product in full.PRODUCTS:
                names = release.product_names(product, pin[product + "_ref"] + "-" + stamp)
                sums = (dest / names[-1]).read_text().splitlines()
                self.assertEqual(sums, [f"{full.sha256_file(dest / name)}  {name}" for name in names[:-1]])
            summary["mpv"]["sha256"] = "0" * 64
            (folder / "summary.json").write_text(json.dumps(summary))
            with mock.patch("builtins.print"), self.assertRaisesRegex(ValueError, "handoff changed"):
                release.prepare(root, pin, builder, stamp, dest)

    def test_pgo_workflow_uses_both_verified_architectures(self):
        import ci_pgo
        import pgo_release as pgo
        lock = json.loads((REPO_ROOT / "toolchain.lock.json").read_bytes())
        repo = "example/build"
        builder = "b" * 64
        digest = pgo.sha256_file(REPO_ROOT / "packages/manifest.json")
        commits = {key: "c" * 40 for key in pgo.REQUIRED_UPSTREAM_KEYS}
        commits["zlib"] = json.loads((REPO_ROOT / "packages/manifest.json").read_bytes())["packages"]["zlib"]["sha256"]
        pin = dict(channel="stable", license="gpl", profile="full", manifest_sha256=digest,
                   packages={k: {"commit": v} for k, v in commits.items()})
        rev = dict(channel="stable", license="gpl", profile="full", manifest_sha256=digest,
                   clang_version=lock["clang_version"], toolchain_digest=lock["image_digest"],
                   verification_complete=True, saved_utc="2026-12-29T00:00:00Z", repo_sha=builder,
                   ffmpeg_commit=commits["ffmpeg"], upstream_commits=commits,
                   revisions={k: v[:12] for k, v in commits.items()})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pinned-manifest").mkdir()
            for arch in pgo.VALID_ARCHES:
                folder = root / f"build-stable-{arch}"
                folder.mkdir()
                self.source_fixture(pin, rev, arch, "run-1")
                (folder / "revisions.json").write_text(json.dumps(rev))
                (folder / f"pgo-clang-{arch}.profdata").write_bytes(arch.encode("ascii"))
                data = folder / f"pgo-clang-{arch}.profdata"
                data.with_suffix(".coverage.json").write_text(json.dumps(sample_proof(pgo.sha256_file(data))))
                pgo.describe_profile(folder, arch, REPO_ROOT / "toolchain.lock.json", pgo.AUTO_INIT_FLAGS)
            (root / "pinned-manifest/stable.json").write_text(json.dumps(pin))
            with mock.patch.dict(os.environ, STAMP="run-1"), mock.patch("builtins.print"):
                ci_pgo.assemble(root, root / "dist", lock, repo, builder, "stable")
            self.assertEqual(ci_pgo.verify(root / "dist", lock, repo)["status"], "verified")
            import profile_store as store
            metadata = root / "dist/pgo-metadata.json"
            initial = json.loads(metadata.read_bytes())
            old = dict(initial, built_utc="2020-01-01T00:00:00Z")
            metadata.write_text(json.dumps(old))
            store.validate(root / "dist", lock, repo, "stable", pin["packages"])
            with self.assertRaises(ValueError):
                store.validate(root / "dist", lock, repo, "nightly", pin["packages"])
            for values in (dict(channel="nightly", version=store.version("nightly")),
                           dict(policy={}), dict(version="unsupported"), dict(builder_commit="d"*64)):
                metadata.write_text(json.dumps(dict(old, **values)))
                with self.assertRaises(ValueError):
                    store.validate(root / "dist", lock, repo, values.get("channel", "stable"), pin["packages"])
            metadata.write_text(json.dumps(initial))
            original = json.loads(metadata.read_bytes())
            params = dict(mode="auto", prev_metadata=metadata, now_utc=original["built_utc"],
                          clang_version=lock["clang_version"], toolchain_digest=lock["image_digest"])
            self.assertFalse(pgo.decide_pgo(**params)["should_pgo"])
            self.assertEqual(set(original["archives"]), {f"pgo-clang-{a}.profdata" for a in pgo.VALID_ARCHES})
            for change in (dict(hot_targets=["x265", "vmaf", "libplacebo", "ffmpeg", "mpv"]),
                           dict(hot_targets=list(pgo.REQUIRED_UPSTREAM_KEYS)),
                           dict(auto_init_flags=None),
                           dict(auto_init_flags=pgo.AUTO_INIT_FLAGS.replace("64", "128")),
                           dict(upstream_commits=dict(commits, zlib="b" * 40)),
                           dict(upstream_commits={k: v for k, v in commits.items() if k != "zlib"}),
                           dict(upstream_commits={k: v for k, v in commits.items() if k != "libjxl"})):
                metadata.write_text(json.dumps({**original, **change}))
                self.assertTrue(pgo.decide_pgo(**params)["should_pgo"])
                with self.assertRaises(ValueError):
                    ci_pgo.verify(root / "dist", lock, repo)
            metadata.write_text(json.dumps(original))
            (root / "dist/pgo-clang-x86-64.profdata").write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                ci_pgo.verify(root / "dist", lock, repo)
            with mock.patch.dict(os.environ, GITHUB_EVENT_NAME="push", PUBLISH="true", TRAIN="true"), \
                    mock.patch("profile_store.gh") as gh, self.assertRaises(ValueError):
                ci_pgo.publish(root / "dist", builder)
            gh.assert_not_called()
            rev["license"] = "nonfree"
            (folder / "revisions.json").write_text(json.dumps(rev))
            with mock.patch.dict(os.environ, STAMP="run-1"), self.assertRaisesRegex(ValueError, "training profile"):
                ci_pgo.assemble(root, root / "dist", lock, repo, builder, "stable")

    def test_zlib_provider_isolation(self):
        import zlib_provider as provider
        manifest = json.loads((REPO_ROOT / "packages/manifest.json").read_bytes())
        zlib = manifest["packages"]["zlib"]
        self.assertEqual(zlib["source_type"], "tarball")
        self.assertIn("/zlib-ng/zlib-ng/", zlib["url"])
        self.assertRegex(zlib["sha256"], r"^[a-f0-9]{64}$")
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            for rel in ("lib/libz.a", "include/zlib.h", "lib/libz-ng.a", "lib/libz.dll.a",
                        "include/zlib-ng.h", "lib/pkgconfig/zlib-ng.pc", "bin/zlib1.dll"):
                path = prefix / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                with self.assertRaises(ValueError):
                    provider.artifacts(prefix, clean=True)
                if rel in ("lib/libz.a", "include/zlib.h"):
                    provider.artifacts(prefix)
                else:
                    with self.assertRaises(ValueError):
                        provider.artifacts(prefix)
                path.unlink()

    def test_pgo_targets_match_full_manifest(self):
        import pgo_release as pgo
        import target_policy as policy
        packages = {"svt-av1", "aom", "vpx", "x265", "x264", "libjxl", "opus", "libass",
                    "libzimg", "libsoxr", "vmaf", "libplacebo", "ffmpeg", "mpv",
                    "dav1d", "freetype", "harfbuzz", "lame", "libwebp"}
        libraries = {"libavcodec", "libavfilter", "libswscale", "libswresample"}
        manifest = json.loads((REPO_ROOT / "packages/manifest.json").read_bytes())
        self.assertTrue(packages.issubset(manifest["profiles"]["full"]))
        self.assertCountEqual(pgo.REQUIRED_UPSTREAM_KEYS, packages | {"zlib"})
        self.assertCountEqual(pgo.REQUIRED_HOT_TARGETS, packages | libraries)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "stages.tsv"
            rows = [f"{name}\tstage\tref\n" for name in manifest["profiles"]["full"]]
            path.write_text("".join(rows))
            self.assertCountEqual(policy.pgo_stages(path).split(","), packages)
            path.write_text("".join(row for row in rows if not row.startswith("x264\t")))
            with self.assertRaisesRegex(ValueError, "x264"):
                policy.pgo_stages(path)

    def test_training_codec_inputs_and_publication_boundaries(self):
        import pgo_train
        with tempfile.TemporaryDirectory() as td:
            steps = pgo_train.build_training_steps(Path(td), has_vmaf=True)
        args = next(argv for label, _, argv in steps if "decode benchmark" in label)
        self.assertEqual(args.count("-i"), 4)
        self.assertEqual(len(steps), 22)
        for token in ("0:a:0", "1:a:0", "2:a:0", "libdav1d"):
            self.assertIn(token, args)
        self.assertIn("--vd=libdav1d", steps[17][2])
        for number, token in ((5,"realtime"), (19,"yuv420p"), (20,"good"), (21,"libmp3lame"), (22,"libwebp")):
            self.assertIn(token, steps[number-1][2])
        self.assertIn("pan=stereo|c0=c0|c1=0.5*c0", steps[0][2])
        for token in ("zscale=1920:1080:filter=lanczos", "transfer=smpte2084", "primaries=2020",
                      "format=yuv420p10le", "3840x2160", "hdr1080.mkv"):
            self.assertIn(token, " ".join(steps[11][2]))
        for index, bad in [(1, dict(channels=1, sample_rate="48000")), (12, dict(width=3840, height=2160))]:
            with mock.patch.object(pgo_train, "run_wine", return_value=(0, json.dumps({"streams": [bad]}))) as run:
                self.assertFalse(pgo_train.check_media(index, "wine", "probe", {}, Path(td), 20))
                self.assertTrue(run.call_args.kwargs["env"]["LLVM_PROFILE_FILE"].startswith("check-"))
        for codec in ("libx264", "libx265", "libsvtav1", "libvpx-vp9", "libaom-av1", "librav1e", "libopus"):
            self.assertTrue(any(codec in argv for _, _, argv in steps), codec)
        for codec in ("libjxl", "ffv1"):
            self.assertTrue(any(argv.index(codec) < argv.index("-i") for _, _, argv in steps if codec in argv))
            self.assertTrue(any(argv.index(codec) > argv.index("-i") for _, _, argv in steps if codec in argv))
        for expr in ("zscale=", "scale=640:", "ass=subs.ass", "gblur=", "unsharp=", "hqdn3d=",
                     "resampler=soxr", "resampler=swr", "libvmaf="):
            self.assertTrue(any(expr in arg for _, _, argv in steps for arg in argv), expr)
        self.assertFalse(any("://" in arg for _, _, argv in steps for arg in argv))
        for filename in ("verify_build.py", "Verify-WindowsBuild.ps1"):
            script = (SCRIPTS_DIR / filename).read_text(encoding="utf-8-sig")
            self.assertIn("libvpx-vp9", script)
            self.assertIn("--enable-libvpx", script)
        wf = "".join((REPO_ROOT / ".github/workflows" / name).read_text() for name in ("build.yml", "m3-channel.yml"))
        self.assertIn("inputs.force_pgo_retrain", wf)
        self.assertIn("needs.verify.result == 'success'", wf)
        self.assertIn("ci_pgo.py restore", wf)
        self.assertIn("ci-dist.sh publish", wf)
        self.assertEqual(wf.count("actions/upload-artifact@"), wf.count("retention-days: 1"))
        self.assertNotIn("--clobber", (SCRIPTS_DIR / "publish_release.py").read_text())

    def test_m3_measurement_is_paired_and_cannot_publish(self):
        wf = (REPO_ROOT / ".github/workflows/measure-pgo.yml").read_text()
        for token in ("[measure-pgo]", "branches: [ci/m2-m3]", "contents: read",
                      "role: [thin, train]", "measure_pgo.py pair", "measure_pgo.py verify",
                      "bench_codecs.py", "path: /tmp/pins/profiles", "M3_MEASURE: 'true'"):
            self.assertIn(token, wf)
        self.assertEqual(wf.count("arch: [x86-64-v3, x86-64]"), 2)
        for token in ("contents: write", "publish", "release upload", "tier:"):
            self.assertNotIn(token, wf)
        runner = (SCRIPTS_DIR / "ci-full.sh").read_text()
        for token in ("--memory-swap", "--memory ", "--require-smoke", "--pgo-dir /pins/profiles"):
            self.assertIn(token, runner)

    def test_partial_workload_counters_cannot_be_merged(self):
        import pgo_train
        # Dry run only. A successful process can still fail to write counters.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("ffmpeg.exe", "ffprobe.exe", "mpv.exe", "llvm-profdata"):
                (root / name).touch()
            patterns = []

            def no_counters(*args, env, **kwargs):
                patterns.append(env["LLVM_PROFILE_FILE"])
                return 0, ""

            with mock.patch.object(pgo_train, "SharedXvfb"), \
                    mock.patch.object(pgo_train.shutil, "which", side_effect=lambda n: "wine" if n == "wine64" else None), \
                    mock.patch.object(pgo_train, "run_wine", side_effect=no_counters), \
                    mock.patch.object(pgo_train.subprocess, "run") as process, mock.patch("builtins.print") as log:
                status = pgo_train.main(["--bin-dir", td, "--raw-dir", str(root / "raw"),
                                         "--llvm-profdata", str(root / "llvm-profdata"),
                                         "--out-profdata", str(root / "output.profdata")])
            self.assertEqual(status, 1)
            self.assertEqual(len(set(patterns)), 22)
            self.assertIn("Refusing partial profile", log.call_args.args[0])
            process.assert_not_called()

    def test_failed_release_never_prunes(self):
        import publish_release as release
        with tempfile.TemporaryDirectory() as tmp:
            for product in release.PRODUCTS:
                for name in release.product_names(product, "test"):
                    (Path(tmp) / name).write_bytes(b"partial")
            with mock.patch.object(release, "pages", side_effect=[[dict(tag_name="stable", id=1)], []]), \
                    mock.patch.object(release, "gh") as gh, self.assertRaisesRegex(ValueError, "upload mismatch"):
                release.publish(Path(tmp), "stable", "test", "f" * 64)
            self.assertEqual(gh.call_count, 1)
            self.assertEqual(gh.call_args.args[:2], ("release", "upload"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
