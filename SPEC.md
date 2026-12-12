# Fossil Web Protocol — Specification

```
Network Working Group                                          Fossil Web
Request for Comments: XXXX (unassigned)                  December 2026
Category: Informational / Experimental

              Fossil Web: Append-Only, Time-Addressable Resources
```

> **Status of this memo.** This document is written in the style of an RFC
> for readability. It is **not** an IETF document, has not been reviewed by
> any standards body, and no RFC number has been assigned. It specifies the
> behaviour implemented by this repository (`fossilweb`, Python standard
> library only) so that independent implementations can interoperate with
> its store format and addressing scheme. Distribution is unlimited; the
> reference implementation is MIT-licensed.

## Abstract

Fossil Web is an append-only model of web resources. Every version of a
resource that is recorded ("fossilised") is kept forever, linked into a
hash chain, and addressable by time: `example.com/page@2026-12-12` names
the version of `example.com/page` that was current at that time. Nothing
is silently overwritten, a withdrawn resource leaves a visible tombstone
rather than a hole, and any two fossils of a resource can be diffed. This
specification defines the fossil format, the hash chain, time addressing,
delta encoding, tombstone semantics, and — plainly — the costs and limits
of the model, including its tension with legal deletion.

## 1. Introduction

The ordinary web is mutable and amnesiac: a URL names whatever the origin
serves *now*, and yesterday's content is usually unrecoverable and, when
recoverable from a cache, unauthenticated. Fossil Web trades storage for
memory and accountability:

- **Nothing silently changes.** A new version is a new fossil; the old one
  remains resolvable.
- **Time is part of the address.** A citation can pin the exact version
  cited, not merely the resource.
- **Withdrawal is visible.** Removing a resource appends a tombstone; it
  does not rewrite history (see §7 and §9 for what this does *not* mean).
- **Tampering is detectable.** Fossils form a hash chain; editing or
  reordering history breaks verification (§4).

Fossil Web is a research example, not a proposal to replace HTTP. It does
not define a wire protocol, a crawler, or a hosting model; it defines a
store, an address syntax, and resolution semantics that such systems could
build on.

### 1.1. Requirements language

The key words **MUST**, **MUST NOT**, **REQUIRED**, **SHOULD**, **SHOULD
NOT**, **RECOMMENDED**, **MAY**, and **OPTIONAL** in this document are to
be interpreted as described in RFC 2119 / RFC 8174 when, and only when,
they appear in all capitals.

### 1.2. Terminology

- **Resource**: a URL string (e.g. `example.com/page`). Fossil Web treats
  URLs as opaque identifiers; it does not fetch them.
- **Fossil**: one recorded version of a resource, or a tombstone marking
  its withdrawal. Fossils are immutable once appended.
- **Fossilise**: to append a fossil recording a resource's content at a
  stated time.
- **Store**: an append-only sequence of fossils, globally ordered, with a
  hash chain over the whole sequence.
- **Resolve**: to answer "what did this resource contain at time T?" with
  the latest fossil at or before T.
- **Tombstone**: a fossil with no content, recording that a resource was
  withdrawn at a stated time, optionally with a reason.
- **Snapshot size**: the length of a fossil's full content. **Stored
  size**: the bytes actually kept after delta encoding (§6).

## 2. Fossil format

A fossil is a record with the following fields:

| Field          | Type    | Meaning |
|----------------|---------|---------|
| `seq`          | int     | Global monotonic sequence number, starting at 1. Defines chain order. |
| `url`          | string  | The resource identifier. |
| `timestamp`    | datetime| Time the version is claimed to be from; timezone-aware, normalised to UTC. |
| `content_hash` | string  | Lowercase hex SHA-256 of the full content bytes (of the empty byte string for a tombstone). |
| `prev_hash`    | string  | `fossil_hash` of the previous fossil in the global chain; `""` for the first fossil. |
| `fossil_hash`  | string  | Hash-chain link, computed as in §4. |
| `content_type` | string  | Media type of the content (default `text/html`). |
| `tombstone`    | bool    | True if this fossil records a withdrawal (§7). |
| `reason`       | string  | Free-text reason; meaningful mainly for tombstones, may be empty. |
| `stored_size`  | int     | Bytes actually stored for this fossil after delta encoding (§6). |
| `snapshot_size`| int     | Length of the full content (`len(content)`; 0 for a tombstone). |

