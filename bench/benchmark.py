#!/usr/bin/env python3
"""Fossil Web benchmark: delta storage vs full snapshots, resolve latency.

SYNTHETIC WORKLOAD, labelled as such. A seeded generator builds an
evolving site (several text pages with many versions: mostly small edits,
occasional rewrites; plus one binary asset whose bytes churn). Every
version is fossilised into a real FossilStore (imported from the
``fossilweb`` package per CONTRACT.md), then we report:

- fossils / urls
- stored_bytes (delta-encoded) vs snapshot_bytes (full copies) and ratio
- time-query latency: resolve at seeded random times, median/p95,
  measured in-process on localhost (no network, no disk reads per query)
- reconstruction correctness: every version resolved back and compared
  byte-for-byte with what was fossilised

Honesty notes: storage still grows forever; the ratio depends entirely
on edit size (small edits delta well, rewrites and binary churn do not).
Numbers describe this synthetic site on this machine, nothing more.

Usage: python3 bench/benchmark.py [--output bench/results.json]
Reproducible: fixed SEED; the synthetic site is identical on every run.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEED = 20261212
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WORDS = (
    "fossil amber strata sediment archive memory version history record "
    "stone river delta layer epoch trace imprint preserved ancient "
    "quiet patient durable honest visible public written kept found"
).split()

PAGES = [
    ("example.com/index", "Home"),
    ("example.com/about", "About"),
    ("example.com/blog/first-post", "First Post"),
    ("example.com/docs/guide", "Guide"),
]
BINARY_URL = "example.com/assets/logo.bin"
VERSIONS_PER_PAGE = 60
BINARY_VERSIONS = 20
START = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


def _paragraph(rng: random.Random, topic: str) -> str:
    words = [rng.choice(WORDS) for _ in range(rng.randint(8, 16))]
    return f"<p>{topic}: " + " ".join(words) + ".</p>"


def _page(title: str, paragraphs: list[str], version: int) -> bytes:
    lines = [
        "<!DOCTYPE html>",
        f"<html><head><title>{title}</title></head><body>",
        f"<h1>{title}</h1>",
        f"<!-- version {version} -->",
        *paragraphs,
        "<footer>example.com</footer>",
        "</body></html>",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def generate_site(seed: int = SEED) -> list[dict]:
    """Deterministic synthetic evolving site.

    Returns a list of dicts {url, content (bytes), at (ISO str),
    content_type}, in fossilisation order (timestamps non-decreasing
    per URL). Small edits most versions; a rewrite every 15th version
    of a page; the binary asset flips a chunk of bytes each version.
    """
    rng = random.Random(seed)
    events: list[dict] = []

    for page_index, (url, title) in enumerate(PAGES):
        paragraphs = [_paragraph(rng, title.lower()) for _ in range(24)]
        for version in range(1, VERSIONS_PER_PAGE + 1):
            if version > 1:
                if version % 15 == 0:
                    # Occasional rewrite: most paragraphs replaced.
                    paragraphs = [
                        _paragraph(rng, title.lower())
                        if rng.random() < 0.8 else p
                        for p in paragraphs
                    ]
                else:
                    # Small edit: change 1-2 paragraphs, maybe append one.
                    for _ in range(rng.randint(1, 2)):
                        i = rng.randrange(len(paragraphs))
                        paragraphs[i] = _paragraph(rng, title.lower())
                    if rng.random() < 0.2:
                        paragraphs.append(_paragraph(rng, title.lower()))
            at = START + timedelta(days=(version - 1) * 6, hours=page_index)
            events.append({
                "url": url,
                "content": _page(title, paragraphs, version),
                "at": at.isoformat(),
                "content_type": "text/html",
            })

    blob = bytearray(rng.randbytes(4096))
    for version in range(1, BINARY_VERSIONS + 1):
        if version > 1:
            # Binary churn: a contiguous chunk changes; deltas help little.
            start = rng.randrange(0, len(blob) - 512)
            blob[start:start + 512] = rng.randbytes(512)
        at = START + timedelta(days=(version - 1) * 18, hours=5)
        events.append({
            "url": BINARY_URL,
            "content": bytes(blob),
            "at": at.isoformat(),
            "content_type": "application/octet-stream",
        })

    events.sort(key=lambda e: e["at"])
    return events


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile; pct in [0, 100]."""
    if not values:
        raise ValueError("percentile of empty list")
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * int(pct) // 100))  # ceil
    return ordered[min(rank, len(ordered)) - 1]


