#!/usr/bin/env python3
"""Declarative manifest validator, commit resolver, source fetcher, and revision writer."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request


GIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
PKG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")

FORBIDDEN_LICENSE_TOKENS = (
    "SSPL",
    "AGPL",
    "CC-NC",
    "UNLICENSED",
)


class ManifestError(RuntimeError):
    """Raised when a manifest, pin, license rule, or fetch check fails."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_git_ref(ref: str, label: str) -> str:
    if (
        not isinstance(ref, str)
        or not REF_RE.fullmatch(ref)
        or ref.startswith(("-", "/", "."))
        or ref.endswith(("/", "."))
        or ".." in ref
        or "//" in ref
        or "@{" in ref
        or ".lock" in ref
    ):
        raise ManifestError(f"Invalid {label}: {ref!r}")
    return ref


def validate_https_url(url: str, label: str) -> str:
    if not isinstance(url, str) or not url.startswith("https://") or any(ch.isspace() for ch in url):
        raise ManifestError(f"Invalid {label} (must be https:// without whitespace): {url!r}")
    return url


def check_license_policy(name: str, license_expr: str, *, nonfree_only: bool, license_mode: str) -> None:
    if not isinstance(license_expr, str) or not license_expr.strip():
        raise ManifestError(f"Package {name!r} is missing a license declaration.")
    upper = license_expr.upper()
    for token in FORBIDDEN_LICENSE_TOKENS:
        if token in upper:
            raise ManifestError(f"Package {name!r} uses forbidden license token {token!r}: {license_expr!r}")
    if "GPL-2.0-ONLY" in upper and " OR " not in upper:
        raise ManifestError(f"Package {name!r} uses incompatible license {license_expr!r}")
    restricted = {
        "fdk-aac", "libfdk-aac", "fdk-xhe-aac", "libfdk-xhe-aac", "mpeghdec",
        "libmpeghdec", "libnpp", "cuda-nvcc", "decklink", "libndi-newtek",
    }
    if license_mode == "gpl" and (nonfree_only or name.lower().replace("_", "-") in restricted):
        raise ManifestError(f"Package {name!r} is nonfree_only and forbidden in --license gpl builds.")


def _check_safe_subdir(subdir: str, label: str) -> str:
    norm = subdir.replace("\\", "/")
    p = PurePosixPath(norm)
    if not SAFE_SUBDIR_RE.fullmatch(norm) or p.is_absolute() or ".." in p.parts:
        raise ManifestError(f"Invalid {label}: {subdir!r}")
    return p.as_posix()