The stored (delta-encoded) payload is an implementation detail of the
store and MUST NOT be exposed as part of the fossil record; consumers see
reconstructed content, never the delta. Reconstruction MUST be byte-exact:
resolving a fossil returns precisely the bytes that were fossilised.

### 2.1. Fossilising rules

1. Content MAY be supplied as bytes or as a string (encoded UTF-8). The
   timestamp MAY be supplied as an aware datetime or an ISO-8601 string;
   if omitted, the current UTC time is used. A naive datetime is assumed
   to be UTC (§5.2).
2. If the new content is identical to the latest fossil of the same URL,
   no new fossil is appended; the existing latest fossil is returned.
   Re-fossilising unchanged content is therefore idempotent.
3. Timestamps for a given URL MUST be non-decreasing. Fossilising a
   version earlier than that URL's latest fossil is an error: the past
   cannot be inserted after the fact. (Different URLs are independent;
   the global chain order is append order, `seq`.)
4. A fossil, once appended, MUST NOT be modified or removed by any
   operation in this specification. There is no update and no delete;
   there is only append, including appending a tombstone.

### 2.2. Persistence

The reference store persists as a JSON Lines (JSONL) append-only file: one
JSON object per fossil, in `seq` order, including the encoded payload
(base64) needed for reconstruction. Appending a fossil appends a line;
existing lines are never rewritten. Loading a store replays the file and
SHOULD verify the chain (§4.1) before serving resolutions from it. The
file format is part of the interoperability surface; the in-memory API is
defined by the repository's `CONTRACT.md`.

## 3. Resolution semantics

