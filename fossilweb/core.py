"""Fossil Web core store (Slice A).

Append-only web: every resource version is fossilised, URLs are
time-addressable (``example.com/page@2026-12-12``), nothing silently
changes, and diffs between fossils are available.

Design notes
------------
* Hash chain: fossils form one global chain in ``seq`` order. Each
  fossil's ``fossil_hash`` is the sha256 hex digest of the UTF-8 string
  ``prev_hash|url|iso|content_hash|tombstone`` where ``iso`` is the
  fossil timestamp in UTC ISO-8601 (``datetime.isoformat()``) and
  ``tombstone`` is the literal ``true`` or ``false``. ``prev_hash`` is
  the previous fossil's ``fossil_hash`` (``""`` for the first fossil).
  ``content_hash`` is the sha256 hex digest of the raw content bytes.
* Delta storage: content is stored delta-encoded against the previous
  fossil of the same URL when it is UTF-8 text (line-based copy/literal
  ops, zlib-compressed). Binary content, a first fossil, or a delta
  that is not smaller than a zlib-compressed full copy falls back to
  storing the full content zlib-compressed. Reconstruction is
  byte-exact. ``stored_size`` is the length of the stored payload
  (including its one-byte format prefix); ``snapshot_size`` is
  ``len(content)``. The store keeps only the latest content per URL in
  memory as a working cache for the next delta; archive payloads are
  the delta/full encodings, and :meth:`FossilStore.verify` reconstructs
  from those payloads, ignoring the cache.
* Time addressing: a date-only time means end of day UTC
  (23:59:59.999999), so ``page@2026-12-12`` resolves to the latest
  fossil taken on or before that day. Naive datetimes are assumed UTC.
* Tombstones are ordinary fossils with empty content and
  ``tombstone=True``; history is never rewritten, earlier fossils still
  resolve, and fossilising content again afterwards resurrects the URL.
* Persistence is JSONL: one JSON object per fossil, in ``seq`` order,
  with the stored payload base64-encoded. Loading re-verifies the hash
  chain and every content hash and refuses a tampered file.

Python standard library only; compatible with Python 3.10 and 3.12.
"""

from __future__ import annotations

import base64
import binascii
import difflib
import hashlib
import json
import os
import re
import threading
import zlib
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

__all__ = [
    "FossilStore",
    "Fossil",
    "Resolution",
    "DiffResult",
    "FossilError",
    "FossilNotFound",
    "IntegrityError",
    "parse_address",
    "parse_time",
]

UTC = timezone.utc

TimeLike = Union[datetime, date, str, None]
ContentLike = Union[bytes, bytearray, memoryview, str]


class FossilError(Exception):
    """Base error for all Fossil Web failures."""


class FossilNotFound(FossilError):
    """No fossil exists at or before the requested time.

    The past is never invented: resolving before the first fossil of a
    URL (or an unknown URL) raises this instead of guessing.
    """


class IntegrityError(FossilError):
    """Stored data failed hash-chain or content-hash verification."""


# ---------------------------------------------------------------------------
# Time parsing / time addressing
# ---------------------------------------------------------------------------

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A suffix that looks like an attempted date/datetime after "@". If it
# matches this but does not parse, it is an error rather than part of
# the URL -- silently treating "page@2026-13-99" as a URL would hide a
# typo in a time address.
_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ].*)?$", re.DOTALL)


def _end_of_day(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59, 999999), tzinfo=UTC)