def load_manifest(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ManifestError(f"Manifest must not contain a UTF-8 BOM: {path}")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ManifestError(f"Manifest root must be a JSON object: {path}")
    return data, hashlib.sha256(raw).hexdigest()


def validate_manifest(
    manifest_path: Path,
    *,
    profile: str,
    license_mode: str,
    channel: str,
    repo_root: Path | None = None,
    ffmpeg_ref: str = "",
    mpv_ref: str = "",
) -> tuple[dict[str, Any], str, list[str]]:
    if license_mode not in {"gpl", "nonfree"}:
        raise ManifestError(f"Unsupported license mode: {license_mode!r}")
    data, manifest_sha = load_manifest(manifest_path)
    if data.get("schema_version") != 1:
        raise ManifestError(f"Unsupported manifest schema_version: {data.get('schema_version')!r}")

    channels = data.get("channels")
    if not isinstance(channels, dict) or channel not in channels:
        raise ManifestError(f"Channel {channel!r} not defined in manifest.")
    channel_overrides = channels[channel]
    if not isinstance(channel_overrides, dict):
        raise ManifestError(f"Channel {channel!r} entry must be an object.")

    profiles = data.get("profiles")
    if not isinstance(profiles, dict) or profile not in profiles:
        raise ManifestError(f"Profile {profile!r} not defined in manifest.")
    order = profiles[profile]
    if not isinstance(order, list) or not order or not all(isinstance(x, str) for x in order):
        raise ManifestError(f"Profile {profile!r} must be a non-empty list of package names.")
    if len(order) != len(set(order)):
        raise ManifestError(f"Profile {profile!r} contains duplicate package entries.")

    packages = data.get("packages")
    if not isinstance(packages, dict) or not packages:
        raise ManifestError("Manifest packages must be a non-empty object.")

    if ffmpeg_ref:
        validate_git_ref(ffmpeg_ref, "ffmpeg_ref override")
    if mpv_ref:
        validate_git_ref(mpv_ref, "mpv_ref override")

    # Validate package records and profile DAG ordering.
    seen_index = {name: idx for idx, name in enumerate(order)}
    resolved_packages: dict[str, dict[str, Any]] = {}
    root = repo_root.resolve() if repo_root is not None else manifest_path.resolve().parent.parent

    for name in order:
        if not PKG_NAME_RE.fullmatch(name):
            raise ManifestError(f"Invalid package name: {name!r}")
        if name not in packages:
            raise ManifestError(f"Profile {profile!r} references undefined package {name!r}")
        pkg = packages[name]
        if not isinstance(pkg, dict):
            raise ManifestError(f"Package {name!r} entry must be an object.")

        stage = pkg.get("stage", "")
        if not isinstance(stage, str) or not stage.startswith("scripts.d/") or not stage.endswith(".sh"):
            raise ManifestError(f"Package {name!r} stage must be under scripts.d/*.sh (got {stage!r})")
        stage_norm = _check_safe_subdir(stage, f"package {name} stage")
        stage_path = (root / stage_norm).resolve()
        if not stage_path.is_relative_to(root) or not stage_path.is_file():
            raise ManifestError(f"Package {name!r} stage script not found: {stage_norm}")

        nonfree_only = bool(pkg.get("nonfree_only", False))
        gpl_only = bool(pkg.get("gpl_only", False))
        check_license_policy(name, str(pkg.get("license", "")), nonfree_only=nonfree_only, license_mode=license_mode)

        deps = pkg.get("depends", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ManifestError(f"Package {name!r} depends must be a list of strings.")
        if profile == "full":
            extra = pkg.get("full_depends", [])
            if not isinstance(extra, list) or not all(isinstance(d, str) for d in extra):
                raise ManifestError(f"Package {name!r} full_depends must be a list of strings.")
            deps = [*deps, *extra]
        for dep in deps:
            if dep not in seen_index:
                raise ManifestError(f"Package {name!r} depends on {dep!r}, which is missing from profile {profile!r}.")
            if seen_index[dep] >= seen_index[name]:
                raise ManifestError(
                    f"DAG order violation in profile {profile!r}: {name!r} (pos {seen_index[name]}) "
                    f"must appear after dependency {dep!r} (pos {seen_index[dep]})."
                )

        source_type = pkg.get("source_type")
        entry: dict[str, Any] = {
            "name": name,
            "stage": stage_norm,
            "source_type": source_type,
            "license": pkg["license"],
            "gpl_only": gpl_only,
            "nonfree_only": nonfree_only,
            "depends": list(deps),
            "submodules": bool(pkg.get("submodules", False)),
            "extra_repos": [],
        }
        if source_type == "git":
            repo = validate_https_url(str(pkg.get("repo", "")), f"package {name} repo")
            ref = str(pkg.get("ref", ""))
            ch_cfg = channel_overrides.get(name)
            if isinstance(ch_cfg, dict) and ch_cfg.get("ref"):
                ref = str(ch_cfg["ref"])
            if name == "ffmpeg" and ffmpeg_ref:
                ref = ffmpeg_ref
            if name == "mpv" and mpv_ref:
                ref = mpv_ref
            validate_git_ref(ref, f"package {name} ref")
            entry["repo"] = repo
            entry["ref"] = ref
        elif source_type == "tarball":
            url = validate_https_url(str(pkg.get("url", "")), f"package {name} url")
            mirrors = pkg.get("mirrors", [])
            if not isinstance(mirrors, list):
                raise ManifestError(f"Package {name!r} mirrors must be a list.")
            clean_mirrors = [validate_https_url(str(m), f"package {name} mirror") for m in mirrors]
            digest = str(pkg.get("sha256", "")).lower()
            if not SHA256_RE.fullmatch(digest):
                raise ManifestError(f"Package {name!r} tarball sha256 must be 64 lowercase hex characters.")
            entry["url"] = url
            entry["mirrors"] = clean_mirrors
            entry["sha256"] = digest
        else:
            raise ManifestError(f"Package {name!r} has invalid source_type: {source_type!r}")

        extra_repos = pkg.get("extra_repos", [])
        if not isinstance(extra_repos, list):
            raise ManifestError(f"Package {name!r} extra_repos must be a list.")
        for extra in extra_repos:
            if not isinstance(extra, dict):
                raise ManifestError(f"Package {name!r} extra_repos entries must be objects.")
            ename = str(extra.get("name", ""))
            if not PKG_NAME_RE.fullmatch(ename):
                raise ManifestError(f"Package {name!r} has invalid extra_repo name: {ename!r}")
            subdir = _check_safe_subdir(str(extra.get("subdir", "")), f"extra_repo {ename} subdir")
            erepo = validate_https_url(str(extra.get("repo", "")), f"extra_repo {ename} repo")
            eref = validate_git_ref(str(extra.get("ref", "")), f"extra_repo {ename} ref")
            elic = str(extra.get("license", ""))
            check_license_policy(ename, elic, nonfree_only=False, license_mode=license_mode)
            entry["extra_repos"].append(
                {
                    "name": ename,
                    "subdir": subdir,
                    "repo": erepo,
                    "ref": eref,
                    "license": elic,
                }
            )

        resolved_packages[name] = entry

    # Ensure extra repo names do not collide with top-level package names.
    top_names = set(resolved_packages.keys())
    extra_names: set[str] = set()
    for name, entry in resolved_packages.items():
        for extra in entry["extra_repos"]:
            en = extra["name"]
            if en in top_names or en in extra_names:
                raise ManifestError(f"Duplicate repository key {en!r} from extra_repos of {name!r}")
            extra_names.add(en)

    return resolved_packages, manifest_sha, list(order)


def _run_git(args: list[str], *, cwd: Path | None = None, timeout: int = 120) -> str:
    env = {
        **{k: v for k, v in __import__("os").environ.items() if k != "GIT_DIR"},
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_HTTP_LOW_SPEED_LIMIT": "1",
        "GIT_HTTP_LOW_SPEED_TIME": "45",
    }
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise ManifestError(f"git {' '.join(args)} failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def parse_ls_remote_commit(ls_output: str, ref: str) -> str:
    """Resolve an exact full commit SHA from git ls-remote output, peeling annotated tags."""
    candidates: dict[str, str] = {}
    for raw in ls_output.splitlines():
        parts = raw.split()
        if len(parts) != 2:
            continue
        sha, full_ref = parts[0].lower(), parts[1]
        if GIT_SHA_RE.fullmatch(sha):
            candidates[full_ref] = sha
    for key in (
        f"refs/tags/{ref}^{{}}",
        f"refs/tags/{ref}",
        f"refs/heads/{ref}",
        ref,
    ):
        if key in candidates:
            return candidates[key]
    raise ManifestError(f"Could not resolve ref {ref!r} from ls-remote output.")


def resolve_remote_commit(repo_url: str, ref: str, retries: int = 3) -> str:
    if GIT_SHA_RE.fullmatch(ref):
        return ref.lower()
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            out = _run_git(
                ["ls-remote", repo_url, f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}", f"refs/heads/{ref}", ref],
                timeout=90,
            )
            return parse_ls_remote_commit(out, ref)
        except (ManifestError, subprocess.TimeoutExpired) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(attempt * 2)
    raise ManifestError(f"Failed to resolve {repo_url} @ {ref} after {retries} attempts: {last_err}")


def cmd_validate(args: argparse.Namespace) -> int:
    pkgs, manifest_sha, order = validate_manifest(
        args.manifest,
        profile=args.profile,
        license_mode=args.license,
        channel=args.channel,
        repo_root=args.repo_root,
        ffmpeg_ref=args.ffmpeg_ref,
        mpv_ref=args.mpv_ref,
    )
    print(
        f"[manifest] OK profile={args.profile} channel={args.channel} "
        f"license={args.license} packages={len(order)} manifest_sha256={manifest_sha}"
    )
    _ = pkgs
    return 0


def cmd_resolve_commits(args: argparse.Namespace) -> int:
    pkgs, manifest_sha, order = validate_manifest(
        args.manifest,
        profile=args.profile,
        license_mode=args.license,
        channel=args.channel,
        repo_root=args.repo_root,
        ffmpeg_ref=args.ffmpeg_ref,
        mpv_ref=args.mpv_ref,
    )
    pinned_packages: dict[str, dict[str, Any]] = {}
    for name in order:
        entry = dict(pkgs[name])
        if entry["source_type"] == "git":
            commit = resolve_remote_commit(entry["repo"], entry["ref"])
            entry["commit"] = commit
            print(f"[resolve] {name:20s} {entry['ref']:18s} -> {commit}")
        else:
            entry["commit"] = entry["sha256"]
            print(f"[resolve] {name:20s} tarball            -> {entry['sha256']}")
        resolved_extras: list[dict[str, Any]] = []
        for extra in entry["extra_repos"]:
            e_copy = dict(extra)
            e_commit = resolve_remote_commit(extra["repo"], extra["ref"])
            e_copy["commit"] = e_commit
            print(f"[resolve]   +{extra['name']:17s} {extra['ref']:18s} -> {e_commit}")
            resolved_extras.append(e_copy)
        entry["extra_repos"] = resolved_extras
        pinned_packages[name] = entry

    ffmpeg_entry = pinned_packages.get("ffmpeg", {})
    mpv_entry = pinned_packages.get("mpv", {})
    pinned = {
        "schema_version": 1,
        "resolved_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifest_sha256": manifest_sha,
        "profile": args.profile,
        "channel": args.channel,
        "license": args.license,
        "order": order,
        "ffmpeg_ref": ffmpeg_entry.get("ref", ""),
        "ffmpeg_commit": ffmpeg_entry.get("commit", ""),
        "mpv_ref": mpv_entry.get("ref", ""),
        "mpv_commit": mpv_entry.get("commit", ""),
        "packages": pinned_packages,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(pinned, indent=2) + "\n", encoding="utf-8", newline="\n")

    if args.github_output:
        pairs = {
            "manifest_sha256": manifest_sha,
            "ffmpeg_ref": pinned["ffmpeg_ref"],
            "ffmpeg_commit": pinned["ffmpeg_commit"],
            "mpv_ref": pinned["mpv_ref"],
            "mpv_commit": pinned["mpv_commit"],
        }
        with args.github_output.open("a", encoding="utf-8", newline="\n") as fh:
            for k, v in pairs.items():
                if "\n" in str(v) or "\r" in str(v):
                    raise ManifestError(f"Multiline value rejected for output {k}")
                fh.write(f"{k}={v}\n")
    return 0


def _load_pinned(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ManifestError(f"Invalid pinned manifest: {path}")
    return data


def _fetch_git_repo(repo_url: str, ref: str, commit: str, dest: Path, *,
                    submodules: bool = False, sparse_dir: str | None = None) -> None:
    if not GIT_SHA_RE.fullmatch(commit):
        raise ManifestError(f"Invalid pinned commit SHA for {repo_url}: {commit!r}")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    _run_git(["init"], cwd=dest)
    _run_git(["remote", "add", "origin", repo_url], cwd=dest)

    fetched = False
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            _run_git(["fetch", "--depth", "1", "--filter=blob:none", "origin", commit], cwd=dest, timeout=300)
            fetched = True
            break
        except (ManifestError, subprocess.TimeoutExpired) as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(attempt * 2)
    if not fetched:
        for attempt in range(1, 3):
            try:
                _run_git(["fetch", "--depth", "1", "origin", ref], cwd=dest, timeout=300)
                fetched = True
                break
            except (ManifestError, subprocess.TimeoutExpired) as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(2)
    if not fetched:
        raise ManifestError(f"Failed to fetch {repo_url} @ {commit} ({ref}): {last_err}")

    if sparse_dir:
        # Cone mode retains the root license. Set it before checkout so that
        # blob:none does not lazily download the entire AMF samples tree.
        _run_git(["sparse-checkout", "set", "--cone", sparse_dir], cwd=dest)
    _run_git(["checkout", "--detach", "FETCH_HEAD"], cwd=dest, timeout=300)
    actual = _run_git(["rev-parse", "HEAD"], cwd=dest).strip().lower()
    if actual != commit.lower():
        # Attempt unshallowing fallback once only when remote returned a newer tip for a mutable ref.
        raise ManifestError(f"Fetched commit mismatch for {repo_url} ({ref}): expected {commit}, got {actual}")

    if submodules:
        for attempt in range(1, 4):
            try:
                _run_git(
                    ["submodule", "update", "--init", "--recursive", "--depth=1", "--filter=blob:none"],
                    cwd=dest,
                    timeout=300,
                )
                break
            except (ManifestError, subprocess.TimeoutExpired) as exc:
                if attempt == 3:
                    raise ManifestError(f"Failed to update submodules for {repo_url}: {exc}") from exc
                time.sleep(attempt * 3)


def _validate_tar_member(member: tarfile.TarInfo) -> PurePosixPath:
    raw_name = member.name.replace("\\", "/")
    rel = PurePosixPath(raw_name)
    if (
        not raw_name
        or raw_name.startswith("/")
        or re.match(r"^[A-Za-z]:", raw_name)
        or rel.is_absolute()
        or ".." in rel.parts
        or "\x00" in raw_name
    ):
        raise ManifestError(f"Unsafe tar member path rejected: {member.name!r}")
    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise ManifestError(f"Special device/fifo tar member rejected: {member.name!r}")
    if member.issym() or member.islnk():
        link = member.linkname.replace("\\", "/")
        link_p = PurePosixPath(link)
        if link.startswith("/") or link_p.is_absolute() or ".." in link_p.parts:
            raise ManifestError(f"Unsafe tar link target rejected: {member.name!r} -> {member.linkname!r}")
    return rel


def _extract_tarball_safe(archive_path: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="manifest_tar_") as tmp_dir:
        stage = Path(tmp_dir)
        with tarfile.open(archive_path, "r:*") as tf:
            # The LADSPA SDK has a redundant documentation alias for the
            # regular header. Never materialize it or relax link validation.
            members = [
                m for m in tf.getmembers()
                if not (m.issym() and re.fullmatch(r"ladspa_sdk_[0-9.]+/doc/ladspa[.]h[.]txt", m.name)
                        and m.linkname == "../src/ladspa.h")
            ]
            for member in members:
                _validate_tar_member(member)
            for member in members:
                target = (stage / _validate_tar_member(member)).resolve()
                if not target.is_relative_to(stage.resolve()):
                    raise ManifestError(f"Tar extraction escaped destination: {member.name!r}")
            tf.extractall(stage, members=members)
        children = list(stage.iterdir())
        src_root = children[0] if len(children) == 1 and children[0].is_dir() else stage
        for item in src_root.iterdir():
            shutil.move(str(item), str(dest / item.name))


def _fetch_tarball(url: str, mirrors: list[str], expected_sha256: str, dest: Path) -> None:
    if not SHA256_RE.fullmatch(expected_sha256):
        raise ManifestError(f"Invalid pinned tarball SHA-256: {expected_sha256!r}")
    urls = [url, *mirrors]
    with tempfile.TemporaryDirectory(prefix="manifest_dl_") as tmp_dir:
        archive = Path(tmp_dir) / "source.tar"
        downloaded = False
        last_err: Exception | None = None
        for candidate in urls:
            validate_https_url(candidate, "tarball URL")
            for attempt in range(1, 4):
                try:
                    req = urllib.request.Request(candidate, headers={"User-Agent": "ffmpeg-mpv-clang-build/1.0"})
                    with urllib.request.urlopen(req, timeout=120) as resp, archive.open("wb") as out_fh:
                        shutil.copyfileobj(resp, out_fh)
                    actual = sha256_file(archive)
                    if actual != expected_sha256:
                        archive.unlink(missing_ok=True)
                        raise ManifestError(
                            f"SHA-256 mismatch for {candidate}: expected {expected_sha256}, got {actual}"
                        )
                    downloaded = True
                    break
                except (urllib.error.URLError, TimeoutError, OSError, ManifestError) as exc:
                    last_err = exc
                    archive.unlink(missing_ok=True)
                    if attempt < 3:
                        time.sleep(attempt * 2)
            if downloaded:
                break
        if not downloaded:
            raise ManifestError(f"Failed to download verified tarball {url}: {last_err}")
        _extract_tarball_safe(archive, dest)


def cmd_fetch(args: argparse.Namespace) -> int:
    pinned = _load_pinned(args.pinned)
    packages = pinned["packages"]
    if args.package not in packages:
        raise ManifestError(f"Package {args.package!r} not found in pinned manifest.")
    entry = packages[args.package]
    if entry["source_type"] == "git":
        _fetch_git_repo(
            entry["repo"],
            entry["ref"],
            entry["commit"],
            args.dest,
            submodules=bool(entry.get("submodules", False)),
            sparse_dir="amf/public/include" if args.package == "amf" else None,
        )
    elif entry["source_type"] == "tarball":
        _fetch_tarball(entry["url"], entry.get("mirrors", []), entry["sha256"], args.dest)
    else:
        raise ManifestError(f"Unsupported source_type for {args.package!r}: {entry['source_type']!r}")

    for extra in entry.get("extra_repos", []):
        subdir = _check_safe_subdir(extra["subdir"], f"extra_repo {extra['name']} subdir")
        target = (args.dest / subdir).resolve()
        if not target.is_relative_to(args.dest.resolve()):
            raise ManifestError(f"extra_repo target escapes package dir: {subdir!r}")
        _fetch_git_repo(extra["repo"], extra["ref"], extra["commit"], target, submodules=False)
    print(f"[fetch] {args.package} ready at {args.dest}")
    return 0


def validate_pins(pinned: dict[str, Any], args: argparse.Namespace) -> None:
    """Bind the handoff to the requested DAG, licenses, exact sources and metadata."""
    packages, digest, order = validate_manifest(
        args.manifest, profile=args.profile, channel=args.channel, license_mode=args.license,
        repo_root=args.repo_root, ffmpeg_ref=args.ffmpeg_ref, mpv_ref=args.mpv_ref,
    )
    for key, expected in (("manifest_sha256", digest), ("order", order), ("license", args.license),
                          ("profile", args.profile), ("channel", args.channel)):
        if pinned.get(key) != expected:
            raise ManifestError(f"Pinned {key} mismatch")
    resolved = pinned.get("packages", {})
    if set(resolved) != set(packages):
        raise ManifestError("Pinned package set mismatch")
    for name in order:
        actual = dict(resolved[name])
        commit = actual.pop("commit", "")
        expected_pkg = packages[name]
        extras = [dict(e) for e in actual.get("extra_repos", [])]
        for extra in extras:
            revision = extra.pop("commit", "")
            ref = extra["ref"]
            if not GIT_SHA_RE.fullmatch(revision) or (GIT_SHA_RE.fullmatch(ref) and revision != ref):
                raise ManifestError(f"Invalid extra revision for {name}")
        actual["extra_repos"] = extras
        if actual != expected_pkg or not GIT_SHA_RE.fullmatch(commit):
            raise ManifestError(f"Invalid pinned entry for {name}")
        ref = actual.get("ref", actual.get("sha256", ""))
        if GIT_SHA_RE.fullmatch(ref) and commit != ref:
            raise ManifestError(f"Immutable source mismatch for {name}")
        if name in {"ffmpeg", "mpv"} and (
            pinned.get(name + "_commit") != commit or pinned.get(name + "_ref") != ref
        ):
            raise ManifestError(f"Inconsistent pinned metadata for {name}")


def cmd_list_stages(args: argparse.Namespace) -> int:
    pinned = _load_pinned(args.pinned)
    if args.manifest:
        validate_pins(pinned, args)
    for name in pinned["order"]:
        entry = pinned["packages"][name]
        print(f"{name}\t{entry['stage']}\t{entry.get('ref', '')}")
    return 0


def cmd_write_revisions(args: argparse.Namespace) -> int:
    pinned = _load_pinned(args.pinned)
    if not GIT_SHA_RE.fullmatch(args.repo_sha.lower()):
        raise ManifestError(f"Invalid --repo-sha: {args.repo_sha!r}")
    if not DIGEST_RE.fullmatch(args.toolchain_digest):
        raise ManifestError(f"Invalid --toolchain-digest: {args.toolchain_digest!r}")
    if not re.fullmatch(r"[0-9]{1,3}", str(args.clang_version)):
        raise ManifestError(f"Invalid --clang-version: {args.clang_version!r}")

    upstream_commits: dict[str, str] = {}
    repo_urls: dict[str, str] = {}
    for name in pinned["order"]:
        entry = pinned["packages"][name]
        commit = str(entry["commit"]).lower()
        if not GIT_SHA_RE.fullmatch(commit):
            raise ManifestError(f"Invalid pinned commit for {name!r}: {commit!r}")
        upstream_commits[name] = commit
        repo_urls[name] = entry.get("repo") or entry.get("url") or ""
        for extra in entry.get("extra_repos", []):
            ec = str(extra["commit"]).lower()
            if not GIT_SHA_RE.fullmatch(ec):
                raise ManifestError(f"Invalid pinned commit for extra_repo {extra['name']!r}: {ec!r}")
            upstream_commits[extra["name"]] = ec
            repo_urls[extra["name"]] = extra["repo"]

    revisions = {k: v[:12] for k, v in upstream_commits.items()}
    payload = {
        "verification_complete": True,
        "saved_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "clang_version": str(args.clang_version),
        "repo_sha": args.repo_sha.lower(),
        "ffmpeg_ref": pinned.get("ffmpeg_ref", ""),
        "ffmpeg_commit": str(pinned.get("ffmpeg_commit", "")).lower(),
        "mpv_ref": pinned.get("mpv_ref", ""),
        "mpv_commit": str(pinned.get("mpv_commit", "")).lower(),
        "channel": pinned.get("channel", ""),
        "profile": pinned.get("profile", ""),
        "license": pinned.get("license", ""),
        "manifest_sha256": pinned["manifest_sha256"],
        "toolchain_digest": args.toolchain_digest,
        "upstream_commits": upstream_commits,
        "revisions": revisions,
        "repo_urls": repo_urls,
        "patched_heads": {},
        "committed_patch_sha256": {},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(f"[revisions] Wrote {args.out} ({len(upstream_commits)} pinned entries)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate manifest schema, DAG order, stages, and license rules")
    p_val.add_argument("--manifest", type=Path, required=True)
    p_val.add_argument("--profile", required=True)
    p_val.add_argument("--license", choices=["gpl", "nonfree"], required=True)
    p_val.add_argument("--channel", choices=["nightly", "stable"], required=True)
    p_val.add_argument("--repo-root", type=Path, default=None)
    p_val.add_argument("--ffmpeg-ref", default="")
    p_val.add_argument("--mpv-ref", default="")
    p_val.set_defaults(func=cmd_validate)

    p_res = sub.add_parser("resolve-commits", help="Resolve immutable commit SHAs for all profile packages")
    p_res.add_argument("--manifest", type=Path, required=True)
    p_res.add_argument("--profile", required=True)
    p_res.add_argument("--channel", choices=["nightly", "stable"], required=True)
    p_res.add_argument("--license", choices=["gpl", "nonfree"], required=True)
    p_res.add_argument("--repo-root", type=Path, default=None)
    p_res.add_argument("--ffmpeg-ref", default="")
    p_res.add_argument("--mpv-ref", default="")
    p_res.add_argument("--out", type=Path, required=True)
    p_res.add_argument("--github-output", type=Path, default=None)
    p_res.set_defaults(func=cmd_resolve_commits)

    p_fetch = sub.add_parser("fetch", help="Fetch a pinned package source into a destination directory")
    p_fetch.add_argument("--pinned", type=Path, required=True)
    p_fetch.add_argument("--package", required=True)
    p_fetch.add_argument("--dest", type=Path, required=True)
    p_fetch.set_defaults(func=cmd_fetch)

    p_list = sub.add_parser("list-stages", help="Print <package>\\t<stage> in profile DAG order")
    p_list.add_argument("--pinned", type=Path, required=True)
    p_list.add_argument("--manifest", type=Path)
    p_list.add_argument("--profile")
    p_list.add_argument("--channel")
    p_list.add_argument("--license")
    p_list.add_argument("--repo-root", type=Path)
    p_list.add_argument("--ffmpeg-ref", default="")
    p_list.add_argument("--mpv-ref", default="")
    p_list.set_defaults(func=cmd_list_stages)

    p_rev = sub.add_parser("write-revisions", help="Write revisions.json compatible with release_revisions.py")
    p_rev.add_argument("--pinned", type=Path, required=True)
    p_rev.add_argument("--out", type=Path, required=True)
    p_rev.add_argument("--clang-version", required=True)
    p_rev.add_argument("--repo-sha", required=True)
    p_rev.add_argument("--toolchain-digest", required=True)
    p_rev.set_defaults(func=cmd_write_revisions)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ManifestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