`resolve(url, at)` returns the latest fossil of `url` whose timestamp is
less than or equal to `at`; `at` omitted means the latest fossil overall.
The result carries the fossil, its reconstructed content (bytes and, for
text, decoded text), the requested time, whether the match is **exact**
(the fossil's timestamp equals the requested time) or the nearest earlier
version, and whether the fossil is a tombstone.

- If no fossil exists at or before the requested time, resolution MUST
  fail with a not-found error. A store MUST NOT invent the past: "we have
  no record from before March" is an answer; a fabricated or
  later-substituted version is not.
- If the latest fossil at or before `at` is a tombstone, resolution
  returns a tombstone resolution: the resource was withdrawn at that
  point. Earlier times still resolve to the earlier content. History is
  never rewritten by a withdrawal.
- `history(url)` returns all fossils of a URL in ascending time/`seq`
  order.
- `diff(url, t1, t2)` resolves both times and produces a unified diff of
  the two contents, with counts of added and removed lines and the two
  fossil hashes, so a diff is itself pinned to exact versions.

## 4. Hash chain

Each fossil's `fossil_hash` is the lowercase hex SHA-256 of the UTF-8
encoding of:

```
prev_hash "|" url "|" timestamp_iso "|" content_hash "|" tombstone
```

where `prev_hash` is the previous fossil's `fossil_hash` in the global
chain (`""` for the first fossil), `timestamp_iso` is the fossil's
timestamp in ISO-8601 UTC form, and `tombstone` is the boolean rendered
consistently by the implementation (`True`/`False` in the reference).
`content_hash` is the SHA-256 of the content itself, so the chain binds
content, identity, time, and position.

### 4.1. Verification

`verify()` walks the chain in `seq` order and checks, for every fossil:
the `prev_hash` linkage, the recomputed `fossil_hash`, and that the
reconstructed content hashes to `content_hash`. It reports success or the
list of integrity errors found. Any edit, deletion, insertion, or
reordering of recorded fossils is detected by this walk — *provided the
verifier has a trustworthy copy of at least the chain head hash to
compare against* (see §10.4: a chain proves internal consistency, not
that the whole chain was not replaced).

## 5. Time addressing

### 5.1. Address syntax

A time address appends `@` and a time to a resource identifier:

```
time-address = resource "@" time
resource     = <opaque URL string, e.g. "example.com/page">
time         = date / date-time        ; ISO-8601
date         = YYYY "-" MM "-" DD      ; e.g. 2026-12-12
date-time    = <ISO-8601 date-time>    ; e.g. 2026-12-12T14:30:00Z
```

Examples:

- `example.com/page@2026-12-12` — the version current at the **end of
  that day, UTC** (23:59:59.999999 UTC). A date names a whole day, and a
  citation to "the page on 2026-12-12" most naturally means the last
  version of that day.
- `example.com/page@2026-12-12T14:30:00Z` — the version current at that
  instant.
- `example.com/page` — no `@`: the latest fossil.

Parsing an address yields `(url, datetime)` or `(url, None)` when no `@`
is present. The `@` separator is the **last** `@` in the string that
introduces a parseable time; implementations MUST document how they treat
resources that themselves contain `@` (the reference splits on the last
`@`). Resolution of an address is exactly `resolve(url, at)` (§3),
including the not-found rule: an address dated before the first fossil
does not resolve.

### 5.2. Time parsing

`parse_time` accepts a datetime or an ISO-8601 string and returns a
timezone-aware UTC datetime:

- A date-only string means **end of day UTC** (consistent with §5.1).
- A naive datetime (no offset) is assumed to be UTC. This is a
  convenience, and a footgun: callers in other timezones MUST supply an
  offset.
- An offset-aware value is converted to UTC.

Timestamps are *claims* made by whoever fossilised the version (§10.2);
the format makes them unambiguous, not true.

## 6. Delta encoding

Storing every version in full is the simplest model and the most
expensive. A store therefore keeps each fossil's content **delta-encoded
against the previous fossil of the same URL**:

- For UTF-8 text, a line-based delta: only changed lines (and their
  positions) are stored.
- For binary content, or whenever the delta would be larger than the
  compressed full content, a zlib-compressed full copy is stored instead.
  The store MUST choose whichever representation is smaller; a delta MUST
  never make storage worse than the fallback.
- The first fossil of a URL has no predecessor and is stored as a
  (compressed) full copy.

`stored_size` records the bytes actually kept; `snapshot_size` records
the full content length. Store statistics report both sums and their
ratio (`stored_bytes / snapshot_bytes`). This accounting is the basis of
the benchmark in `bench/` and MUST reflect real stored bytes, not an
estimate.

Delta encoding is a storage optimisation only. It MUST NOT change
resolution semantics, and reconstruction MUST be byte-exact for every
fossil, including after save/load round-trips. Note the dependency it
creates: reconstructing version *n* may require the chain of deltas back
to a full copy, so losing or corrupting one payload can make later
versions of that URL unreconstructable — which `verify()` will detect,
but cannot repair (§11).

## 7. Tombstones

A tombstone fossil records that a resource was withdrawn at a stated
time, with an optional human-readable `reason`. It has no content
(`snapshot_size` 0, `content_hash` of the empty byte string) and
participates in the hash chain like any other fossil.

- Resolving at or after a tombstone (and before any later fossil)
  returns a tombstone resolution: "withdrawn", with the reason — not the
  old content, and not a silent not-found.
- Resolving before the tombstone still returns the earlier content.
- A resource MAY be fossilised again after a tombstone (it came back);
  the tombstone remains in history between the two lives.
- A tombstone is itself permanent. There is no un-tombstoning; there is
  only a later fossil.

A tombstone is a *statement*, not an erasure. §9 states this plainly,
because it matters.

## 8. Storage growth — the honest arithmetic

Append-only storage **grows forever**. Delta encoding changes the rate,
not the direction:

- Every fossil adds at least its record, hashes, and delta. A resource
  edited daily for a decade is ~3,650 fossils, and the store keeps all
  of them. There is no garbage collection in this specification, because
  "which versions may we forget?" is precisely the question Fossil Web
  exists to answer with "none, silently."
- The compression ratio depends entirely on edit size. Small edits to a
  large page delta-encode to almost nothing; the benchmark's synthetic
  site (many versions, small edits, occasional rewrites, one binary
  asset) shows a favourable ratio for exactly that workload. A site that
  rewrites every page daily, or serves mostly binary media that changes
  wholesale, gets a ratio near 1.0 — delta encoding cannot compress
  entropy, and random or already-compressed binary (images, video,
  archives) barely deltas at all.
- Occasional full rewrites are stored near-full-size. The benchmark
  includes them deliberately so the headline ratio is not cherry-picked.
- Metadata overhead is real: hashes, timestamps, and JSONL framing cost
  bytes per fossil regardless of content size. For tiny resources edited
  often, metadata can exceed content. `stored_bytes` accounting (§6)
  covers stored payload; operators should budget for record overhead on
  top.

Anyone deploying this model SHOULD publish their retention reality —
"we keep everything, forever, and here is the growth curve" — rather
than implying the problem away. The benchmark exists to make that curve
concrete for one labelled synthetic workload, not to promise a ratio.

## 9. Legal deletion: tombstone ≠ erasure

This is the sharpest tension in the design, and this specification does
not resolve it; it states it.

**A tombstone is not erasure.** Fossilising a tombstone withdraws a
resource from resolution at and after that time, but the earlier fossils
— the actual bytes — remain in the store and remain resolvable at earlier
times. Anyone who can resolve `example.com/page@2026-01-01` can still
read what the tombstone "removed."

That collides head-on with legal regimes that require actual deletion:
the right to erasure (e.g. GDPR Article 17), court-ordered takedowns,
defamation and privacy remedies, copyright removal, and the plain human
need to retract something harmful that was published by mistake. An
append-only store that can never delete is, in those situations, not a
feature but a liability — and "the protocol forbids deletion" is not a
legal defence available to an operator.

What this specification does and does not claim:

- It **does** provide visible, timestamped withdrawal with a stated
  reason, which is more accountable than silent disappearance.
- It **does not** provide erasure, redaction, or crypto-shredding. No
  operation here destroys content. Operators with deletion obligations
  MUST NOT treat a tombstone as compliance.
- An operator who is legally compelled to erase content would have to
  break the model: physically remove payloads, which breaks the hash
  chain and makes `verify()` fail at that point, loudly. That loudness
  is arguably the right failure mode — erasure, when it must happen,
  should be detectable and attributable rather than silent — but it is
  outside this specification, and any such mechanism (redaction proofs,
  per-fossil encryption keys whose destruction renders content
  unrecoverable while keeping hashes verifiable) is future work that
  would need its own legal and security analysis.
- Do not fossilise content you may later be obliged to erase — personal
  data, credentials, other people's private material — on the assumption
  that a tombstone will fix it. It will not.

## 10. Security considerations

### 10.1. Poisoning: who may fossilise?

This specification defines no authentication or authorisation. Whoever
can append to a store can fossilise anything under any URL: a fake
version of someone else's page, backdated claims (subject to §2.1 rule 3
per URL, but a *first* fossil can claim any time), or a tombstone
withdrawing a resource they do not own. The hash chain proves the store
was not altered *after* appending; it says nothing about whether an
append was legitimate.