def run_benchmark(store=None, seed: int = SEED, latency_samples: int = 500) -> dict:
    """Fossilise the synthetic site and measure. Imports fossilweb lazily
    unless a store instance is supplied (tests inject a fake)."""
    if store is None:
        from fossilweb import FossilStore

        store = FossilStore()

    events = generate_site(seed)
    for event in events:
        store.fossilise(
            event["url"], event["content"],
            at=event["at"], content_type=event["content_type"],
        )

    stats = store.stats()

    # Reconstruction correctness: resolve every version at its own time
    # and compare byte-for-byte.
    checked = 0
    mismatches = 0
    for event in events:
        resolution = store.resolve(event["url"], at=event["at"])
        checked += 1
        if resolution.content != event["content"]:
            mismatches += 1

    # Time-query latency: resolve at seeded random times in range.
    rng = random.Random(seed + 1)
    urls = [url for url, _ in PAGES] + [BINARY_URL]
    span_days = VERSIONS_PER_PAGE * 6
    latencies_ms: list[float] = []
    for _ in range(latency_samples):
        url = rng.choice(urls)
        at = START + timedelta(
            days=rng.uniform(1, span_days), hours=rng.uniform(0, 23)
        )
        t0 = time.perf_counter()
        try:
            store.resolve(url, at=at.isoformat())
        except Exception:
            pass  # before-first-fossil queries still cost a lookup
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    stored = int(stats["stored_bytes"])
    snapshot = int(stats["snapshot_bytes"])
    return {
        "synthetic": True,
        "workload": (
            f"{len(PAGES)} text pages x {VERSIONS_PER_PAGE} versions "
            "(small edits, rewrite every 15th) + 1 binary asset x "
            f"{BINARY_VERSIONS} versions (512-byte churn)"
        ),
        "seed": seed,
        "urls": int(stats["urls"]),
        "fossils": int(stats["fossils"]),
        "stored_bytes": stored,
        "snapshot_bytes": snapshot,
        "ratio": round(stored / snapshot, 4) if snapshot else None,
        "resolve_latency_ms": {
            "median": round(statistics.median(latencies_ms), 4),
            "p95": round(percentile(latencies_ms, 95), 4),
            "samples": len(latencies_ms),
            "label": "localhost, in-process resolve(); no network or disk",
        },
        "reconstruction": {
            "checked": checked,
            "mismatches": mismatches,
            "ok": mismatches == 0,
        },
        "notes": (
            "Synthetic site, reproducible seed. Delta ratio depends on "
            "edit size; rewrites and binary churn store near-full-size. "
            "Storage still grows forever - delta encoding changes the "
            "rate, not the direction. Latency is in-process on the "
            "machine that ran the benchmark."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        default=str(Path(__file__).resolve().parent / "results.json"),
        help="where to write results JSON (default: bench/results.json)",
    )
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)

    try:
        results = run_benchmark(seed=args.seed)
    except ImportError:
        print(
            "error: fossilweb core package not available; "
            "benchmark needs Slice A merged (see CONTRACT.md)",
            file=sys.stderr,
        )
        return 1

    # Optional provenance label, e.g. when generated before the real core
    # merged: FOSSIL_BENCH_GENERATED_WITH="contract stub; regenerate".
    label = os.environ.get("FOSSIL_BENCH_GENERATED_WITH")
    if label:
        results["generated_with"] = label
    Path(args.output).write_text(json.dumps(results, indent=2) + "\n")
    print(
        f"fossils={results['fossils']} urls={results['urls']} "
        f"stored_bytes={results['stored_bytes']} "
        f"snapshot_bytes={results['snapshot_bytes']} "
        f"ratio={results['ratio']}"
    )
    lat = results["resolve_latency_ms"]
    print(
        f"resolve latency ({lat['label']}): "
        f"median={lat['median']}ms p95={lat['p95']}ms "
        f"samples={lat['samples']}"
    )
    rec = results["reconstruction"]
    print(f"reconstruction: {rec['checked']} checked, "
          f"{rec['mismatches']} mismatches, ok={rec['ok']}")
    print(f"wrote {args.output}")
    return 0 if rec["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
