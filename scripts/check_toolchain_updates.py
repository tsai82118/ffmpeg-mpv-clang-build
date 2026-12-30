#!/usr/bin/env python3
"""Check high-signal upstream toolchain changes without GitHub API calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable


REPO_SLUG = "tsai82118/ffmpeg-mpv-clang-build"
LLVM_URL = "https://github.com/llvm/llvm-project.git"
RUST_URL = "https://github.com/rust-lang/rust.git"
MINGW_URL = "https://github.com/mingw-w64/mingw-w64.git"
CARGO_C_URL = "https://github.com/lu-zero/cargo-c.git"
SCCACHE_URL = "https://github.com/mozilla/sccache.git"

LLVM_TAG_RE = re.compile(r"^refs/tags/llvmorg-(\d+)\.(\d+)\.(\d+)$")
RUST_TAG_RE = re.compile(r"^refs/tags/(\d+)\.(\d+)\.(\d+)$")
V_TAG_RE = re.compile(r"^refs/tags/v(\d+)\.(\d+)\.(\d+)$")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class VerificationError(RuntimeError):
    """An upstream query or required lockfile value could not be verified."""


def run_git(args: list[str], *, cwd: Path | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VerificationError(f"git {' '.join(args[:2])} timed out after {timeout}s") from exc
    except OSError as exc:
        raise VerificationError(f"could not run git: {exc}") from exc


def git_output(args: list[str], *, cwd: Path | None = None, timeout: int = 60) -> str:
    result = run_git(args, cwd=cwd, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().replace("\r", " ").replace("\n", " ")
        if len(detail) > 400:
            detail = detail[:397] + "..."
        raise VerificationError(f"git {' '.join(args[:2])} failed ({result.returncode}): {detail or 'no details'}")
    return result.stdout


def parse_versions(output: str, tag_pattern: re.Pattern[str], *, prefix: str = "") -> list[tuple[int, int, int]]:
    versions: set[tuple[int, int, int]] = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        match = tag_pattern.fullmatch(fields[1])
        if match:
            versions.add(tuple(int(part) for part in match.groups()))
    if not versions:
        raise VerificationError(f"no stable tags matched the required pattern for {prefix or 'upstream'}")
    return sorted(versions)


def version_text(version: tuple[int, int, int], *, prefix: str = "") -> str:
    return prefix + ".".join(str(part) for part in version)


def parse_version(value: Any, field: str, *, allow_v: bool = False) -> tuple[int, int, int]:
    raw = str(value or "")
    if allow_v and raw.startswith("v"):
        raw = raw[1:]
    match = VERSION_RE.fullmatch(raw)
    if not match:
        raise VerificationError(f"toolchain.lock.json has invalid {field}: {value!r}")
    return tuple(int(part) for part in match.groups())


def latest_remote_version(
    url: str,
    tag_pattern: re.Pattern[str],
    *,
    prefix: str = "",
    timeout: int = 60,
) -> str:
    output = git_output(["ls-remote", "--tags", "--refs", url], timeout=timeout)
    latest = parse_versions(output, tag_pattern, prefix=prefix)[-1]
    return version_text(latest, prefix=prefix)


def latest_tracking_versions(*, timeout: int = 60) -> dict[str, str]:
    """Return the stable release-tag fields stored in toolchain.lock.json."""
    return {
        "rust_release_version": latest_remote_version(RUST_URL, RUST_TAG_RE, timeout=timeout),
        "mingw_version": latest_remote_version(MINGW_URL, V_TAG_RE, prefix="v", timeout=timeout),
        "cargo_c_version": latest_remote_version(CARGO_C_URL, V_TAG_RE, prefix="v", timeout=timeout),
        "sccache_version": latest_remote_version(SCCACHE_URL, V_TAG_RE, prefix="v", timeout=timeout),
    }


def definition_sha256(repo_root: Path, commit: str = "") -> str:
    """Hash the build inputs, optionally at the exact revision that produced a release."""
    files = ("docker/Dockerfile.toolchain", "scripts/build-toolchain.sh",
             "scripts/host_bolt.py", "scripts/ci-host-bolt.sh")
    if commit and not SHA_RE.fullmatch(commit):
        raise VerificationError("expected a full builder commit")
    try:
        payload = b"\n".join(
            subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=repo_root)
            if commit else (repo_root / path).read_bytes() for path in files
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise VerificationError(f"could not read toolchain definition files: {exc}") from exc
    return hashlib.sha256(payload).hexdigest()


def _lock_clang_version(lock: dict[str, Any]) -> tuple[int, int, int]:
    version = parse_version(lock.get("clang_full_version"), "clang_full_version")
    major = str(lock.get("clang_version", ""))
    if not re.fullmatch(r"\d{1,3}", major) or int(major) != version[0]:
        raise VerificationError("toolchain.lock.json clang_version does not match clang_full_version")
    return version


def check_llvm(lock: dict[str, Any], *, timeout: int = 60) -> list[dict[str, str]]:
    locked = _lock_clang_version(lock)
    versions = parse_versions(
        git_output(["ls-remote", "--tags", "--refs", LLVM_URL], timeout=timeout),
        LLVM_TAG_RE,
        prefix="llvmorg-",
    )
    current_major_versions = [version for version in versions if version[0] == locked[0]]
    if not current_major_versions:
        raise VerificationError(f"LLVM upstream has no stable llvmorg tags for locked major {locked[0]}")
    updates: list[dict[str, str]] = []
    latest_current_major = current_major_versions[-1]
    if latest_current_major > locked:
        latest = version_text(latest_current_major)
        updates.append({
            "component": "LLVM/Clang current major",
            "severity": "CRITICAL/RELEASE",
            "current": version_text(locked),
            "latest": latest,
            "details": "A newer stable release is available within the locked Clang major.",
        })
    latest_overall = versions[-1]
    if latest_overall[0] > locked[0]:
        updates.append({
            "component": "LLVM/Clang major",
            "severity": "MAJOR",
            "current": version_text(locked),
            "latest": version_text(latest_overall),
            "details": "A newer stable LLVM/Clang major is available.",
        })
    return updates


def check_rust(lock: dict[str, Any], *, timeout: int = 60) -> list[dict[str, str]]:
    current = parse_version(lock.get("rust_release_version"), "rust_release_version")
    latest = parse_versions(git_output(["ls-remote", "--tags", "--refs", RUST_URL], timeout=timeout), RUST_TAG_RE)[-1]
    if latest <= current:
        return []
    severity = "CRITICAL/SECURITY" if latest[:2] == current[:2] and latest[2] > current[2] else "MAJOR/MINOR"
    return [{
        "component": "Rust stable",
        "severity": severity,
        "current": version_text(current),
        "latest": version_text(latest),
        "details": "A newer stable Rust release tag is available.",
    }]


def check_versioned_release(
    lock: dict[str, Any],
    *,
    field: str,
    component: str,
    url: str,
    timeout: int = 60,
) -> list[dict[str, str]]:
    current = parse_version(lock.get(field), field, allow_v=True)
    latest = parse_versions(git_output(["ls-remote", "--tags", "--refs", url], timeout=timeout), V_TAG_RE, prefix="v")[-1]
    if latest <= current:
        return []
    return [{
        "component": component,
        "severity": "RELEASE",
        "current": version_text(current, prefix="v"),
        "latest": version_text(latest, prefix="v"),
        "details": "A newer stable upstream release tag is available.",
    }]


def check_definition_drift(lock: dict[str, Any], repo_root: Path) -> list[dict[str, str]]:
    locked_hash = str(lock.get("definition_sha256", ""))
    if not locked_hash:
        return []
    current_hash = definition_sha256(repo_root)
    if locked_hash == current_hash:
        return []
    return [{
        "component": "Toolchain build definition",
        "severity": "BUILD-DEF-CHANGED",
        "current": locked_hash,
        "latest": current_hash,
        "details": "Dockerfile.toolchain or scripts/build-toolchain.sh differs from the definition recorded in the lockfile.",
    }]


def _markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def build_report(
    updates: Iterable[dict[str, str]],
    errors: Iterable[str],
    *,
    repo_slug: str = REPO_SLUG,
) -> dict[str, Any]:
    ordered_updates = sorted(
        (dict(update) for update in updates),
        key=lambda item: (item.get("component", ""), item.get("severity", ""), item.get("latest", "")),
    )
    ordered_errors = list(errors)
    fingerprint_rows = sorted(
        (item.get("component", ""), item.get("severity", ""), item.get("latest", ""))
        for item in ordered_updates
    )
    fingerprint_data = json.dumps(fingerprint_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fingerprint = hashlib.sha256(fingerprint_data).hexdigest()
    rows = [
        "| Component | Severity | Current | Latest | Details |",
        "| --- | --- | --- | --- | --- |",
    ]
    if ordered_updates:
        for item in ordered_updates:
            rows.append("| " + " | ".join(_markdown_cell(str(item.get(key, ""))) for key in ("component", "severity", "current", "latest", "details")) + " |")
    else:
        rows.append("| — | — | — | — | No tracked updates detected. |")
    powershell = (
        f"gh workflow run toolchain.yml --repo {repo_slug} --ref main `\n"
        "  -f track_upstream=true `\n"
        "  -f repackage_only=false `\n"
        "  -f no_cache=true"
    )
    bash = (
        f"gh workflow run toolchain.yml --repo {repo_slug} --ref main \\\n"
        "  -f track_upstream=true \\\n"
        "  -f repackage_only=false \\\n"
        "  -f no_cache=true"
    )
    error_section = ""
    if ordered_errors:
        error_section = "\n\n### Verification errors\n" + "\n".join(f"- {error}" for error in ordered_errors)
    markdown_body = (
        "## Toolchain update check\n\n"
        + "Major, critical, and tracked release updates detected." if ordered_updates else "## Toolchain update check\n\nNo tracked updates were detected."
    )
    markdown_body += "\n\n" + "\n".join(rows)
    markdown_body += f"\n\n<!-- toolchain-watch-fingerprint: {fingerprint} -->"
    markdown_body += "\n\n### Manual activation\n\nPowerShell:\n\n```powershell\n" + powershell + "\n```"
    markdown_body += "\n\nBash:\n\n```bash\n" + bash + "\n```"
    markdown_body += error_section
    return {
        "has_updates": bool(ordered_updates),
        "verification_complete": not ordered_errors,
        "errors": ordered_errors,
        "fingerprint": fingerprint,
        "updates": ordered_updates,
        "markdown_body": markdown_body,
    }


def _run_component(name: str, function: Any, updates: list[dict[str, str]], errors: list[str]) -> None:
    try:
        updates.extend(function())
    except (VerificationError, OSError, ValueError, KeyError) as exc:
        errors.append(f"{name}: {exc}")


def check_all(lock: dict[str, Any], repo_root: Path, *, timeout: int = 60) -> tuple[list[dict[str, str]], list[str]]:
    updates: list[dict[str, str]] = []
    errors: list[str] = []
    checks: list[tuple[str, Any]] = [
        ("LLVM/Clang", lambda: check_llvm(lock, timeout=timeout)),
        ("Rust", lambda: check_rust(lock, timeout=timeout)),
        ("MinGW-w64", lambda: check_versioned_release(lock, field="mingw_version", component="MinGW-w64", url=MINGW_URL, timeout=timeout)),
        ("cargo-c", lambda: check_versioned_release(lock, field="cargo_c_version", component="cargo-c", url=CARGO_C_URL, timeout=timeout)),
    ]
    if lock.get("sccache_version"):
        checks.append(("sccache", lambda: check_versioned_release(lock, field="sccache_version", component="sccache", url=SCCACHE_URL, timeout=timeout)))
    checks.append(("Build definition", lambda: check_definition_drift(lock, repo_root)))
    for name, function in checks:
        _run_component(name, function, updates, errors)
    return updates, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path, help="toolchain.lock.json path")
    parser.add_argument("--repo-root", required=True, type=Path, help="repository root containing toolchain definitions")
    parser.add_argument("--repo-slug", required=True, help="GitHub owner/repository used in manual activation commands")
    parser.add_argument("--json-out", required=True, type=Path, help="write the structured report here")
    parser.add_argument("--timeout", type=int, default=60, help="timeout in seconds for each git query")
    args = parser.parse_args(argv)

    errors: list[str] = []
    updates: list[dict[str, str]] = []
    lock: dict[str, Any] = {}
    if not SLUG_RE.fullmatch(args.repo_slug):
        errors.append("repo-slug must contain exactly an owner/repository name")
    try:
        loaded = json.loads(args.lock.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise VerificationError("lockfile root must be a JSON object")
        lock = loaded
        checked_updates, checked_errors = check_all(lock, args.repo_root.resolve(), timeout=args.timeout)
        updates.extend(checked_updates)
        errors.extend(checked_errors)
    except (OSError, json.JSONDecodeError, VerificationError) as exc:
        errors.append(f"toolchain.lock.json: {exc}")

    report = build_report(updates, errors, repo_slug=args.repo_slug if SLUG_RE.fullmatch(args.repo_slug) else REPO_SLUG)
    try:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        with args.json_out.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print(f"ERROR: could not write JSON report: {exc}", file=sys.stderr)
        return 2
    if not report["verification_complete"]:
        print("ERROR: toolchain update verification is incomplete: " + "; ".join(report["errors"]), file=sys.stderr)
        return 1
    print(f"Toolchain update verification complete; has_updates={str(report['has_updates']).lower()}; fingerprint={report['fingerprint']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