Deployments MUST therefore control append access as a policy matter
outside this specification: authenticated submitters, per-URL ownership
proof (e.g. control of the origin), rate limits, and review. A public,
unauthenticated, append-anything fossil store would be a spam and
impersonation machine with excellent integrity guarantees about the spam.

### 10.2. Clock trust

A fossil's timestamp is asserted by the fossiliser, not proven. The
store enforces per-URL monotonicity, so history cannot be inserted into
the middle, but the *first* fossil of a URL can claim to be from 1999,
and every fossil's claimed time can be skewed by a dishonest or broken
clock. Time addressing is therefore only as trustworthy as the
fossilisers and the store's append policy. Stronger designs would anchor
chain heads in an external timestamping service or transparency log; this
specification does not, and consumers MUST NOT treat a fossil timestamp
as proof of existence at that time without such an anchor.

### 10.3. Content trust

Fossilised content is untrusted bytes. Resolving and rendering it is
rendering arbitrary third-party HTML: script execution, tracking,
phishing lookalikes, and malicious downloads are all possible. Consumers
MUST sandbox rendered fossils (no script execution, or an isolated
origin), MUST NOT serve fossils from a trusted origin as if they were
first-party content, and SHOULD label fossil content with its claimed
time and source. The demo in `web/` is a labelled simulation with
embedded examples for exactly this reason.

### 10.4. Chain replacement and rollback

