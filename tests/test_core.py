"""Thorough tests for the fossilweb core store (Slice A)."""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fossilweb import (
    DiffResult,
    Fossil,
    FossilError,
    FossilNotFound,
    FossilStore,
    IntegrityError,
    Resolution,
    parse_address,
    parse_time,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def page(lines):
    return "\n".join(lines) + "\n"


class TestParseTime(unittest.TestCase):
    def test_date_only_is_end_of_day_utc(self):
        self.assertEqual(
            parse_time("2026-12-12"),
            datetime(2026, 12, 12, 23, 59, 59, 999999, tzinfo=UTC),
        )

    def test_full_iso_with_z(self):
        self.assertEqual(
            parse_time("2026-12-12T10:30:00Z"),
            datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
        )

    def test_offset_converted_to_utc(self):
        self.assertEqual(
            parse_time("2026-12-12T15:30:00+05:30"),
            datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
        )

    def test_naive_string_assumed_utc(self):
        self.assertEqual(
            parse_time("2026-12-12T10:30:00"),
            datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
        )

    def test_naive_datetime_assumed_utc(self):
        self.assertEqual(
            parse_time(datetime(2026, 12, 12, 10, 30)),
            datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
        )

    def test_aware_datetime_converted(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(
            parse_time(datetime(2026, 12, 12, 15, 30, tzinfo=ist)),
            datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
        )

    def test_fractional_seconds(self):
        self.assertEqual(
            parse_time("2026-12-12T10:30:00.500Z").microsecond, 500000
        )

    def test_invalid_strings_raise(self):
        for bad in ("", "not-a-date", "2026-13-01", "2026-12-32", "12/12/2026"):
            with self.assertRaises(FossilError, msg=bad):
                parse_time(bad)

    def test_invalid_types_raise(self):
        for bad in (None, 12345, 12.5, ["2026-12-12"]):
            with self.assertRaises(FossilError, msg=repr(bad)):
                parse_time(bad)


class TestParseAddress(unittest.TestCase):
    def test_date_address(self):
        url, when = parse_address("example.com/page@2026-12-12")
        self.assertEqual(url, "example.com/page")
        self.assertEqual(
            when, datetime(2026, 12, 12, 23, 59, 59, 999999, tzinfo=UTC)
        )

    def test_full_datetime_address(self):
        url, when = parse_address("example.com/page@2026-12-12T10:30:00Z")
        self.assertEqual(url, "example.com/page")
        self.assertEqual(when, datetime(2026, 12, 12, 10, 30, tzinfo=UTC))

    def test_no_at_means_latest(self):
        self.assertEqual(parse_address("example.com/page"), ("example.com/page", None))

    def test_at_in_url_is_not_a_time_separator(self):
        self.assertEqual(
            parse_address("user@example.com/profile"),
            ("user@example.com/profile", None),
        )

    def test_date_like_but_invalid_suffix_raises(self):
        with self.assertRaises(FossilError):
            parse_address("example.com/page@2026-13-99")

    def test_empty_address_raises(self):
        for bad in ("", "   ", "@2026-12-12"):
            with self.assertRaises(FossilError, msg=repr(bad)):
                parse_address(bad)


class TestFossiliseResolve(unittest.TestCase):
    def setUp(self):
        self.store = FossilStore()

    def test_fossilise_and_resolve_latest(self):
        fossil = self.store.fossilise("example.com/page", "<h1>hi</h1>", at=T0)
        self.assertIsInstance(fossil, Fossil)
        self.assertEqual(fossil.seq, 1)
        self.assertEqual(fossil.url, "example.com/page")
        self.assertEqual(fossil.timestamp, T0)
        self.assertEqual(fossil.content_type, "text/html")
        self.assertFalse(fossil.tombstone)
        self.assertEqual(fossil.prev_hash, "")
        self.assertEqual(
            fossil.content_hash,
            hashlib.sha256(b"<h1>hi</h1>").hexdigest(),
        )
        resolution = self.store.resolve("example.com/page")
        self.assertIsInstance(resolution, Resolution)
        self.assertEqual(resolution.content, b"<h1>hi</h1>")
        self.assertEqual(resolution.text, "<h1>hi</h1>")
        self.assertTrue(resolution.exact)
        self.assertFalse(resolution.tombstone)
        self.assertIsNone(resolution.requested_at)

    def test_fossil_hash_formula(self):
        fossil = self.store.fossilise("example.com/a", "body", at=T0)
        material = "|".join(
            ["", "example.com/a", T0.isoformat(), fossil.content_hash, "false"]
        )
        self.assertEqual(
            fossil.fossil_hash,
            hashlib.sha256(material.encode("utf-8")).hexdigest(),
        )
        second = self.store.fossilise("example.com/b", "other", at=T0)
        self.assertEqual(second.prev_hash, fossil.fossil_hash)
        self.assertEqual(second.seq, 2)

    def test_str_and_bytes_content_equivalent(self):
        a = self.store.fossilise("example.com/a", "héllo\n", at=T0)
        b = self.store.fossilise(
            "example.com/b", "héllo\n".encode("utf-8"), at=T0
        )
        self.assertEqual(a.content_hash, b.content_hash)
        self.assertEqual(self.store.resolve("example.com/a").text, "héllo\n")

    def test_resolve_at_exact_between_and_before(self):
        self.store.fossilise("example.com/p", "v1", at=T0)
        self.store.fossilise("example.com/p", "v2", at=T0 + 2 * DAY)
        exact = self.store.resolve("example.com/p", at=T0)
        self.assertEqual(exact.text, "v1")
        self.assertTrue(exact.exact)
        self.assertEqual(exact.requested_at, T0)
        between = self.store.resolve("example.com/p", at=T0 + DAY)
        self.assertEqual(between.text, "v1")
        self.assertFalse(between.exact)
        latest = self.store.resolve("example.com/p", at=T0 + 30 * DAY)
        self.assertEqual(latest.text, "v2")
        with self.assertRaises(FossilNotFound):
            self.store.resolve("example.com/p", at=T0 - timedelta(seconds=1))

    def test_resolve_unknown_url_raises_not_found(self):
        with self.assertRaises(FossilNotFound):
            self.store.resolve("example.com/never-seen")

    def test_resolve_date_only_includes_that_day(self):
        self.store.fossilise(
            "example.com/p", "morning", at=datetime(2026, 12, 12, 9, tzinfo=UTC)
        )
        self.store.fossilise(
            "example.com/p", "evening", at=datetime(2026, 12, 12, 21, tzinfo=UTC)
        )
        self.assertEqual(
            self.store.resolve("example.com/p", at="2026-12-12").text, "evening"
        )
        with self.assertRaises(FossilNotFound):
            self.store.resolve("example.com/p", at="2026-12-11")

    def test_resolve_address(self):
        self.store.fossilise("example.com/page", "old", at=T0)
        self.store.fossilise("example.com/page", "new", at=T0 + 10 * DAY)
        self.assertEqual(
            self.store.resolve_address("example.com/page@2026-12-05").text, "old"
        )
        self.assertEqual(
            self.store.resolve_address("example.com/page@2026-12-20").text, "new"
        )
        self.assertEqual(self.store.resolve_address("example.com/page").text, "new")
        with self.assertRaises(FossilNotFound):
            self.store.resolve_address("example.com/page@2026-11-30")

    def test_at_accepts_iso_string_with_offset(self):
        fossil = self.store.fossilise(
            "example.com/p", "x", at="2026-12-01T15:30:00+05:30"
        )
        self.assertEqual(fossil.timestamp, datetime(2026, 12, 1, 10, tzinfo=UTC))

    def test_at_none_is_now_utc(self):
        before = datetime.now(UTC)
        fossil = self.store.fossilise("example.com/p", "x")
        after = datetime.now(UTC)
        self.assertTrue(before <= fossil.timestamp <= after)
        self.assertEqual(fossil.timestamp.tzinfo, UTC)

    def test_history_ascending_and_unknown_empty(self):
        self.store.fossilise("example.com/p", "v1", at=T0)
        self.store.fossilise("example.com/other", "x", at=T0)
        self.store.fossilise("example.com/p", "v2", at=T0 + DAY)
        history = self.store.history("example.com/p")
        self.assertEqual([f.seq for f in history], [1, 3])
        self.assertEqual(self.store.history("example.com/unknown"), [])

    def test_invalid_inputs_raise(self):
        with self.assertRaises(FossilError):
            self.store.fossilise("", "x", at=T0)
        with self.assertRaises(FossilError):
            self.store.fossilise("example.com/p", 12345, at=T0)
        with self.assertRaises(FossilError):
            self.store.fossilise("example.com/p", "x", at=12345)
        with self.assertRaises(FossilError):
            self.store.resolve("")


class TestDedupeAndOrdering(unittest.TestCase):
    def setUp(self):
        self.store = FossilStore()

    def test_identical_to_latest_is_noop(self):
        first = self.store.fossilise("example.com/p", "same", at=T0)
        again = self.store.fossilise("example.com/p", "same", at=T0 + DAY)
        self.assertEqual(again.seq, first.seq)
        self.assertEqual(len(self.store.history("example.com/p")), 1)
        self.assertEqual(self.store.stats()["fossils"], 1)

    def test_identical_to_older_but_not_latest_creates_fossil(self):
        self.store.fossilise("example.com/p", "v1", at=T0)
        self.store.fossilise("example.com/p", "v2", at=T0 + DAY)
        back = self.store.fossilise("example.com/p", "v1", at=T0 + 2 * DAY)
        self.assertEqual(back.seq, 3)
        self.assertEqual(self.store.resolve("example.com/p").text, "v1")

    def test_dedupe_is_per_url(self):
        self.store.fossilise("example.com/a", "same", at=T0)
        other = self.store.fossilise("example.com/b", "same", at=T0)
        self.assertEqual(other.seq, 2)

    def test_out_of_order_raises(self):
        self.store.fossilise("example.com/p", "v1", at=T0 + DAY)
        with self.assertRaises(FossilError):
            self.store.fossilise("example.com/p", "v0", at=T0)
        # Even identical content may not be backdated.
        with self.assertRaises(FossilError):
            self.store.fossilise("example.com/p", "v1", at=T0)

    def test_equal_timestamp_allowed_and_later_seq_wins(self):
        self.store.fossilise("example.com/p", "v1", at=T0)
        self.store.fossilise("example.com/p", "v2", at=T0)
        self.assertEqual(self.store.resolve("example.com/p", at=T0).text, "v2")
        self.assertEqual(len(self.store.history("example.com/p")), 2)

    def test_ordering_is_per_url_not_global(self):
        self.store.fossilise("example.com/a", "a", at=T0 + 10 * DAY)
        # Earlier than the global latest, but first for its own URL.
        fossil = self.store.fossilise("example.com/b", "b", at=T0)
        self.assertEqual(fossil.seq, 2)
        ok, errors = self.store.verify()
        self.assertTrue(ok, errors)


class TestTombstone(unittest.TestCase):
    def setUp(self):
        self.store = FossilStore()
        self.store.fossilise("example.com/p", "alive", at=T0)

    def test_tombstone_resolution_and_history_preserved(self):
        tomb = self.store.fossilise_tombstone(
            "example.com/p", at=T0 + DAY, reason="withdrawn by author"
        )
        self.assertTrue(tomb.tombstone)
        self.assertEqual(tomb.reason, "withdrawn by author")
        self.assertEqual(tomb.snapshot_size, 0)
        after = self.store.resolve("example.com/p", at=T0 + 2 * DAY)
        self.assertTrue(after.tombstone)
        self.assertEqual(after.content, b"")
        self.assertEqual(after.text, "")
        before = self.store.resolve("example.com/p", at=T0)
        self.assertFalse(before.tombstone)
        self.assertEqual(before.text, "alive")
        self.assertEqual(len(self.store.history("example.com/p")), 2)

    def test_tombstone_via_address(self):
        self.store.fossilise_tombstone("example.com/p", at=T0 + DAY)
        resolution = self.store.resolve_address("example.com/p@2026-12-03")
        self.assertTrue(resolution.tombstone)

    def test_resurrection_after_tombstone(self):
        self.store.fossilise_tombstone("example.com/p", at=T0 + DAY)
        revived = self.store.fossilise("example.com/p", "alive", at=T0 + 2 * DAY)
        # Same content as pre-tombstone, but a genuinely new fossil.
        self.assertEqual(revived.seq, 3)
        self.assertFalse(self.store.resolve("example.com/p").tombstone)
        self.assertEqual(self.store.resolve("example.com/p").text, "alive")
        # The tombstone window still resolves as tombstone.
        self.assertTrue(
            self.store.resolve("example.com/p", at=T0 + DAY).tombstone
        )

    def test_repeated_tombstone_same_reason_noop(self):
        first = self.store.fossilise_tombstone(
            "example.com/p", at=T0 + DAY, reason="gone"
        )
        again = self.store.fossilise_tombstone(
            "example.com/p", at=T0 + 2 * DAY, reason="gone"
        )
        self.assertEqual(again.seq, first.seq)
        changed = self.store.fossilise_tombstone(
            "example.com/p", at=T0 + 3 * DAY, reason="legal order"
        )
        self.assertEqual(changed.seq, first.seq + 1)

    def test_tombstone_out_of_order_raises(self):
        with self.assertRaises(FossilError):
            self.store.fossilise_tombstone("example.com/p", at=T0 - DAY)

    def test_tombstone_unknown_url(self):
        tomb = self.store.fossilise_tombstone(
            "example.com/never", at=T0, reason="pre-emptive"
        )
        self.assertTrue(tomb.tombstone)
        self.assertTrue(self.store.resolve("example.com/never").tombstone)
        with self.assertRaises(FossilNotFound):
            self.store.resolve("example.com/never", at=T0 - DAY)


class TestDiff(unittest.TestCase):
    def setUp(self):
        self.store = FossilStore()
        self.store.fossilise(
            "example.com/p", page(["one", "two", "three"]), at=T0
        )
        self.store.fossilise(
            "example.com/p", page(["one", "TWO", "three", "four"]), at=T0 + DAY
        )

    def test_diff_counts_and_unified(self):
        diff = self.store.diff("example.com/p", T0, T0 + DAY)
        self.assertIsInstance(diff, DiffResult)
        self.assertEqual(diff.added, 2)  # TWO, four
        self.assertEqual(diff.removed, 1)  # two
        self.assertIn("-two", diff.unified)
        self.assertIn("+TWO", diff.unified)
        self.assertIn("+four", diff.unified)
        history = self.store.history("example.com/p")
        self.assertEqual(diff.from_hash, history[0].content_hash)
        self.assertEqual(diff.to_hash, history[1].content_hash)

    def test_diff_identical_is_empty(self):
        diff = self.store.diff("example.com/p", T0, T0)
        self.assertEqual(diff.unified, "")
        self.assertEqual((diff.added, diff.removed), (0, 0))
        self.assertEqual(diff.from_hash, diff.to_hash)

    def test_diff_against_tombstone(self):
        self.store.fossilise_tombstone("example.com/p", at=T0 + 2 * DAY)
        diff = self.store.diff("example.com/p", T0 + DAY, T0 + 2 * DAY)
        self.assertEqual(diff.added, 0)
        self.assertEqual(diff.removed, 4)

    def test_diff_before_first_fossil_raises(self):
        with self.assertRaises(FossilNotFound):
            self.store.diff("example.com/p", T0 - DAY, T0)

    def test_diff_binary_does_not_crash(self):
        self.store.fossilise(
            "example.com/bin", bytes(range(256)), at=T0, content_type="image/png"
        )
        self.store.fossilise(
            "example.com/bin",
            bytes(reversed(range(256))),
            at=T0 + DAY,
            content_type="image/png",
        )
        diff = self.store.diff("example.com/bin", T0, T0 + DAY)
        self.assertIsInstance(diff.unified, str)


class TestDeltaAndBinary(unittest.TestCase):
    def test_many_small_edits_byte_exact_and_smaller(self):
        store = FossilStore()
        lines = ["line %03d: the quick brown fox" % i for i in range(200)]
        versions = []
        for version in range(30):
            lines = list(lines)
            lines[version % len(lines)] = "line edited in version %d" % version
            content = page(lines)
            versions.append(content)
            store.fossilise("example.com/big", content, at=T0 + version * DAY)
        for version, content in enumerate(versions):
            resolved = store.resolve(
                "example.com/big", at=T0 + version * DAY
            )
            self.assertEqual(resolved.text, content)
        stats = store.stats()
        self.assertLess(stats["ratio"], 0.5)
        self.assertLess(stats["stored_bytes"], stats["snapshot_bytes"])

    def test_byte_exact_edge_cases(self):
        cases = [
            "",
            "no trailing newline",
            "crlf\r\nlines\r\nhere\r\n",
            "mixed\nline endings\r\nand\rold mac\n",
            "unicode: héllo wörld — ✓\nsecond line\n",
            "trailing blank lines\n\n\n",
            "\n\n\n",
            "one very long line " + "x" * 5000,
            "repeated\n" * 100,
        ]
        store = FossilStore()
        for i, content in enumerate(cases):
            store.fossilise("example.com/edge", content, at=T0 + i * DAY)
        for i, content in enumerate(cases):
            self.assertEqual(
                store.resolve("example.com/edge", at=T0 + i * DAY).text,
                content,
                msg="case %d" % i,
            )
        ok, errors = store.verify()
        self.assertTrue(ok, errors)

    def test_reorder_and_delete_lines(self):
        store = FossilStore()
        store.fossilise("example.com/p", page(["a", "b", "c", "d"]), at=T0)
        store.fossilise("example.com/p", page(["d", "c", "a"]), at=T0 + DAY)
        store.fossilise("example.com/p", page(["a", "x", "d", "c", "a"]), at=T0 + 2 * DAY)
        self.assertEqual(store.resolve("example.com/p", at=T0).text, "a\nb\nc\nd\n")
        self.assertEqual(
            store.resolve("example.com/p", at=T0 + DAY).text, "d\nc\na\n"
        )
        self.assertEqual(store.resolve("example.com/p").text, "a\nx\nd\nc\na\n")

    def test_binary_content_roundtrip(self):
        store = FossilStore()
        blob1 = bytes(range(256)) * 8
        blob2 = bytes(reversed(range(256))) * 8
        store.fossilise(
            "example.com/img", blob1, at=T0, content_type="image/png"
        )
        store.fossilise(
            "example.com/img", blob2, at=T0 + DAY, content_type="image/png"
        )
        self.assertEqual(store.resolve("example.com/img", at=T0).content, blob1)
        self.assertEqual(store.resolve("example.com/img").content, blob2)
        # .text never raises on binary.
        self.assertIsInstance(store.resolve("example.com/img").text, str)
        ok, errors = store.verify()
        self.assertTrue(ok, errors)

    def test_text_to_binary_and_back(self):
        store = FossilStore()
        store.fossilise("example.com/x", "plain text\n", at=T0)
        store.fossilise("example.com/x", b"\x00\x01\x02binary\xff", at=T0 + DAY)
        store.fossilise("example.com/x", "plain text again\n", at=T0 + 2 * DAY)
        self.assertEqual(store.resolve("example.com/x", at=T0).text, "plain text\n")
        self.assertEqual(
            store.resolve("example.com/x", at=T0 + DAY).content,
            b"\x00\x01\x02binary\xff",
        )
        self.assertEqual(store.resolve("example.com/x").text, "plain text again\n")

    def test_complete_rewrite_still_exact(self):
        store = FossilStore()
        store.fossilise("example.com/p", page(["old %d" % i for i in range(50)]), at=T0)
        new = page(["completely different %d" % i for i in range(50)])
        store.fossilise("example.com/p", new, at=T0 + DAY)
        self.assertEqual(store.resolve("example.com/p").text, new)
        self.assertEqual(
            store.resolve("example.com/p", at=T0).text,
            page(["old %d" % i for i in range(50)]),
        )


class TestIntegrity(unittest.TestCase):
    def setUp(self):
        self.store = FossilStore()
        self.store.fossilise("example.com/a", page(["a1", "a2", "a3"]), at=T0)
        self.store.fossilise("example.com/b", "bee", at=T0)
        self.store.fossilise("example.com/a", page(["a1", "a2 changed", "a3"]), at=T0 + DAY)

    def test_verify_ok(self):
        ok, errors = self.store.verify()
        self.assertTrue(ok)
        self.assertEqual(errors, [])

    def test_verify_empty_store(self):
        self.assertEqual(FossilStore().verify(), (True, []))

    def test_tampered_payload_detected(self):
        record = self.store._records[2]
        record.payload = record.payload[:-2] + b"xx"
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(errors)

    def test_tampered_first_payload_detected(self):
        # Corrupting the delta base must surface, not silently pass.
        record = self.store._records[0]
        record.payload = b"F" + record.payload[1:-2] + b"xx"
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(errors)

    def test_tampered_fossil_hash_detected(self):
        object.__setattr__(self.store._records[1].fossil, "fossil_hash", "0" * 64)
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(any("fossil_hash" in e or "prev_hash" in e for e in errors))

    def test_tampered_prev_hash_detected(self):
        object.__setattr__(self.store._records[1].fossil, "prev_hash", "f" * 64)
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(errors)

    def test_tampered_content_hash_detected(self):
        object.__setattr__(
            self.store._records[0].fossil, "content_hash", "0" * 64
        )
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(errors)

    def test_tampered_stored_size_detected(self):
        object.__setattr__(self.store._records[0].fossil, "stored_size", 999999)
        ok, errors = self.store.verify()
        self.assertFalse(ok)
        self.assertTrue(any("stored_size" in e for e in errors))


class TestStats(unittest.TestCase):
    def test_empty_stats(self):
        self.assertEqual(
            FossilStore().stats(),
            {
                "urls": 0,
                "fossils": 0,
                "stored_bytes": 0,
                "snapshot_bytes": 0,
                "ratio": 0.0,
            },
        )

    def test_stats_accounting(self):
        store = FossilStore()
        a = store.fossilise("example.com/a", "x" * 100, at=T0)
        b = store.fossilise("example.com/a", "x" * 99 + "y", at=T0 + DAY)
        c = store.fossilise("example.com/b", "hello", at=T0)
        stats = store.stats()
        self.assertEqual(stats["urls"], 2)
        self.assertEqual(stats["fossils"], 3)
        self.assertEqual(
            stats["stored_bytes"], a.stored_size + b.stored_size + c.stored_size
        )
        self.assertEqual(stats["snapshot_bytes"], 100 + 100 + 5)
        self.assertAlmostEqual(
            stats["ratio"], stats["stored_bytes"] / stats["snapshot_bytes"]
        )


class TestSaveLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "store.jsonl"
        self.store = FossilStore()
        lines = ["line %d" % i for i in range(50)]
        self.store.fossilise("example.com/p", page(lines), at=T0)
        lines[10] = "line ten edited"
        self.store.fossilise("example.com/p", page(lines), at=T0 + DAY)
        self.store.fossilise(
            "example.com/img",
            bytes(range(256)),
            at=T0,
            content_type="image/png",
        )
        self.store.fossilise_tombstone(
            "example.com/p", at=T0 + 2 * DAY, reason="withdrawn"
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip(self):
        self.store.save(self.path)
        loaded = FossilStore.load(self.path)
        self.assertEqual(loaded.stats(), self.store.stats())
        self.assertEqual(
            loaded.history("example.com/p"), self.store.history("example.com/p")
        )
        self.assertEqual(
            loaded.resolve("example.com/p", at=T0).text,
            self.store.resolve("example.com/p", at=T0).text,
        )
        self.assertEqual(
            loaded.resolve("example.com/img").content, bytes(range(256))
        )
        self.assertTrue(loaded.resolve("example.com/p").tombstone)
        self.assertEqual(loaded.resolve("example.com/p").fossil.reason, "withdrawn")
        ok, errors = loaded.verify()
        self.assertTrue(ok, errors)

    def test_jsonl_one_line_per_fossil(self):
        self.store.save(self.path)
        lines = self.path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 4)
        for line in lines:
            entry = json.loads(line)
            self.assertEqual(entry["v"], 1)
            self.assertIn("payload_b64", entry)

    def test_save_twice_does_not_duplicate(self):
        self.store.save(self.path)
        self.store.save(self.path)
        self.assertEqual(FossilStore.load(self.path).stats()["fossils"], 4)

    def test_append_after_load_continues_chain(self):
        self.store.save(self.path)
        loaded = FossilStore.load(self.path)
        fossil = loaded.fossilise("example.com/p", "resurrected", at=T0 + 3 * DAY)
        self.assertEqual(fossil.seq, 5)
        self.assertEqual(
            fossil.prev_hash, self.store.history("example.com/p")[-1].fossil_hash
        )
        ok, errors = loaded.verify()
        self.assertTrue(ok, errors)
        # And the extended store round-trips again.
        loaded.save(self.path)
        self.assertEqual(
            FossilStore.load(self.path).resolve("example.com/p").text,
            "resurrected",
        )

    def test_empty_store_roundtrip(self):
        FossilStore().save(self.path)
        loaded = FossilStore.load(self.path)
        self.assertEqual(loaded.stats()["fossils"], 0)
        self.assertEqual(loaded.verify(), (True, []))

    def test_load_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            FossilStore.load(Path(self.tmp.name) / "nope.jsonl")

    def test_load_tampered_payload_rejected(self):
        self.store.save(self.path)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[1])
        entry["payload_b64"] = entry["payload_b64"][:-4] + "AAAA"
        lines[1] = json.dumps(entry)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(IntegrityError):
            FossilStore.load(self.path)

    def test_load_tampered_url_rejected(self):
        self.store.save(self.path)
        text = self.path.read_text(encoding="utf-8")
        self.path.write_text(
            text.replace("example.com/img", "evil.example/img", 1),
            encoding="utf-8",
        )
        with self.assertRaises(IntegrityError):
            FossilStore.load(self.path)

    def test_load_malformed_json_rejected(self):
        self.path.write_text("{not json}\n", encoding="utf-8")
        with self.assertRaises(IntegrityError):
            FossilStore.load(self.path)

    def test_unicode_url_and_reason_roundtrip(self):
        store = FossilStore()
        store.fossilise("example.com/café", "héllo", at=T0)
        store.fossilise_tombstone(
            "example.com/café", at=T0 + DAY, reason="retiré ✓"
        )
        store.save(self.path)
        loaded = FossilStore.load(self.path)
        self.assertEqual(loaded.resolve("example.com/café", at=T0).text, "héllo")
        self.assertEqual(loaded.resolve("example.com/café").fossil.reason, "retiré ✓")


if __name__ == "__main__":
    unittest.main()
