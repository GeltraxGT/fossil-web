"""Slice B tests: benchmark harness logic + CLI arg/exit handling.

The fossilweb core (Slice A) may not be merged yet, so CLI behaviour is
tested against a minimal fake core generated in a temp dir (never
committed), and the real-core benchmark test skips gracefully when
fossilweb is not importable.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "bin" / "fossil"


def load_benchmark():
    spec = importlib.util.spec_from_file_location(
        "fossil_benchmark", REPO / "bench" / "benchmark.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = load_benchmark()

FAKE_CORE = '''
import base64, difflib, hashlib, json
from datetime import datetime, timezone, time as dtime

class FossilError(Exception): pass
class FossilNotFound(FossilError): pass
class IntegrityError(FossilError): pass

def parse_time(v):
    if isinstance(v, datetime):
        dt = v
    elif len(str(v)) == 10:
        dt = datetime.combine(datetime.fromisoformat(str(v)).date(), dtime.max)
    else:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)

def parse_address(a):
    if "@" not in a:
        return a, None
    url, _, t = a.rpartition("@")
    return url, parse_time(t)

class Fossil:
    def __init__(self, **kw): self.__dict__.update(kw)

class Resolution:
    def __init__(self, fossil, content, requested_at, exact):
        self.fossil, self.content = fossil, content
        self.requested_at, self.exact = requested_at, exact
    @property
    def text(self): return self.content.decode("utf-8", "replace")
    @property
    def tombstone(self): return self.fossil.tombstone

class DiffResult:
    def __init__(self, **kw): self.__dict__.update(kw)

class FossilStore:
    def __init__(self): self._items = []  # (fossil, content)
    def _append(self, url, content, at, content_type, tombstone, reason):
        ts = parse_time(at) if at is not None else datetime.now(timezone.utc)
        ch = hashlib.sha256(content).hexdigest()
        prev = self._items[-1][0].fossil_hash if self._items else ""
        fh = hashlib.sha256(f"{prev}|{url}|{ts.isoformat()}|{ch}|{tombstone}".encode()).hexdigest()
        f = Fossil(seq=len(self._items) + 1, url=url, timestamp=ts,
                   content_hash=ch, prev_hash=prev, fossil_hash=fh,
                   content_type=content_type, tombstone=tombstone,
                   reason=reason, stored_size=len(content),
                   snapshot_size=len(content))
        self._items.append((f, content))
        return f
    def fossilise(self, url, content, at=None, content_type="text/html"):
        if isinstance(content, str): content = content.encode()
        return self._append(url, content, at, content_type, False, "")
    def fossilise_tombstone(self, url, at=None, reason=""):
        return self._append(url, b"", at, "text/html", True, reason)
    def resolve(self, url, at=None):
        req = parse_time(at) if at is not None else None
        cand = [(f, c) for f, c in self._items
                if f.url == url and (req is None or f.timestamp <= req)]
        if not cand: raise FossilNotFound(f"no fossil for {url}")
        f, c = cand[-1]
        return Resolution(f, c, req, req is not None and f.timestamp == req)
    def resolve_address(self, address):
        url, at = parse_address(address)
        return self.resolve(url, at=at)
    def history(self, url):
        return [f for f, _ in self._items if f.url == url]
    def diff(self, url, t1, t2):
        a, b = self.resolve(url, at=t1), self.resolve(url, at=t2)
        lines = list(difflib.unified_diff(
            a.text.splitlines(keepends=True), b.text.splitlines(keepends=True)))
        return DiffResult(
            unified="".join(lines),
            added=sum(1 for l in lines if l.startswith("+") and not l.startswith("+++")),
            removed=sum(1 for l in lines if l.startswith("-") and not l.startswith("---")),
            from_hash=a.fossil.fossil_hash, to_hash=b.fossil.fossil_hash)
    def verify(self): return True, []
    def stats(self):
        snap = sum(f.snapshot_size for f, _ in self._items)
        return {"urls": len({f.url for f, _ in self._items}),
                "fossils": len(self._items), "stored_bytes": snap,
                "snapshot_bytes": snap, "ratio": 1.0 if snap else 0}
    def save(self, path):
        with open(path, "w") as fh:
            for f, c in self._items:
                fh.write(json.dumps({
                    "seq": f.seq, "url": f.url,
                    "timestamp": f.timestamp.isoformat(),
                    "content_hash": f.content_hash, "prev_hash": f.prev_hash,
                    "fossil_hash": f.fossil_hash,
                    "content_type": f.content_type, "tombstone": f.tombstone,
                    "reason": f.reason, "stored_size": f.stored_size,
                    "snapshot_size": f.snapshot_size,
                    "content": base64.b64encode(c).decode()}) + "\\n")
    @classmethod
    def load(cls, path):
        store = cls()
        with open(path) as fh:
            for line in fh:
                d = json.loads(line)
                content = base64.b64decode(d.pop("content"))
                d["timestamp"] = parse_time(d["timestamp"])
                store._items.append((Fossil(**d), content))
        return store
'''


def run_cli(args, fake_core_dir=None, cwd=None):
    env = dict(os.environ)
    if fake_core_dir:
        env["PYTHONPATH"] = str(fake_core_dir)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True, text=True, env=env, cwd=cwd, timeout=120,
    )


class BenchmarkHarnessTests(unittest.TestCase):
    def test_generate_site_deterministic(self):
        a = bench.generate_site(bench.SEED)
        b = bench.generate_site(bench.SEED)
        self.assertEqual(
            [(e["url"], e["content"], e["at"]) for e in a],
            [(e["url"], e["content"], e["at"]) for e in b],
        )
        c = bench.generate_site(bench.SEED + 99)
        self.assertNotEqual(a[0]["content"], c[0]["content"])

    def test_generate_site_shape(self):
        events = bench.generate_site()
        expected = (len(bench.PAGES) * bench.VERSIONS_PER_PAGE
                    + bench.BINARY_VERSIONS)
        self.assertEqual(len(events), expected)
        urls = {e["url"] for e in events}
        self.assertIn(bench.BINARY_URL, urls)
        # Timestamps non-decreasing per URL (core requirement).
        last = {}
        for e in events:
            self.assertGreaterEqual(e["at"], last.get(e["url"], ""))
            last[e["url"]] = e["at"]
        # Every version differs from its predecessor (no dedup surprises).
        prev = {}
        for e in events:
            self.assertNotEqual(e["content"], prev.get(e["url"]))
            prev[e["url"]] = e["content"]

    def test_percentile(self):
        values = list(range(1, 101))
        self.assertEqual(bench.percentile(values, 95), 95)
        self.assertEqual(bench.percentile(values, 50), 50)
        self.assertEqual(bench.percentile([7], 95), 7)
        with self.assertRaises(ValueError):
            bench.percentile([], 95)

    def test_run_benchmark_with_fake_store(self):
        class FakeResolution:
            def __init__(self, content):
                self.content = content

        class FakeStore:
            def __init__(self):
                self.items = []

            def fossilise(self, url, content, at=None, content_type="text/html"):
                self.items.append((url, content, at))

            def resolve(self, url, at=None):
                cand = [c for u, c, t in self.items
                        if u == url and (at is None or t <= at)]
                if not cand:
                    raise LookupError(url)
                return FakeResolution(cand[-1])

            def stats(self):
                snap = sum(len(c) for _, c, _ in self.items)
                return {"urls": len({u for u, _, _ in self.items}),
                        "fossils": len(self.items),
                        "stored_bytes": snap // 2,
                        "snapshot_bytes": snap, "ratio": 0.5}

        results = bench.run_benchmark(store=FakeStore(), latency_samples=20)
        self.assertTrue(results["synthetic"])
        self.assertEqual(results["seed"], bench.SEED)
        self.assertEqual(results["fossils"],
                         len(bench.PAGES) * bench.VERSIONS_PER_PAGE
                         + bench.BINARY_VERSIONS)
        self.assertLess(results["stored_bytes"], results["snapshot_bytes"])
        self.assertAlmostEqual(results["ratio"], 0.5, places=2)
        self.assertTrue(results["reconstruction"]["ok"])
        self.assertEqual(results["reconstruction"]["mismatches"], 0)
        lat = results["resolve_latency_ms"]
        self.assertEqual(lat["samples"], 20)
        self.assertIn("localhost", lat["label"])
        self.assertGreaterEqual(lat["p95"], lat["median"])


class CliUsageTests(unittest.TestCase):
    def test_no_args_is_usage_error(self):
        self.assertEqual(run_cli([]).returncode, 2)

    def test_help_ok(self):
        result = run_cli(["--help"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("fossilise", result.stdout)

    def test_unknown_command(self):
        self.assertEqual(run_cli(["frobnicate"]).returncode, 2)

    def test_wrong_arity(self):
        self.assertEqual(run_cli(["resolve", "only-store"]).returncode, 2)
        self.assertEqual(run_cli(["demo", "extra"]).returncode, 2)
        self.assertEqual(run_cli(["diff", "s", "u", "t1"]).returncode, 2)

    def test_cli_is_executable(self):
        self.assertTrue(os.access(CLI, os.X_OK), "bin/fossil must be +x")


class CliWithFakeCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake_dir = Path(cls.tmp.name) / "fake"
        cls.fake_dir.mkdir()
        (cls.fake_dir / "fossilweb.py").write_text(FAKE_CORE)
        cls.work = Path(cls.tmp.name) / "work"
        cls.work.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def cli(self, *args):
        return run_cli(list(args), fake_core_dir=self.fake_dir, cwd=self.work)

    def test_demo(self):
        result = self.cli("demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tombstone", result.stdout)
        self.assertIn("verify: ok", result.stdout)

    def test_fossilise_resolve_history_diff_flow(self):
        page = self.work / "page.html"
        page.write_text("<h1>Hello</h1>\n")
        store = str(self.work / "store.jsonl")

        result = self.cli("fossilise", store, "example.com/page", str(page))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fossilised example.com/page as #1", result.stdout)

        result = self.cli("resolve", store, "example.com/page")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<h1>Hello</h1>", result.stdout)

        result = self.cli("history", store, "example.com/page")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#1", result.stdout)

        result = self.cli("diff", store, "example.com/page",
                          "2000-01-01", "2999-01-01")
        # t1 predates the only fossil: not found -> exit 2, never invent.
        self.assertEqual(result.returncode, 2)

    def test_resolve_not_found_exit_2(self):
        store = str(self.work / "empty.jsonl")
        Path(store).write_text("")
        result = self.cli("resolve", store, "example.com/nope@2026-12-12")
        self.assertEqual(result.returncode, 2)

    def test_missing_store_exit_2(self):
        result = self.cli("resolve", str(self.work / "absent.jsonl"),
                          "example.com/page")
        self.assertEqual(result.returncode, 2)

    def test_history_unknown_url_exit_2(self):
        store = str(self.work / "empty2.jsonl")
        Path(store).write_text("")
        result = self.cli("history", store, "example.com/nope")
        self.assertEqual(result.returncode, 2)

    def test_bench_writes_results(self):
        results_path = REPO / "bench" / "results.json"
        before = results_path.read_bytes() if results_path.exists() else None
        try:
            result = self.cli("bench")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("stored_bytes=", result.stdout)
            self.assertTrue(results_path.exists())
        finally:
            if before is not None:
                results_path.write_bytes(before)
            elif results_path.exists():
                results_path.unlink()


class RealCoreBenchmarkTests(unittest.TestCase):
    def test_benchmark_against_real_core(self):
        try:
            import fossilweb  # noqa: F401
        except ImportError:
            self.skipTest("fossilweb core (Slice A) not merged yet")
        results = bench.run_benchmark(latency_samples=50)
        self.assertTrue(results["reconstruction"]["ok"])
        self.assertLess(results["ratio"], 1.0)


if __name__ == "__main__":
    unittest.main()
