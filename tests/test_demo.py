"""Slice C demo checks: static page, zero external resources, embedded
fossils parse and their hashes verify against the embedded content."""
import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
INDEX = WEB / "index.html"
SCRIPT = WEB / "fossil.js"
STYLE = WEB / "fossil.css"


def index_text():
    return INDEX.read_text(encoding="utf-8")


def embedded_data():
    match = re.search(
        r'<script type="application/json" id="fossil-data">(.*?)</script>',
        index_text(), re.DOTALL)
    assert match, "embedded fossil-data JSON block not found"
    return json.loads(match.group(1))


class DemoFilesTest(unittest.TestCase):
    def test_files_exist(self):
        for path in (INDEX, SCRIPT, STYLE):
            self.assertTrue(path.is_file(), f"missing {path}")
            self.assertGreater(path.stat().st_size, 0, f"empty {path}")

    def test_zero_external_resources(self):
        for path in (INDEX, SCRIPT, STYLE):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                text, r'(?:src|href)\s*=\s*["\'](?:https?:)?//',
                f"external resource reference in {path.name}")
            self.assertNotIn("http://", text, path.name)
            self.assertNotIn("https://", text, path.name)
            self.assertNotRegex(text, r"url\(\s*['\"]?(?:https?:)?//",
                                f"external CSS url in {path.name}")

    def test_local_assets_linked(self):
        text = index_text()
        self.assertIn('href="fossil.css"', text)
        self.assertIn('src="fossil.js"', text)


class DemoStructureTest(unittest.TestCase):
    def test_key_element_ids_present(self):
        text = index_text()
        for element_id in (
            "loading", "app", "address-form", "address-input", "address-go",
            "address-result", "timeline", "prev-fossil", "next-fossil",
            "fossil-date", "fossil-position", "fossil-status", "fossil-frame",
            "tombstone-panel", "tombstone-reason", "diff-view", "diff-summary",
            "meta-seq", "meta-content-hash", "meta-prev-hash",
            "meta-fossil-hash", "stat-fossils", "stat-bytes", "fossil-data",
        ):
            self.assertIn(f'id="{element_id}"', text, element_id)

    def test_labels_and_accessibility_hooks(self):
        text = index_text()
        self.assertIn('for="timeline"', text)
        self.assertIn('for="address-input"', text)
        self.assertIn('aria-live="polite"', text)
        self.assertIn('sandbox=""', text)  # rendered fossil is sandboxed
        css = STYLE.read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", css)

    def test_simulation_is_labelled(self):
        text = index_text().lower()
        self.assertIn("labelled simulation", text)
        self.assertIn("embedded", text)

    def test_loading_state_comes_first(self):
        text = index_text()
        self.assertLess(text.index('id="loading"'), text.index('id="app"'))
        self.assertIn('id="app" hidden', text)


class EmbeddedFossilsTest(unittest.TestCase):
    def test_fossils_parse_and_are_ordered(self):
        data = embedded_data()
        fossils = data["fossils"]
        self.assertGreaterEqual(len(fossils), 4)
        self.assertEqual([f["seq"] for f in fossils],
                         list(range(1, len(fossils) + 1)))
        stamps = [f["timestamp"] for f in fossils]
        self.assertEqual(stamps, sorted(stamps))
        self.assertTrue(all(f["url"] == data["site"] for f in fossils))

    def test_final_fossil_is_tombstone(self):
        fossils = embedded_data()["fossils"]
        self.assertTrue(fossils[-1]["tombstone"])
        self.assertEqual(fossils[-1]["content"], "")
        self.assertTrue(fossils[-1]["reason"])
        self.assertFalse(any(f["tombstone"] for f in fossils[:-1]))

    def test_hashes_verify_against_embedded_content(self):
        fossils = embedded_data()["fossils"]
        prev = ""
        for fossil in fossils:
            content_hash = hashlib.sha256(
                fossil["content"].encode("utf-8")).hexdigest()
            self.assertEqual(fossil["content_hash"], content_hash)
            self.assertEqual(fossil["prev_hash"], prev)
            chain = "|".join([
                prev, fossil["url"], fossil["timestamp"], content_hash,
                str(fossil["tombstone"]).lower(),
            ])
            self.assertEqual(
                fossil["fossil_hash"],
                hashlib.sha256(chain.encode("utf-8")).hexdigest())
            prev = fossil["fossil_hash"]

    def test_contents_actually_evolve(self):
        fossils = embedded_data()["fossils"]
        live = [f["content"] for f in fossils if not f["tombstone"]]
        self.assertEqual(len(live), len(set(live)))


if __name__ == "__main__":
    unittest.main()
