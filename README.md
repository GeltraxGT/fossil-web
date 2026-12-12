# Fossil Web

**Append-only web: every resource version fossilised, URLs time-addressable,
nothing ever silently changes.**

`example.com/page@2026-12-12` resolves to the newest fossil of that page at or
before that date — forever. Pages can be withdrawn (a tombstone fossil), but
history is never rewritten and earlier fossils still resolve. Diffs between
any two fossils are first-class.

- **Live demo:** https://geltraxgt.github.io/fossil-web/ — scrub an example
  site through its fossils (labelled simulation, embedded data).
- **Spec:** [SPEC.md](SPEC.md) — RFC-style fossil format, hash chain, time
  addressing, delta encoding, tombstones. Not an IETF document.
- **Contract:** [CONTRACT.md](CONTRACT.md)

![Demo](docs/screenshots/demo.png)
![Scrubbing through fossils](docs/screenshots/scrub.gif)
![Tombstone](docs/screenshots/tombstone.png)

## How it works

- **Fossilise:** each new version is appended with a global sequence number,
  timestamp, content hash, and a hash chain over all previous fossils
  (`fossil_hash = sha256(prev_hash|url|iso|content_hash|tombstone)`).
  Identical consecutive content creates no new fossil. Backdated fossils for
  a URL are rejected — the past cannot be inserted after the fact.
- **Time-address:** `site@2026-12-12` means end-of-day UTC; resolution returns
  the newest fossil at or before that moment, and says whether it was exact.
  Before the first fossil: an honest not-found. The past is never invented.
- **Delta storage:** text versions are stored as line deltas against the
  previous fossil of the same URL (zlib full fallback for binary or when a
  delta is larger). Reconstruction is byte-exact and verified.
- **Tombstones:** withdrawal is itself a fossil. Resolving after it returns
  the tombstone; resolving before it still returns the page.
- **Integrity:** `verify()` re-walks the hash chain and reconstructs every
  fossil from stored payloads. Tampering is detected, not silently served.
- **Persistence:** append-only JSONL store file (`save`/`load`, load
  re-verifies and rejects tampered files).

## Quickstart

```bash
git clone https://github.com/GeltraxGT/fossil-web.git
cd fossil-web
./bin/fossil demo
python3 -m unittest discover -s tests
```

```python
from fossilweb import FossilStore

s = FossilStore()
s.fossilise("example.com/page", "<h1>Hello</h1>\n", at="2026-01-01")
s.fossilise("example.com/page", "<h1>Hello, world</h1>\n", at="2026-06-01")

print(s.resolve_address("example.com/page@2026-03-01").text)
# <h1>Hello</h1>

print(s.diff("example.com/page", "2026-01-01", "2026-06-01").unified)
print(s.verify(), s.stats())
```

CLI: `fossil demo|bench|fossilise <store> <url> <file>|resolve <store>
<address>|history <store> <url>|diff <store> <url> <t1> <t2>`
(exit 0 ok / 2 usage-or-not-found / 1 error).

## Benchmark (real run, `bench/results.json`)

Synthetic labelled site, seed 20261212: 4 text pages × 60 versions (small
edits, rewrite every 15th) + 1 binary asset × 20 versions (512-byte churn).
Reproduce: `python3 bench/benchmark.py`.

| Metric | Value |
|---|---:|
| Fossils | 260 (5 URLs) |
| Stored (delta) | 131,298 B |
| Stored (full snapshots) | 836,546 B |
| **Ratio** | **0.157** |
| Resolve latency, median / p95 | 0.47 ms / 1.60 ms (500 samples, localhost in-process) |
| Reconstruction | 260/260 byte-exact |

Honest reading: delta fossilisation cuts storage ~6.4× on small-edit
workloads, but the ratio depends entirely on edit size — rewrites and binary
churn store near-full-size, tiny pages can exceed ratio 1.0 from record
overhead, and **storage still grows forever**. Delta encoding changes the
rate, not the direction.

## Honest limits

- **Storage grows forever.** That is the design and the cost. Retention
  policy, compaction and who pays are unsolved.
- **Tombstone ≠ erasure.** A tombstone withdraws; it does not delete. This
  collides head-on with legal erasure rights (e.g. GDPR Art. 17) — discussed
  in SPEC.md, not solved.
- **Clock and fossiliser trust:** timestamps are asserted by whoever
  fossilises; a lying clock or a poisoned fossil is chained faithfully.
  Who may fossilise a URL, and proving they owned it, is out of scope.
- Hash chain gives tamper-evidence, not authenticity — no signatures yet;
  `reason`/`content_type` sit outside the fossil hash per the contract
  formula, so editing only those is not detected by `verify()`.
- Single-process Python stdlib reference implementation; in-memory index,
  no network protocol, no replication. Research example, not a standard.

## Future work

Signed fossils + ownership proofs, transparency-log anchoring of the chain
head, retention/compaction policy with honest loss accounting, erasure
protocols that admit what they break, binary delta encoding, a wire protocol
for fossil exchange between archives.

MIT.
