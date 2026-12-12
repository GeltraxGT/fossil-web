# Fossil Web — binding contract

Append-only web: every resource version fossilised, URLs time-addressable
(`example.com/page@2026-12-12`), nothing silently changes, diffs between fossils.
Python stdlib only. GeltraxGT only.

## Core API (`fossilweb` package, Slice A)

```python
from fossilweb import FossilStore, Fossil, Resolution, DiffResult
from fossilweb import FossilError, FossilNotFound, IntegrityError
from fossilweb import parse_address, parse_time

store = FossilStore()
f = store.fossilise(url, content, at=None, content_type="text/html")
# content: bytes | str; at: datetime | ISO-8601 str | None (= now UTC)
# Identical content to latest fossil of same url: no new fossil, returns latest.
# Timestamps per url must be non-decreasing; earlier raises FossilError.
t = store.fossilise_tombstone(url, at=None, reason="")
# Withdrawal fossil: resolving at/after it yields tombstone resolution;
# earlier fossils still resolve. History is never rewritten.
r = store.resolve(url, at=None)          # latest fossil <= at (None = latest)
r = store.resolve_address("example.com/page@2026-12-12")
# Resolution: .fossil, .content (bytes), .text, .requested_at, .exact (bool),
#             .tombstone (bool)
# No fossil at/before requested time -> FossilNotFound (never invent the past).
hist = store.history(url)                # list[Fossil] ascending by time/seq
d = store.diff(url, t1, t2)              # DiffResult: .unified (str), .added,
                                         # .removed, .from_hash, .to_hash
ok, errors = store.verify()              # hash-chain + content-hash integrity
stats = store.stats()  # {urls, fossils, stored_bytes, snapshot_bytes, ratio}
store.save(path); store2 = FossilStore.load(path)  # JSONL append-only file
```

### Fossil fields
`seq` (global monotonic int from 1), `url`, `timestamp` (aware UTC datetime),
`content_hash` (sha256 hex of content), `prev_hash` (previous fossil_hash in
global chain, "" for first), `fossil_hash` (sha256 over prev_hash|url|iso|
content_hash|tombstone), `content_type`, `tombstone` (bool), `reason`,
`stored_size` (bytes actually stored, delta-encoded), `snapshot_size`
(len(content)). Fossil does not expose raw stored delta.

### Storage / delta
Content stored delta-encoded against previous fossil of same URL (line-based
for UTF-8 text; zlib full fallback for binary or when delta is larger).
Reconstruction must be byte-exact. `stored_bytes` sums stored_size;
`snapshot_bytes` sums snapshot_size. This accounting is what the benchmark uses.

### Time addressing
`parse_address("host/path@2026-12-12")` -> (url, datetime end-of-day UTC).
Full ISO datetime also accepted. No `@` -> (url, None).
`parse_time(str|datetime)` -> aware UTC datetime; date-only -> end of day UTC;
naive datetime assumed UTC.

## CLI (`bin/fossil`, Slice B; executable bit must survive)
`fossil demo|bench|fossilise <store> <url> <file>|resolve <store> <address>|history <store> <url>|diff <store> <url> <t1> <t2>`
Exit codes 0 ok / 2 usage-or-not-found / 1 error. No credential printing.

## Benchmark (Slice B, `bench/benchmark.py` -> `bench/results.json`)
Synthetic-but-labelled evolving site (many versions, small edits + occasional
rewrites + binary asset). Report: fossils, stored_bytes (delta) vs
snapshot_bytes, ratio, time-query latency (resolve at random times, median/p95,
labelled localhost in-process), reconstruction correctness check.
Reproducible seed. Honest: storage still grows forever; ratio depends on edit size.

## Demo (Slice C, `web/index.html` + assets, zero external resources)
Scrub a site through its fossils: timeline slider over dated versions of an
example page, rendered fossil content, diff view vs previous fossil,
time-address bar (`site@date`), tombstone state, loading state first,
reduced-motion + keyboard support, status in words not colour alone.
Labelled simulation with embedded example fossils (static page cannot run the
Python store); byte/stat figures, if shown, must come from bench/results.json
at integration time, never invented.

## SPEC.md (Slice B)
RFC-style: fossil format, hash chain, time addressing, delta encoding,
tombstones, storage-growth honesty, legal-deletion tension (right to erasure
vs append-only; tombstone != erasure, stated plainly), security considerations
(poisoning, clock trust, who may fossilise), honest limits. Not an IETF document.

## Rules for all slices
- Tests: `python3 -m unittest discover -s tests` green on 3.10 + 3.12.
- Branch per slice, PR merged only after green CI. Real PRs/issues, no backdating.
- Never read/print/commit credentials. MIT.