def parse_time(value: Union[datetime, date, str]) -> datetime:
    """Parse ``value`` into an aware UTC datetime.

    Accepts an aware or naive :class:`datetime` (naive is assumed UTC),
    a :class:`date` (end of day UTC), an ISO-8601 datetime string
    (``Z`` suffix and numeric offsets accepted; naive assumed UTC), or
    a date-only string ``YYYY-MM-DD`` (end of day UTC, so a date
    address includes everything fossilised that day).

    Raises :class:`FossilError` for anything else.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return _end_of_day(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise FossilError("empty time string")
        if _DATE_ONLY_RE.match(text):
            try:
                return _end_of_day(date.fromisoformat(text))
            except ValueError as exc:
                raise FossilError("invalid date: %r" % value) from exc
        iso = text
        if iso[-1:] in ("Z", "z"):
            iso = iso[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(iso)
        except ValueError as exc:
            raise FossilError("invalid ISO-8601 time: %r" % value) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    raise FossilError(
        "time must be a datetime, date, or ISO-8601 string, got %s"
        % type(value).__name__
    )


def parse_address(address: str) -> Tuple[str, Optional[datetime]]:
    """Split a time address into ``(url, requested_time_or_None)``.

    ``"example.com/page@2026-12-12"`` -> ``("example.com/page",
    end-of-day UTC)``. A full ISO-8601 datetime after the ``@`` is also
    accepted. With no time suffix the result is ``(url, None)`` meaning
    "latest". An ``@`` whose suffix is not date-like (for example in
    ``user@example.com``) is part of the URL, not a time separator; a
    date-like suffix that does not parse raises :class:`FossilError`.
    """
    if not isinstance(address, str) or not address.strip():
        raise FossilError("address must be a non-empty string")
    text = address.strip()
    if "@" not in text:
        return text, None
    url, _, suffix = text.rpartition("@")
    suffix = suffix.strip()
    if not _DATE_LIKE_RE.match(suffix):
        return text, None
    if not url.strip():
        raise FossilError("time address has no URL: %r" % address)
    return url.strip(), parse_time(suffix)


# ---------------------------------------------------------------------------
# Public value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Fossil:
    """One fossilised version of a resource. Immutable.

    The raw stored (delta-encoded) payload is deliberately not exposed;
    use :meth:`FossilStore.resolve` to get content back.
    """

    seq: int
    url: str
    timestamp: datetime
    content_hash: str
    prev_hash: str
    fossil_hash: str
    content_type: str
    tombstone: bool
    reason: str
    stored_size: int
    snapshot_size: int


@dataclass(frozen=True)
class Resolution:
    """Result of resolving a URL at a point in time."""

    fossil: Fossil
    content: bytes
    requested_at: Optional[datetime]
    exact: bool
    tombstone: bool

    @property
    def text(self) -> str:
        """Content decoded as UTF-8, replacing undecodable bytes.

        Never raises, so binary fossils can still be inspected; use
        :attr:`content` for the byte-exact value.
        """
        return self.content.decode("utf-8", errors="replace")

    def __repr__(self) -> str:  # keep large content out of logs
        return (
            "Resolution(url=%r, seq=%d, requested_at=%r, exact=%r, "
            "tombstone=%r, content=<%d bytes>)"
            % (
                self.fossil.url,
                self.fossil.seq,
                self.requested_at,
                self.exact,
                self.tombstone,
                len(self.content),
            )
        )


@dataclass(frozen=True)
class DiffResult:
    """Line diff between two fossils of one URL.

    ``from_hash``/``to_hash`` are the *content* hashes of the two
    fossils. ``unified`` is a unified diff (empty when identical);
    ``added``/``removed`` count added/removed lines. Binary content is
    decoded with replacement characters for display, so a binary diff
    is indicative, not byte-exact.
    """

    unified: str
    added: int
    removed: int
    from_hash: str
    to_hash: str


# ---------------------------------------------------------------------------
# Delta encoding
#
# Payload = one prefix byte + zlib stream.
#   b"F" + zlib(content)                       full copy
#   b"D" + zlib(op-stream)                     delta vs previous fossil
# Op-stream (unsigned LEB128 varints):
#   "C" varint(start) varint(count)            copy prev lines[start:start+count]
#   "L" varint(num_lines) (varint(len) bytes)* literal new lines
# Lines are split with bytes.splitlines(keepends=True), so joining the
# selected lines reproduces the content byte-exactly, including CRLF,
# a missing final newline, and empty content.
# ---------------------------------------------------------------------------

_FULL = b"F"
_DELTA = b"D"


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


class _Reader:
    """Bounds-checked cursor over a delta op-stream."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def exhausted(self) -> bool:
        return self._pos >= len(self._data)

    def read_byte(self) -> bytes:
        if self._pos >= len(self._data):
            raise IntegrityError("truncated delta payload")
        byte = self._data[self._pos : self._pos + 1]
        self._pos += 1
        return byte

    def read_varint(self) -> int:
        result = 0
        shift = 0
        while True:
            if self._pos >= len(self._data):
                raise IntegrityError("truncated delta payload")
            byte = self._data[self._pos]
            self._pos += 1
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7
            if shift > 63:
                raise IntegrityError("delta varint too large")

    def read_bytes(self, length: int) -> bytes:
        end = self._pos + length
        if length < 0 or end > len(self._data):
            raise IntegrityError("truncated delta payload")
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk


def _is_text(content: bytes) -> bool:
    if b"\x00" in content:
        return False
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _encode_full(content: bytes) -> bytes:
    return _FULL + zlib.compress(content, 9)


def _encode_delta(prev_content: bytes, content: bytes) -> bytes:
    prev_lines = prev_content.splitlines(keepends=True)
    new_lines = content.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(
        None, prev_lines, new_lines, autojunk=False
    )
    ops = bytearray()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ops += b"C"
            ops += _encode_varint(i1)
            ops += _encode_varint(i2 - i1)
        elif tag in ("insert", "replace"):
            literal = new_lines[j1:j2]
            ops += b"L"
            ops += _encode_varint(len(literal))
            for line in literal:
                ops += _encode_varint(len(line))
                ops += line
        # "delete": emit nothing; those prev lines simply do not appear.
    return _DELTA + zlib.compress(bytes(ops), 9)


def _encode_payload(
    prev_content: Optional[bytes], content: bytes
) -> Tuple[bytes, str]:
    """Return ``(payload, encoding)``; delta only when it actually wins."""
    full = _encode_full(content)
    if prev_content is None or not _is_text(content) or not _is_text(prev_content):
        return full, "full"
    delta = _encode_delta(prev_content, content)
    if len(delta) < len(full):
        return delta, "delta"
    return full, "full"


def _apply_payload(payload: bytes, prev_content: Optional[bytes]) -> bytes:
    """Reconstruct content from a stored payload.

    Raises :class:`IntegrityError` on any malformed payload.
    """
    if not payload:
        raise IntegrityError("empty stored payload")
    prefix, body = payload[:1], payload[1:]
    try:
        raw = zlib.decompress(body)
    except zlib.error as exc:
        raise IntegrityError("stored payload does not decompress") from exc
    if prefix == _FULL:
        return raw
    if prefix != _DELTA:
        raise IntegrityError("unknown stored payload format: %r" % prefix)
    if prev_content is None:
        raise IntegrityError("delta payload has no base fossil")
    prev_lines = prev_content.splitlines(keepends=True)
    reader = _Reader(raw)
    out_lines: List[bytes] = []
    while not reader.exhausted():
        op = reader.read_byte()
        if op == b"C":
            start = reader.read_varint()
            count = reader.read_varint()
            if start + count > len(prev_lines):
                raise IntegrityError("delta copy range out of bounds")
            out_lines.extend(prev_lines[start : start + count])
        elif op == b"L":
            for _ in range(reader.read_varint()):
                out_lines.append(reader.read_bytes(reader.read_varint()))
        else:
            raise IntegrityError("unknown delta op: %r" % op)
    return b"".join(out_lines)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fossil_hash(
    prev_hash: str,
    url: str,
    timestamp: datetime,
    content_hash: str,
    tombstone: bool,
) -> str:
    material = "|".join(
        [
            prev_hash,
            url,
            timestamp.astimezone(UTC).isoformat(),
            content_hash,
            "true" if tombstone else "false",
        ]
    )
    return _sha256_hex(material.encode("utf-8"))


