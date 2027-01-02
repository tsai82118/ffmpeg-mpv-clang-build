"""Fault injection for the release pointer. No live credentials or network."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import profile_store as ps
import pgo_coverage as coverage
import pgo_diagnostics as diag


def sample_proof(sha):
    rows = {}
    for step, keys in [(0, coverage.LIBRARIES), *coverage.STEPS.items()]:
        for key in keys:
            lib, prefix = coverage.LIBRARIES[key]
            rows[f"{step}:{key}"] = dict(archive=lib, member="probe.o", functions=1,
                                          max_block=1, example=prefix + "probe")
    return dict(counters=rows, seconds=[0.1]*22, sha256=sha)



class MemoryStore:
    def __init__(self):
        self.body = {}
        self.assets = {}
        self.fail = None

    def read(self):
        return self.body.copy()

    def upload(self, item, name):
        if self.fail == name:
            raise OSError("second architecture")
        self.assets[item["prefix"] + "--" + name] = (item["stamp"] if name != ps.FILES[0]
            else json.dumps({"generation": item["stamp"], "builder_commit": "b"*64, "version": "master-master"})).encode()

    def verify(self, item):
        with patch.object(ps, "fetch", side_effect=lambda url, limit: self.assets[url.split("/")[-1]]), \
                tempfile.TemporaryDirectory() as tmp:
            ps.download(Path(tmp), "nightly", item)

    def replace(self, body):
        if self.fail == "replace":
            raise OSError("cutover")
        self.body = body

    def retire(self, item):
        for name in ps.FILES:
            del self.assets[item["prefix"] + "--" + name]


def generation(run):
    stamp = str(run)
    result = dict(run=run, builder="b"*64, prefix="g" + stamp, stamp=stamp, version="master-master")
    result["files"] = {name: hashlib.sha256((stamp if name != ps.FILES[0] else
                       json.dumps({"generation": stamp, "builder_commit": "b"*64, "version": "master-master"})).encode()).hexdigest() for name in ps.FILES}
    return result


class ProfileTests(unittest.TestCase):
    def test_diagnostics(self):
        for count, decision in ((1, "accept"), (100000, "retrain")):
            lines = ["==> [engine:gpl:x86-64] Stage: ffmpeg (source)",
                     f"warning: function control flow change detected (hash mismatch) func Hash = 1 up to {count} count discarded"]
            result = diag.inspect(lines, "x86-64")
            self.assertEqual(result["stages"]["ffmpeg"]["max_discard_bound"], count)
            self.assertEqual(diag.decide(0, "reuse", result), decision)
            self.assertEqual(diag.decide(0, "build", result), "accept")
            for rc in (1, 2, 137):
                self.assertEqual(diag.decide(rc, "reuse", result), "failure")
        unknown = diag.inspect(["warning: profile data may be out of date"], "x86-64")
        self.assertEqual(diag.decide(0, "reuse", unknown), "accept")

    def test_counters(self):
        for key, value in (("member", ""), ("functions", 0), ("max_block", 0), ("example", "unrelated")):
            rows = sample_proof("test")["counters"]
            coverage.verify(rows)
            rows["18:dav1d"][key] = value
            with self.assertRaises(ValueError):
                coverage.verify(rows)

    def test_failure_atomic_pair(self):
        for failure in (ps.FILES[-1], "replace"):
            store = MemoryStore()
            a, b = generation(1), generation(2)
            ps.switch(store, a, "nightly")
            reader = store.read()["current"]
            store.fail = failure
            with self.assertRaises(OSError):
                ps.switch(store, b, "nightly")
            self.assertEqual(store.read()["current"], a)
            store.verify(reader)
            store.fail = None
            ps.switch(store, generation(3), "nightly")
            store.verify(reader)
            store.verify(store.read()["current"])
            self.assertEqual(store.read()["previous"], a)
            for stale in (2, 3):
                with self.assertRaises(ValueError):
                    ps.switch(store, generation(stale), "nightly")
            store.assets["g3--" + ps.FILES[-1]] = b"bad"
            with self.assertRaises(ValueError):
                store.verify(store.read()["current"])

    def test_two_distinct_versions(self):
        state = {}
        for run, version, previous in ((1, "n9.1", None), (2, "n9.1", None),
                                       (3, "n9.2", 2), (4, "n9.2", 2), (5, "n9.3", 4)):
            state = ps.rotate(state, dict(generation(run), version=version), "stable")
            self.assertEqual((state["previous"] or {}).get("run"), previous)

    def test_permissions(self):
        builder = "c" * 64
        env = dict(GITHUB_REPOSITORY=ps.REPO, GITHUB_REF="refs/heads/main", GITHUB_SHA=builder,
                   DEFAULT_BRANCH="main", VERIFIED="success", PUBLISH="true",
                   GITHUB_WORKFLOW_REF=ps.REPO + "/.github/workflows/build.yml@refs/heads/main")
        for event in ("schedule", "workflow_dispatch"):
            env["GITHUB_EVENT_NAME"] = event
            ps.authorize(env, builder)
            for key, bad in dict(GITHUB_REPOSITORY="fork/name", GITHUB_REF="refs/heads/ci/m2-m3",
                                 GITHUB_EVENT_NAME="pull_request", VERIFIED="failure", PUBLISH="false",
                                 GITHUB_SHA="d"*64, GITHUB_WORKFLOW_REF="other").items():
                with self.assertRaises(ValueError):
                    ps.authorize(dict(env, **{key: bad}, FORCE="true"), builder)

    def test_retry_and_drift(self):
        with patch.object(ps, "urlopen", side_effect=TimeoutError) as get, patch.object(ps.time, "sleep"):
            with self.assertRaises(TimeoutError):
                ps.fetch("dummy")
            self.assertEqual(get.call_count, 3)
        info = dict(status="ahead", ahead_by=32, merge_base_commit=dict(sha="a"*40))
        with patch.object(ps, "fetch", return_value=json.dumps(info)):
            ps.ahead("ffmpeg", "a"*40, "b"*40)
        for bad in (dict(status="diverged"), dict(ahead_by=33), dict(merge_base_commit=dict(sha="c"*40))):
            with patch.object(ps, "fetch", return_value=json.dumps(dict(info, **bad))), self.assertRaises(ValueError):
                ps.ahead("ffmpeg", "a"*40, "b"*40)
