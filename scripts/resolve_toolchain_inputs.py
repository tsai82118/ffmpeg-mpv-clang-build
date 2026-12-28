#!/usr/bin/env python3
"""Validate toolchain workflow inputs and resolve immutable upstream commit SHAs once."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


LLVM_URL = "https://github.com/llvm/llvm-project.git"
MINGW_URL = "https://github.com/mingw-w64/mingw-w64.git"
REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
CLANG_VER_RE = re.compile(r"^[0-9]{1,3}$")
LLVM_STABLE_TAG_RE = re.compile(r"^refs/tags/llvmorg-(\d+)\.(\d+)\.(\d+)$")
LLVM_VERSION_MAJOR_RE = re.compile(r"^\s*set\(\s*LLVM_VERSION_MAJOR\s+([0-9]{1,3})\s*\)", re.MULTILINE)


class ResolveError(RuntimeError):
    """Raised when workflow inputs or upstream refs cannot be resolved safely."""


def validate_git_ref(ref: str, label: str) -> str:
    value = ref.strip()
    if (
        not value
        or "\n" in value
        or "\r" in value
        or not REF_RE.fullmatch(value)
        or value.startswith(("-", "/", "."))
        or value.endswith(("/", "."))
        or ".." in value
        or "//" in value
        or "@{" in value
        or ".lock" in value
    ):
        raise ResolveError(f"Invalid {label}: {ref!r}")
    return value


def _run_git(args: list[str], *, cwd: Path | None = None, timeout: int = 90) -> str:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ResolveError(f"git {' '.join(args[:2])} timed out after {timeout}s") from exc
    except OSError as exc:
        raise ResolveError(f"could not run git: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().replace("\r", " ").replace("\n", " ")
        raise ResolveError(f"git {' '.join(args[:2])} failed ({proc.returncode}): {detail[:300]}")
    return proc.stdout


def parse_latest_stable_llvm_tag(ls_remote_output: str) -> tuple[str, str]:
    versions: set[tuple[int, int, int]] = set()
    for line in ls_remote_output.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        match = LLVM_STABLE_TAG_RE.fullmatch(parts[1])
        if match:
            versions.add(tuple(int(part) for part in match.groups()))
    if not versions:
        raise ResolveError("No stable llvmorg-X.Y.Z tags found upstream.")
    major, minor, patch = sorted(versions)[-1]
    return str(major), f"llvmorg-{major}.{minor}.{patch}"


def parse_ls_remote_sha(ls_remote_output: str, ref: str) -> str:
    """Resolve a branch or tag ref from `git ls-remote` output, preferring peeled tag commits."""
    peeled_tag = f"refs/tags/{ref}^{{}}"
    plain_tag = f"refs/tags/{ref}"
    branch = f"refs/heads/{ref}"
    found: dict[str, str] = {}
    for line in ls_remote_output.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        sha, name = parts[0].lower(), parts[1]
        if SHA40_RE.fullmatch(sha):
            found[name] = sha
    for candidate in (peeled_tag, plain_tag, branch, ref):
        if candidate in found:
            return found[candidate]
    raise ResolveError(f"Could not resolve ref {ref!r} to a 40-character commit SHA.")


def resolve_remote_commit(url: str, ref: str, *, timeout: int = 90) -> str:
    validate_git_ref(ref, "git ref")
    if SHA40_RE.fullmatch(ref.lower()):
        return ref.lower()
    output = _run_git(
        ["ls-remote", url, f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}", ref],
        timeout=timeout,
    )
    return parse_ls_remote_sha(output, ref)


def detect_llvm_major_from_commit(url: str, commit: str, *, timeout: int = 120) -> str:
    if not SHA40_RE.fullmatch(commit):
        raise ResolveError(f"Invalid LLVM commit SHA: {commit!r}")
    with tempfile.TemporaryDirectory(prefix="resolve-llvm-ver-") as tmp:
        dest = Path(tmp) / "llvm"
        dest.mkdir(parents=True, exist_ok=True)
        _run_git(["init"], cwd=dest, timeout=timeout)
        _run_git(["remote", "add", "origin", url], cwd=dest, timeout=timeout)
        _run_git(["sparse-checkout", "init", "--cone"], cwd=dest, timeout=timeout)
        _run_git(["sparse-checkout", "set", "cmake"], cwd=dest, timeout=timeout)
        _run_git(["fetch", "--depth", "1", "--filter=blob:none", "origin", commit], cwd=dest, timeout=timeout)
        _run_git(["checkout", "--detach", "FETCH_HEAD"], cwd=dest, timeout=timeout)
        ver_file = dest / "cmake" / "Modules" / "LLVMVersion.cmake"
        if not ver_file.is_file():
            raise ResolveError("cmake/Modules/LLVMVersion.cmake missing from fetched LLVM commit.")
        match = LLVM_VERSION_MAJOR_RE.search(ver_file.read_text(encoding="utf-8", errors="replace"))
        if not match:
            raise ResolveError("Could not parse LLVM_VERSION_MAJOR from LLVMVersion.cmake.")
        return match.group(1)


def infer_clang_major_from_ref(llvm_ref: str) -> str:
    m_tag = re.match(r"^llvmorg-([0-9]{1,3})\.", llvm_ref)
    if m_tag:
        return m_tag.group(1)
    m_branch = re.fullmatch(r"release/([0-9]{1,3})\.x", llvm_ref)
    if m_branch:
        return m_branch.group(1)
    return ""


def _parse_bool(raw: str, label: str) -> bool:
    norm = raw.strip().lower()
    if norm == "true":
        return True
    if norm == "false":
        return False
    raise ResolveError(f"Invalid boolean for {label}: {raw!r} (expected 'true' or 'false')")


def _read_lock_file(lock_path: Path | None) -> dict[str, Any]:
    if lock_path is None or not lock_path.is_file():
        return {}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ResolveError(f"Could not read lockfile {lock_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ResolveError(f"Lockfile root must be a JSON object: {lock_path}")
    return data


def resolve_inputs(
    *,
    track_upstream: bool,
    repackage_only: bool,
    host_pgo: bool,
    clang_version: str = "",
    llvm_ref: str = "",
    mingw_ref: str = "master",
    lock_path: Path | None = None,
    llvm_url: str = LLVM_URL,
    mingw_url: str = MINGW_URL,
    timeout: int = 90,
) -> dict[str, str]:
    req_clang = clang_version.strip()
    req_llvm = llvm_ref.strip()
    req_mingw = mingw_ref.strip() or "master"

    if req_clang and req_clang != "latest" and not CLANG_VER_RE.fullmatch(req_clang):
        raise ResolveError(f"Invalid clang_version: {req_clang!r} (expected 1-3 digits or 'latest')")
    if req_llvm:
        validate_git_ref(req_llvm, "llvm_ref")
    validate_git_ref(req_mingw, "mingw_ref")

    if repackage_only:
        return {
            "repackage_only": "true",
            "enable_host_pgo": "false",
            "clang_ver": "",
            "llvm_ref": "",
            "llvm_commit": "",
            "mingw_ref": "",
            "mingw_commit": "",
            "rust_toolchain": "",
        }

    lock = _read_lock_file(lock_path)

    if not track_upstream:
        if not lock:
            raise ResolveError("track_upstream=false requires an existing toolchain.lock.json")
        locked_clang = str(lock.get("clang_version", "")).strip()
        locked_llvm = str(lock.get("llvm_commit", "")).strip().lower()
        locked_mingw = str(lock.get("mingw_commit", "")).strip().lower()
        locked_rust = str(lock.get("rust_toolchain", "")).strip()
        if not CLANG_VER_RE.fullmatch(locked_clang):
            raise ResolveError(f"toolchain.lock.json has invalid clang_version: {locked_clang!r}")
        if not SHA40_RE.fullmatch(locked_llvm):
            raise ResolveError(f"toolchain.lock.json has invalid llvm_commit: {locked_llvm!r}")
        if not SHA40_RE.fullmatch(locked_mingw):
            raise ResolveError(f"toolchain.lock.json has invalid mingw_commit: {locked_mingw!r}")
        if not locked_rust or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", locked_rust):
            raise ResolveError(f"toolchain.lock.json has invalid rust_toolchain: {locked_rust!r}")
        return {
            "repackage_only": "false",
            "enable_host_pgo": "true" if host_pgo else "false",
            "clang_ver": locked_clang,
            "llvm_ref": locked_llvm,
            "llvm_commit": locked_llvm,
            "mingw_ref": locked_mingw,
            "mingw_commit": locked_mingw,
            "rust_toolchain": locked_rust,
        }

    resolved_clang = ""
    resolved_llvm_ref = ""
    if req_clang == "latest":
        tags_out = _run_git(["ls-remote", "--tags", "--refs", llvm_url], timeout=timeout)
        latest_major, latest_tag = parse_latest_stable_llvm_tag(tags_out)
        resolved_clang = latest_major
        resolved_llvm_ref = req_llvm or latest_tag
    elif req_clang:
        resolved_clang = req_clang
        resolved_llvm_ref = req_llvm or f"release/{req_clang}.x"
    elif req_llvm:
        resolved_llvm_ref = req_llvm
        resolved_clang = infer_clang_major_from_ref(req_llvm)
    else:
        default_major = str(lock.get("clang_version", "")).strip()
        if default_major and not CLANG_VER_RE.fullmatch(default_major):
            raise ResolveError(f"toolchain.lock.json has invalid clang_version: {default_major!r}")
        resolved_clang = default_major or "23"
        resolved_llvm_ref = f"release/{resolved_clang}.x"

    llvm_commit = resolve_remote_commit(llvm_url, resolved_llvm_ref, timeout=timeout)
    if not resolved_clang:
        resolved_clang = detect_llvm_major_from_commit(llvm_url, llvm_commit, timeout=max(timeout, 120))
    if not CLANG_VER_RE.fullmatch(resolved_clang):
        raise ResolveError(f"Invalid resolved clang_ver: {resolved_clang!r}")

    mingw_commit = resolve_remote_commit(mingw_url, req_mingw, timeout=timeout)
    return {
        "repackage_only": "false",
        "enable_host_pgo": "true" if host_pgo else "false",
        "clang_ver": resolved_clang,
        "llvm_ref": resolved_llvm_ref,
        "llvm_commit": llvm_commit,
        "mingw_ref": req_mingw,
        "mingw_commit": mingw_commit,
        "rust_toolchain": "",
    }


def write_github_output(path: Path, values: dict[str, str]) -> None:
    lines: list[str] = []
    for key, val in values.items():
        if "\n" in val or "\r" in val:
            raise ResolveError(f"Multiline value rejected for GitHub output {key!r}")
        lines.append(f"{key}={val}\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.writelines(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--track-upstream", required=True)
    parser.add_argument("--repackage-only", required=True)
    parser.add_argument("--host-pgo", required=True)
    parser.add_argument("--clang-version", default="")
    parser.add_argument("--llvm-ref", default="")
    parser.add_argument("--mingw-ref", default="master")
    parser.add_argument("--lock", type=Path, default=None)
    parser.add_argument("--github-output", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args(argv)

    try:
        resolved = resolve_inputs(
            track_upstream=_parse_bool(args.track_upstream, "--track-upstream"),
            repackage_only=_parse_bool(args.repackage_only, "--repackage-only"),
            host_pgo=_parse_bool(args.host_pgo, "--host-pgo"),
            clang_version=args.clang_version,
            llvm_ref=args.llvm_ref,
            mingw_ref=args.mingw_ref,
            lock_path=args.lock,
            timeout=args.timeout,
        )
        if args.github_output is not None:
            write_github_output(args.github_output, resolved)
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(resolved, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(json.dumps(resolved, sort_keys=True))
        return 0
    except ResolveError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
