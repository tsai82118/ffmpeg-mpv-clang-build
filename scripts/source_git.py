"""Pinned Git transport. Only the canonical project may decide the version."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
GITLAB = {"code.videolan.org", "gitlab.com", "gitlab.gnome.org", "gitlab.freedesktop.org"}
GITILES = {"chromium.googlesource.com", "aomedia.googlesource.com"}


class ManifestError(RuntimeError):
    pass


class GitError(ManifestError):
    def __init__(self, action, code, reason):
        self.code, self.reason = code, reason
        super().__init__(f"git {action} exit={code} reason={reason}")


def classify(stderr):
    # Never echo Git stderr, URLs with credentials or text from a previous attempt.
    if re.search(r"certificate|authentication|permission denied|access denied|\b(?:401|403)\b", stderr, re.I):
        return "denied"
    if re.search(r"not our ref|unadvertised object|couldn't find remote ref", stderr, re.I):
        return "missing-object"
    if re.search(r"(?:HTTP\S* |error: |code: )(?:408|429|5\d\d)\b|timed? out|timeout|"
                 r"connection (?:reset|refused|timed out)|could not resolve host|"
                 r"early EOF|curl (?:18|28|52|55|56|92)\b|temporarily unavailable|"
                 r"remote end hung up|unexpected disconnect|TLS connection was non-properly terminated",
                 stderr, re.I):
        return "transient"
    return "failed"


def git(args, *, cwd=None, timeout=120):
    env = {k: v for k, v in os.environ.items() if k not in
           ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_HTTP_LOW_SPEED_LIMIT="1",
               GIT_HTTP_LOW_SPEED_TIME="45", LC_ALL="C", GIT_ALLOW_PROTOCOL="https")
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True,
                              timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise GitError(args[0], 124, "transient") from None
    if proc.returncode:
        raise GitError(args[0], proc.returncode, classify(proc.stderr))
    return proc.stdout


def repo_url(value):
    if (not isinstance(value, str) or not re.fullmatch(
            r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/[A-Za-z0-9._+/-]+", value)
            or any(p in ("", ".", "..") for p in value.split("/")[3:])):
        raise ManifestError("Expected a credential-free HTTPS Git project URL")
    return value


def policy(entry):
    origin = repo_url(entry["repo"])
    mirrors = entry.get("git_mirrors", [])
    if not isinstance(mirrors, list) or len(mirrors) > 2:
        raise ManifestError("Expected at most two approved Git mirrors")
    if len({origin, *(repo_url(url) for url in mirrors)}) != 1 + len(mirrors):
        raise ManifestError("Duplicate Git source")
    if entry["name"] == "x264" and mirrors:
        raise ManifestError("x264 must use its canonical repository")
    kind = entry.get("ref_kind", "auto")
    if kind not in ("auto", "branch", "tag"):
        raise ManifestError("Invalid ref_kind")
    return dict(git_mirrors=mirrors, ref_kind=kind)


def parse_refs(text, ref, kind="auto"):
    table = {}
    for line in text.splitlines():
        pieces = line.split()
        if len(pieces) == 2 and SHA.fullmatch(pieces[0]):
            value, key = pieces
            if table.setdefault(key, value) != value:
                raise ManifestError(f"Conflicting objects for ref={ref}")
    tag, branch = f"refs/tags/{ref}", f"refs/heads/{ref}"
    matches = {}
    if tag in table:
        matches["tag"] = table.get(tag + "^{}", table[tag])
    if branch in table:
        matches["branch"] = table[branch]
    if kind == "auto" and len(matches) == 1:
        kind = next(iter(matches))
    if kind not in matches:
        raise ManifestError(f"Missing or ambiguous upstream ref={ref} kind={kind}")
    return kind, matches[kind]


def lookup(url, ref, kind):
    tag = f"refs/tags/{ref}"
    result = git(["ls-remote", url, tag, tag + "^{}", f"refs/heads/{ref}"], timeout=45)
    return parse_refs(result, ref, kind)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_api(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "M3-source-check"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ManifestError("Excessive API response")
    return json.loads(raw.removeprefix(b")]}'\n"))


def api_lookup(url, ref, kind):
    """Only explicit names on known original hosts. Never request a mirror's API."""
    parts = urllib.parse.urlsplit(repo_url(url))
    host, project = parts.netloc, parts.path.strip("/").removesuffix(".git")
    if kind not in ("branch", "tag"):
        raise ManifestError(f"Official API requires explicit ref_kind for {ref}")
    name = urllib.parse.quote(ref, safe="")
    resource = "branches" if kind == "branch" else "tags"
    try:
        if host in GITILES:
            full = ("heads/" if kind == "branch" else "tags/") + ref
            row = read_api(f"https://{host}/{project}/+refs/{full}?format=JSON")["refs/" + full]
            sha = row.get("peeled", row["value"])
        elif host in GITLAB or host == "codeberg.org":
            if host in GITLAB:
                root = f"https://{host}/api/v4/projects/{urllib.parse.quote(project, safe='')}/repository"
            else:
                root = f"https://{host}/api/v1/repos/{project}"
            row = read_api(f"{root}/{resource}/{name}")
            if row["name"] != ref:
                raise ManifestError(f"Official API returned a different {kind} for {ref}")
            sha = row["commit"]["sha" if host == "codeberg.org" and kind == "tag" else "id"]
        else:
            raise ManifestError(f"No approved API for host={host}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        raise ManifestError(f"Official API failed host={host} ref={ref} status={getattr(exc, 'code', 'invalid')}") from None
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ManifestError(f"Incomplete official commit for {ref}")
    return sha


def resolve(entry):
    try:
        return resolve_project(entry)
    except ManifestError as exc:
        # Keep the original Git exit status for the engine and its filtered annotations.
        exc.args = (f"package={entry['name']} source={entry['repo']} ref={entry['ref']} {exc}",)
        raise


def resolve_project(entry):
    url, ref = entry["repo"], entry["ref"]
    kind = entry["ref_kind"]
    authority = "git"
    if SHA.fullmatch(ref):
        kind, sha, authority = "commit", ref, "fixed"
    else:
        for attempt in range(3):
            try:
                kind, sha = lookup(url, ref, kind)
                break
            except GitError as exc:
                if exc.reason != "transient":
                    raise
                if attempt < 2:
                    time.sleep(attempt + 1)
                    continue
                sha = api_lookup(url, ref, kind)
                authority = "api"
    verified = []
    for mirror in entry["git_mirrors"]:
        try:
            if kind == "commit":
                with tempfile.TemporaryDirectory() as tmp:
                    init(Path(tmp), mirror, sha)
                    git(["fetch", "--depth=1", "--no-tags", "origin", sha], cwd=tmp, timeout=60)
                    observed = git(["rev-parse", "FETCH_HEAD^{commit}"], cwd=tmp).strip()
            else:
                _, observed = lookup(mirror, ref, kind)
        except ManifestError as exc:
            print(f"[mirror] excluded {entry['name']} {mirror} ref={ref} reason={exc}")
            continue
        if observed != sha:
            print(f"[mirror] excluded {entry['name']} {mirror} ref={ref} expected={sha} observed={observed}")
            continue
        verified.append(mirror)
    if authority == "api" and entry["git_mirrors"] and not verified:
        raise ManifestError(f"{entry['name']}: no verified mirror after original Git failed")
    preferred = verified[0] if authority == "api" and verified else url
    return dict(commit=sha, transport=dict(kind=kind, authority=authority, preferred=preferred,
                verified={m: sha for m in verified}))


def routes(entry):
    url, ref, sha = entry["repo"], entry["ref"], entry.get("commit")
    t = entry.get("transport", {})
    if not isinstance(t, dict):
        raise ManifestError("Missing transport policy")
    verified, preferred = t.get("verified"), t.get("preferred")
    kind, authority = t.get("kind"), t.get("authority")
    mirrors = entry["git_mirrors"]
    ordered = [m for m in mirrors if isinstance(verified, dict) and m in verified]
    if (not isinstance(sha, str) or not SHA.fullmatch(sha) or not isinstance(verified, dict)
            or not set(verified) <= set(entry["git_mirrors"])
            or any(v != sha for v in verified.values())
            or (SHA.fullmatch(ref) and (ref != sha or kind != "commit" or authority != "fixed"))
            or (not SHA.fullmatch(ref) and (kind not in ("tag", "branch") or authority not in ("git", "api")
                                           or entry["ref_kind"] not in ("auto", kind)))
            or (authority == "api" and (entry["ref_kind"] != kind or
                                        (entry["git_mirrors"] and not verified)))
            or preferred != (ordered[0] if authority == "api" and ordered else url)):
        raise ManifestError(f"{entry['name']}: invalid transport binding ref={ref} expected={sha}")
    return list(dict.fromkeys([preferred, url, *ordered]))


def init(path, url, commit, run=None):
    run = run or git
    fmt = "sha256" if len(commit) == 64 else "sha1"
    run(["init", "--object-format=" + fmt], cwd=path)
    run(["remote", "add", "origin", url], cwd=path)


def submodules(path, run, *, update):
    """Use only the URLs and gitlinks from the pinned parent, one level at a time."""
    if not (path / ".gitmodules").exists():
        return {}
    if (path / ".gitmodules").is_symlink():
        raise ManifestError("Invalid .gitmodules")
    run(["diff", "--exit-code", "HEAD", "--", ".gitmodules"], cwd=path)
    links = {}
    for line in run(["config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"], cwd=path).splitlines():
        key, rel = line.split(None, 1)
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./+-]*", rel) or ".." in rel.split("/"):
            raise ManifestError("Invalid submodule path")
        child = (path / rel).resolve()
        if not child.is_relative_to(path.resolve()):
            raise ManifestError("Submodule outside source")
        origin = repo_url(run(["config", "-f", ".gitmodules", "--get", key[:-4]+"url"], cwd=path).strip())
        listing = run(["ls-tree", "HEAD", "--", rel], cwd=path).split()
        if len(listing) != 4 or listing[:2] != ["160000", "commit"] or listing[3] != rel:
            raise ManifestError(f"Missing gitlink for {rel}")
        if update:
            run(["submodule", "update", "--init", "--depth=1", "--filter=blob:none", "--", rel], cwd=path)
        head = run(["rev-parse", "HEAD"], cwd=child).strip()
        if head != listing[2] or run(["config", "--get", "remote.origin.url"], cwd=child).strip() != origin:
            raise ManifestError(f"Submodule mismatch {rel} expected={listing[2]} observed={head}")
        links[rel] = head
        links.update({rel + "/" + k: v for k, v in submodules(child, run, update=update).items()})
    return links