The hash chain detects *modification* of a store you already trust a
head hash for. It does not detect wholesale replacement: an attacker who
controls the store can rebuild an entirely different chain from genesis
and it will verify perfectly against itself. Likewise, truncating the
chain (rolling back to an earlier head) verifies cleanly. Defence
requires pinning or publishing head hashes somewhere the attacker does
not control — signed checkpoints, a transparency log, or gossip among
mirrors. None of that is in this specification; `verify()` alone MUST
NOT be presented as proof against a malicious operator.

### 10.5. Availability and resource exhaustion

Append-only means an attacker with append access can grow the store
without bound (huge contents, endless versions, incompressible binary).
Delta encoding does not help against deliberately random payloads.
Deployments need size limits, quotas, and rate limits. Conversely,
because reconstruction may depend on delta chains (§6), the store is a
single point of fragility for history: backups and mirrors are an
operational requirement, not an enhancement.

### 10.6. Privacy

Fossils preserve what pages said, including things their authors later
regretted, and history/diff make changes conspicuous. That is the point,
and also a privacy hazard (§9). Resolution logs, if kept, reveal who
asked about which version of what, when. Operators SHOULD minimise such
logging.

## 11. Honest limits

- **Not a standard.** Not IETF, not W3C, not anyone's. A research
  example with an RFC-shaped document.
- **No wire protocol, crawling, or hosting.** Fossil Web records what it
  is given; it does not fetch the web, and a fossil is only as complete
  as whoever fossilised it. Subresources (images, scripts, stylesheets)
  are separate URLs and must be fossilised separately to be preserved;
  this specification does not bundle a page with its assets.
- **No signatures.** Fossils are hash-linked but not signed; authorship
  of a fossil is not authenticated (§10.1, §10.4).
- **No erasure.** See §9. This is a deliberate, stated limitation, not
  an oversight.
- **No compaction or forgetting.** Storage grows forever (§8). Cold
  storage tiering is an operational choice; dropping fossils is not
  available.
- **Single-store model.** Replication, federation, merge of divergent
  chains, and conflict resolution between stores are undefined.
- **Timestamps are claims.** See §10.2.
- **Delta fragility.** Corruption in a delta chain can block
  reconstruction of later versions of that URL; verification detects,
  nothing repairs.
- **Scale is unproven.** The reference implementation is a Python
  standard-library store with a JSONL file; the benchmark measures
  in-process resolution on one machine with a synthetic site. Nothing
  here demonstrates internet-scale performance, and the benchmark's
  numbers MUST NOT be quoted as if they do.

## 12. IANA considerations

None. No registries, media types, or URI schemes are requested. The `@`
time-address syntax is a convention of this document, not a registered
URI scheme, and may collide with userinfo syntax in full URLs; see §5.1.

## 13. References

- RFC 2119, "Key words for use in RFCs to Indicate Requirement Levels."
- RFC 8174, "Ambiguity of Asserted Uppercase in RFC 2119 Key Words."
- RFC 3339, "Date and Time on the Internet: Timestamps."
- FIPS PUB 180-4, "Secure Hash Algorithm (SHA-256)."
- Regulation (EU) 2016/679 (GDPR), Article 17, "Right to erasure" —
  cited in §9 as an example of a deletion obligation this design does
  not satisfy.

## Appendix A. Worked example

```
fossilise("example.com/page", "<h1>Hello</h1>", at="2026-01-01T09:00:00Z")
fossilise("example.com/page", "<h1>Hello, world</h1>", at="2026-06-01T09:00:00Z")
fossilise_tombstone("example.com/page", at="2026-12-01T09:00:00Z",
                    reason="site retired")

resolve_address("example.com/page@2026-03-01")  -> "<h1>Hello</h1>"
resolve_address("example.com/page@2026-12-12")  -> tombstone, "site retired"
resolve_address("example.com/page@2025-12-31")  -> not found (no invented past)
diff("example.com/page", "2026-01-01", "2026-06-01")
    -> unified diff, +1/-1 lines, pinned to the two fossil hashes
```

---

*Fossil Web is a research example. If you need actual erasure, actual
authentication, or actual scale, this specification is honest that it
does not provide them.*