@dataclass
class _Record:
    """Internal archive entry: public fossil plus its stored payload."""

    fossil: Fossil
    payload: bytes
    encoding: str  # "full" | "delta"
    base_seq: Optional[int]  # previous fossil of same URL, if any


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class FossilStore:
    """An append-only store of fossils, in memory with JSONL persistence.

    Thread-safe for concurrent use within one process (a re-entrant
    lock guards every operation).
    """

    def __init__(self) -> None:
        self._records: List[_Record] = []
        self._by_url: Dict[str, List[_Record]] = {}
        # Working cache: latest reconstructed content per URL, used as
        # the delta base for the next fossil. Archive storage is the
        # per-record payload; verify() ignores this cache.
        self._latest_content: Dict[str, bytes] = {}
        self._lock = threading.RLock()

    # -- validation helpers -------------------------------------------------

    @staticmethod
    def _check_url(url: str) -> str:
        if not isinstance(url, str) or not url.strip():
            raise FossilError("url must be a non-empty string")
        return url.strip()

    @staticmethod
    def _check_content(content: ContentLike) -> bytes:
        if isinstance(content, str):
            return content.encode("utf-8")
        if isinstance(content, (bytes, bytearray, memoryview)):
            return bytes(content)
        raise FossilError(
            "content must be bytes or str, got %s" % type(content).__name__
        )

    def _check_timestamp(self, url: str, at: TimeLike) -> datetime:
        timestamp = datetime.now(UTC) if at is None else parse_time(at)
        history = self._by_url.get(url)
        if history and timestamp < history[-1].fossil.timestamp:
            raise FossilError(
                "timestamps for %r must be non-decreasing: %s is before "
                "latest fossil at %s"
                % (
                    url,
                    timestamp.isoformat(),
                    history[-1].fossil.timestamp.isoformat(),
                )
            )
        return timestamp

    # -- writing --------------------------------------------------------------

    def fossilise(
        self,
        url: str,
        content: ContentLike,
        at: TimeLike = None,
        content_type: str = "text/html",
    ) -> Fossil:
        """Fossilise ``content`` as a new version of ``url``.

        ``at`` is a datetime, an ISO-8601 string, or ``None`` for now
        (UTC). If the content is identical to the latest fossil of the
        same URL, no new fossil is created and the latest fossil is
        returned. Timestamps per URL must be non-decreasing; an earlier
        ``at`` raises :class:`FossilError` (checked before dedupe, so a
        backdated re-fossilise is an error, not a silent no-op).
        """
        url = self._check_url(url)
        data = self._check_content(content)
        if not isinstance(content_type, str) or not content_type.strip():
            raise FossilError("content_type must be a non-empty string")
        with self._lock:
            timestamp = self._check_timestamp(url, at)
            history = self._by_url.get(url, [])
            latest = history[-1].fossil if history else None
            content_hash = _sha256_hex(data)
            if (
                latest is not None
                and not latest.tombstone
                and latest.content_hash == content_hash
            ):
                return latest
            return self._append(
                url=url,
                data=data,
                timestamp=timestamp,
                content_type=content_type.strip(),
                tombstone=False,
                reason="",
                content_hash=content_hash,
            )

    def fossilise_tombstone(
        self, url: str, at: TimeLike = None, reason: str = ""
    ) -> Fossil:
        """Fossilise a withdrawal (tombstone) for ``url``.

        Resolving at or after the tombstone yields a tombstone
        resolution with empty content; earlier fossils still resolve.
        A tombstone is not erasure: history is preserved. Repeating a
        tombstone with the same reason is a no-op returning the
        existing tombstone; a different reason records a new fossil.
        Fossilising content afterwards resurrects the URL.
        """
        url = self._check_url(url)
        if not isinstance(reason, str):
            raise FossilError("reason must be a string")
        with self._lock:
            timestamp = self._check_timestamp(url, at)
            history = self._by_url.get(url, [])
            latest = history[-1].fossil if history else None
            if (
                latest is not None
                and latest.tombstone
                and latest.reason == reason
            ):
                return latest
            content_type = latest.content_type if latest else "text/plain"
            return self._append(
                url=url,
                data=b"",
                timestamp=timestamp,
                content_type=content_type,
                tombstone=True,
                reason=reason,
                content_hash=_sha256_hex(b""),
            )

    def _append(
        self,
        url: str,
        data: bytes,
        timestamp: datetime,
        content_type: str,
        tombstone: bool,
        reason: str,
        content_hash: str,
    ) -> Fossil:
        history = self._by_url.setdefault(url, [])
        prev_same_url = history[-1] if history else None
        prev_content = self._latest_content.get(url) if prev_same_url else None
        payload, encoding = _encode_payload(prev_content, data)
        prev_hash = self._records[-1].fossil.fossil_hash if self._records else ""
        fossil = Fossil(
            seq=len(self._records) + 1,
            url=url,
            timestamp=timestamp,
            content_hash=content_hash,
            prev_hash=prev_hash,
            fossil_hash=_fossil_hash(
                prev_hash, url, timestamp, content_hash, tombstone
            ),
            content_type=content_type,
            tombstone=tombstone,
            reason=reason,
            stored_size=len(payload),
            snapshot_size=len(data),
        )
        record = _Record(
            fossil=fossil,
            payload=payload,
            encoding=encoding,
            base_seq=prev_same_url.fossil.seq if prev_same_url else None,
        )
        self._records.append(record)
        history.append(record)
        self._latest_content[url] = data
        return fossil

    # -- reading --------------------------------------------------------------

    def _reconstruct(self, record: _Record) -> bytes:
        """Rebuild a fossil's content from stored payloads (no cache)."""
        chain: List[_Record] = []
        for candidate in self._by_url[record.fossil.url]:
            chain.append(candidate)
            if candidate is record:
                break
        content: Optional[bytes] = None
        for entry in chain:
            content = _apply_payload(entry.payload, content)
        assert content is not None  # chain always contains `record`
        return content

    def resolve(self, url: str, at: TimeLike = None) -> Resolution:
        """Resolve ``url`` to the latest fossil at or before ``at``.

        ``at=None`` means the latest fossil overall. A date-only ``at``
        means end of that day UTC. Raises :class:`FossilNotFound` if no
        fossil exists at or before the requested time.
        """
        url = self._check_url(url)
        requested_at = None if at is None else parse_time(at)
        with self._lock:
            history = self._by_url.get(url, [])
            chosen: Optional[_Record] = None
            for record in history:
                if requested_at is None or record.fossil.timestamp <= requested_at:
                    chosen = record
                else:
                    break
            if chosen is None:
                when = (
                    "any time"
                    if requested_at is None
                    else requested_at.isoformat()
                )
                raise FossilNotFound(
                    "no fossil of %r at or before %s" % (url, when)
                )
            content = self._reconstruct(chosen)
            exact = (
                requested_at is None
                or chosen.fossil.timestamp == requested_at
            )
            return Resolution(
                fossil=chosen.fossil,
                content=content,
                requested_at=requested_at,
                exact=exact,
                tombstone=chosen.fossil.tombstone,
            )

    def resolve_address(self, address: str) -> Resolution:
        """Resolve a time address such as ``example.com/page@2026-12-12``."""
        url, requested_at = parse_address(address)
        return self.resolve(url, at=requested_at)

    def history(self, url: str) -> List[Fossil]:
        """All fossils of ``url``, ascending by time/seq (``[]`` if none)."""
        url = self._check_url(url)
        with self._lock:
            return [record.fossil for record in self._by_url.get(url, [])]

    def diff(self, url: str, t1: TimeLike, t2: TimeLike) -> DiffResult:
        """Unified line diff between the fossils of ``url`` at ``t1``/``t2``.

        Each time resolves like :meth:`resolve` (latest fossil at or
        before it); a tombstone diffs as empty content.
        """
        url = self._check_url(url)
        with self._lock:
            before = self.resolve(url, at=t1)
            after = self.resolve(url, at=t2)
            from_lines = before.text.splitlines()
            to_lines = after.text.splitlines()
            from_label = "%s@%s" % (url, before.fossil.timestamp.isoformat())
            to_label = "%s@%s" % (url, after.fossil.timestamp.isoformat())
            diff_lines = list(
                difflib.unified_diff(
                    from_lines,
                    to_lines,
                    fromfile=from_label,
                    tofile=to_label,
                    lineterm="",
                )
            )
            added = removed = 0
            # The first two lines are the ---/+++ headers; count the
            # rest positionally so content lines starting with '+' or
            # '-' are still counted correctly.
            for line in diff_lines[2:]:
                if line.startswith("+"):
                    added += 1
                elif line.startswith("-"):
                    removed += 1
            unified = "\n".join(diff_lines)
            if unified:
                unified += "\n"
            return DiffResult(
                unified=unified,
                added=added,
                removed=removed,
                from_hash=before.fossil.content_hash,
                to_hash=after.fossil.content_hash,
            )

    # -- integrity / stats ------------------------------------------------------

    def verify(self) -> Tuple[bool, List[str]]:
        """Verify hash-chain and content-hash integrity.

        Reconstructs every fossil from its stored payload (ignoring the
        in-memory cache) and checks sequence numbering, the global
        ``prev_hash`` chain, each ``fossil_hash``, each
        ``content_hash``, stored/snapshot sizes, and per-URL timestamp
        monotonicity. Returns ``(ok, errors)``.
        """
        with self._lock:
            errors: List[str] = []
            prev_hash = ""
            current_content: Dict[str, Optional[bytes]] = {}
            last_timestamp: Dict[str, datetime] = {}
            for index, record in enumerate(self._records):
                fossil = record.fossil
                label = "seq %d (%s)" % (fossil.seq, fossil.url)
                if fossil.seq != index + 1:
                    errors.append(
                        "%s: seq out of order, expected %d"
                        % (label, index + 1)
                    )
                if fossil.prev_hash != prev_hash:
                    errors.append("%s: prev_hash does not match chain" % label)
                expected_hash = _fossil_hash(
                    fossil.prev_hash,
                    fossil.url,
                    fossil.timestamp,
                    fossil.content_hash,
                    fossil.tombstone,
                )
                if fossil.fossil_hash != expected_hash:
                    errors.append("%s: fossil_hash mismatch" % label)
                if fossil.stored_size != len(record.payload):
                    errors.append("%s: stored_size mismatch" % label)
                previous_ts = last_timestamp.get(fossil.url)
                if previous_ts is not None and fossil.timestamp < previous_ts:
                    errors.append(
                        "%s: timestamp goes backwards for its URL" % label
                    )
                last_timestamp[fossil.url] = fossil.timestamp
                try:
                    content = _apply_payload(
                        record.payload, current_content.get(fossil.url)
                    )
                except IntegrityError as exc:
                    errors.append("%s: %s" % (label, exc))
                    # Keep the previous base so later fossils of this
                    # URL are still checked as far as possible.
                    content = current_content.get(fossil.url)
                else:
                    if _sha256_hex(content) != fossil.content_hash:
                        errors.append("%s: content_hash mismatch" % label)
                    if len(content) != fossil.snapshot_size:
                        errors.append("%s: snapshot_size mismatch" % label)
                    if fossil.tombstone and content != b"":
                        errors.append(
                            "%s: tombstone with non-empty content" % label
                        )
                current_content[fossil.url] = content
                prev_hash = fossil.fossil_hash
            return (not errors, errors)

    def stats(self) -> Dict[str, Union[int, float]]:
        """Storage accounting: ``{urls, fossils, stored_bytes,
        snapshot_bytes, ratio}`` where ``ratio`` is
        ``stored_bytes / snapshot_bytes`` (``0.0`` when there is no
        snapshot content yet)."""
        with self._lock:
            stored = sum(r.fossil.stored_size for r in self._records)
            snapshot = sum(r.fossil.snapshot_size for r in self._records)
            return {
                "urls": len(self._by_url),
                "fossils": len(self._records),
                "stored_bytes": stored,
                "snapshot_bytes": snapshot,
                "ratio": (stored / snapshot) if snapshot else 0.0,
            }

    # -- persistence (JSONL) ----------------------------------------------------

    def save(self, path: Union[str, os.PathLike]) -> None:
        """Write the whole store as JSONL (one fossil per line, seq order).

        The file is replaced atomically via a temporary sibling, so a
        crash mid-save cannot leave a half-written store, and saving
        twice never duplicates fossils. The format itself is
        append-only in spirit: lines are never edited in place, new
        fossils only ever extend the sequence.
        """
        target = Path(path)
        with self._lock:
            lines = []
            for record in self._records:
                fossil = record.fossil
                lines.append(
                    json.dumps(
                        {
                            "v": 1,
                            "seq": fossil.seq,
                            "url": fossil.url,
                            "timestamp": fossil.timestamp.astimezone(
                                UTC
                            ).isoformat(),
                            "content_hash": fossil.content_hash,
                            "prev_hash": fossil.prev_hash,
                            "fossil_hash": fossil.fossil_hash,
                            "content_type": fossil.content_type,
                            "tombstone": fossil.tombstone,
                            "reason": fossil.reason,
                            "stored_size": fossil.stored_size,
                            "snapshot_size": fossil.snapshot_size,
                            "encoding": record.encoding,
                            "base_seq": record.base_seq,
                            "payload_b64": base64.b64encode(
                                record.payload
                            ).decode("ascii"),
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                )
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(
                "".join(line + "\n" for line in lines), encoding="utf-8"
            )
            os.replace(tmp, target)

    @classmethod
    def load(cls, path: Union[str, os.PathLike]) -> "FossilStore":
        """Load a JSONL store written by :meth:`save`.

        The hash chain and every content hash are re-verified; a
        malformed or tampered file raises :class:`IntegrityError`
        rather than loading silently altered history. A missing file
        raises :class:`FileNotFoundError`.
        """
        text = Path(path).read_text(encoding="utf-8")
        store = cls()
        last_seq_by_url: Dict[str, int] = {}
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError as exc:
                raise IntegrityError(
                    "line %d: not valid JSON" % lineno
                ) from exc
            record = cls._record_from_entry(entry, lineno)
            fossil = record.fossil
            expected_base = last_seq_by_url.get(fossil.url)
            if record.base_seq != expected_base:
                raise IntegrityError(
                    "line %d: base_seq %r does not match previous fossil "
                    "of %r (%r)"
                    % (lineno, record.base_seq, fossil.url, expected_base)
                )
            if record.encoding == "delta" and record.base_seq is None:
                raise IntegrityError(
                    "line %d: delta encoding without a base fossil" % lineno
                )
            last_seq_by_url[fossil.url] = fossil.seq
            store._records.append(record)
            store._by_url.setdefault(fossil.url, []).append(record)
        ok, errors = store.verify()
        if not ok:
            raise IntegrityError(
                "store failed integrity verification: " + "; ".join(errors)
            )
        for url, records in store._by_url.items():
            store._latest_content[url] = store._reconstruct(records[-1])
        return store

    @staticmethod
    def _record_from_entry(entry: object, lineno: int) -> _Record:
        def fail(message: str) -> IntegrityError:
            return IntegrityError("line %d: %s" % (lineno, message))

        if not isinstance(entry, dict):
            raise fail("entry is not a JSON object")
        if entry.get("v") != 1:
            raise fail("unsupported format version: %r" % (entry.get("v"),))
        try:
            payload = base64.b64decode(
                entry["payload_b64"], validate=True
            )
        except (KeyError, TypeError, ValueError, binascii.Error) as exc:
            raise fail("payload_b64 is not valid base64") from exc
        encoding = entry.get("encoding")
        expected_prefix = {"full": _FULL, "delta": _DELTA}.get(encoding)
        if expected_prefix is None or payload[:1] != expected_prefix:
            raise fail("encoding does not match stored payload")
        try:
            timestamp = parse_time(entry["timestamp"])
            fossil = Fossil(
                seq=int(entry["seq"]),
                url=str(entry["url"]),
                timestamp=timestamp,
                content_hash=str(entry["content_hash"]),
                prev_hash=str(entry["prev_hash"]),
                fossil_hash=str(entry["fossil_hash"]),
                content_type=str(entry["content_type"]),
                tombstone=bool(entry["tombstone"]),
                reason=str(entry["reason"]),
                stored_size=int(entry["stored_size"]),
                snapshot_size=int(entry["snapshot_size"]),
            )
            base_seq = entry["base_seq"]
            if base_seq is not None:
                base_seq = int(base_seq)
        except FossilError as exc:
            raise fail(str(exc)) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise fail("missing or malformed field: %s" % exc) from exc
        if not fossil.url.strip():
            raise fail("empty url")
        return _Record(
            fossil=fossil, payload=payload, encoding=encoding, base_seq=base_seq
        )

    def __len__(self) -> int:
        return len(self._records)

    def __repr__(self) -> str:
        stats = self.stats()
        return "FossilStore(urls=%d, fossils=%d)" % (
            stats["urls"],
            stats["fossils"],
        )