def fetch(entry, dest, deadline, *, sparse_dir=None):
    sources = routes(entry)
    sha, ref = entry["commit"], entry["ref"]
    dest.parent.mkdir(parents=True, exist_ok=True)

    def run(args, *, cwd):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GitError(args[0], 124, "deadline")
        return git(args, cwd=cwd, timeout=min(remaining, 300))

    for attempt in range(3):
        if deadline <= time.monotonic():
            raise GitError("fetch", 124, "deadline")
        url = sources[attempt % len(sources)]
        desc = f"package={entry['name']} source={url} ref={ref} expected={sha} attempt={attempt+1}"
        try:
            with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".fetch-") as tmp:
                work = Path(tmp) / "tree"
                work.mkdir()
                init(work, url, sha, run)
                try:
                    run(["fetch", "--depth=1", "--filter=blob:none", "origin", sha], cwd=work)
                except GitError as exc:
                    kind = entry["transport"]["kind"]
                    if exc.reason != "missing-object" or kind == "commit":
                        raise
                    exact = ("refs/heads/" if kind == "branch" else "refs/tags/") + ref
                    run(["fetch", "--depth=1", "--filter=blob:none", "origin", exact], cwd=work)
                if sparse_dir:
                    run(["sparse-checkout", "set", "--cone", sparse_dir], cwd=work)
                run(["checkout", "--detach", "FETCH_HEAD"], cwd=work)
                actual = run(["rev-parse", "HEAD"], cwd=work).strip()
                if actual != sha:
                    raise ManifestError(f"Fetched commit mismatch {desc} observed={actual}")
                links = submodules(work, run, update=True) if entry.get("submodules") else {}
                if dest.exists():
                    if dest.is_symlink() or not dest.is_dir() or any(dest.iterdir()):
                        raise ManifestError(f"Refusing nonempty destination for {entry['name']}")
                    dest.rmdir()
                work.rename(dest)
                print(f"[checkout] {desc} observed={actual}")
                return dict(head=actual, source=url, attempts=attempt+1, submodules=links)
        except GitError as exc:
            print(f"[checkout] {desc} {exc}")
            if exc.reason != "transient" or attempt == 2 or time.monotonic() >= deadline:
                raise
            time.sleep(min(2 ** attempt, max(0, deadline - time.monotonic())))
