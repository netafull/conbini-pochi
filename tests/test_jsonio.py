#!/usr/bin/env python3
"""壊れたJSONの扱いと原子的書き込みのテスト。本番へは一切アクセスしない。"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import crawl  # noqa: E402
import generate_site as gs  # noqa: E402
import jsonio  # noqa: E402


class TestReadJson(unittest.TestCase):
    def test_missing_file_returns_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "none.json"
            self.assertEqual(jsonio.read_json(p, {}), {})
            self.assertIsNone(jsonio.read_json(p, None))
            with self.assertRaises(FileNotFoundError):
                jsonio.read_json(p)

    def test_broken_file_raises_with_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text('{"a": ', encoding="utf-8")
            with self.assertRaises(jsonio.BrokenJSONError) as cm:
                jsonio.read_json(p, {})
            self.assertIn(str(p), str(cm.exception))

    def test_empty_file_is_broken(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "empty.json"
            p.write_text("", encoding="utf-8")
            with self.assertRaises(jsonio.BrokenJSONError):
                jsonio.read_json(p, {})


class TestAtomicWrite(unittest.TestCase):
    def test_roundtrip_and_no_leftover_tmp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "x.json"
            jsonio.write_json_atomic(p, {"名前": 1}, ensure_ascii=False, indent=1)
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"名前": 1})
            self.assertEqual([f.name for f in p.parent.iterdir()], ["x.json"])

    def test_uses_os_replace_from_same_directory(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            with mock.patch("jsonio.os.replace", wraps=os.replace) as rep:
                jsonio.write_json_atomic(p, {"a": 1})
            src, dst = rep.call_args[0]
            self.assertEqual(Path(src).parent, p.parent)
            self.assertNotEqual(Path(src), p)
            self.assertEqual(Path(dst), p)

    def test_failure_keeps_original_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            p.write_text('{"old": true}', encoding="utf-8")
            with mock.patch("jsonio.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    jsonio.write_json_atomic(p, {"new": True})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"old": True})
            self.assertEqual([f.name for f in p.parent.iterdir()], ["x.json"])

    def test_unserializable_data_keeps_original(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            p.write_text('{"old": true}', encoding="utf-8")
            with self.assertRaises(TypeError):
                jsonio.write_json_atomic(p, {"new": object()})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"old": True})


class TestCrawlBaselineFiles(unittest.TestCase):
    def test_broken_pending_stops(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pending.json"
            p.write_text("{broken", encoding="utf-8")
            with mock.patch.object(crawl, "PENDING_PATH", p):
                with self.assertRaises(jsonio.BrokenJSONError) as cm:
                    crawl.load_pending()
            self.assertIn(str(p), str(cm.exception))

    def test_missing_pending_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(crawl, "PENDING_PATH", Path(d) / "pending.json"):
                self.assertEqual(crawl.load_pending(), {})

    def test_broken_product_stops(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(crawl, "PRODUCTS", Path(d)):
                p = crawl.product_path("seven", "123")
                p.parent.mkdir(parents=True)
                p.write_text("{broken", encoding="utf-8")
                with self.assertRaises(jsonio.BrokenJSONError) as cm:
                    crawl.load_product("seven", "123")
                self.assertIn(str(p), str(cm.exception))

    def test_missing_product_is_none_and_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(crawl, "PRODUCTS", Path(d)):
                self.assertIsNone(crawl.load_product("seven", "123"))
                crawl.save_product("seven", {"product_id": "123", "name": "テスト"})
                self.assertEqual(crawl.load_product("seven", "123")["name"], "テスト")


class TestGenerateBrokenProduct(unittest.TestCase):
    def test_broken_product_json_stops_generation(self):
        with tempfile.TemporaryDirectory() as d:
            prod = Path(d)
            (prod / "seven").mkdir()
            (prod / "seven" / "ok.json").write_text(
                json.dumps({"product_id": "ok"}), encoding="utf-8")
            bad = prod / "seven" / "bad.json"
            bad.write_text("{broken", encoding="utf-8")
            with mock.patch.object(gs, "PRODUCTS", prod):
                with self.assertRaises(jsonio.BrokenJSONError) as cm:
                    gs.load_all_products()
            self.assertIn(str(bad), str(cm.exception))

    def test_valid_products_load(self):
        with tempfile.TemporaryDirectory() as d:
            prod = Path(d)
            (prod / "seven").mkdir()
            (prod / "seven" / "ok.json").write_text(
                json.dumps({"product_id": "ok"}), encoding="utf-8")
            with mock.patch.object(gs, "PRODUCTS", prod):
                self.assertEqual(gs.load_all_products(), [{"product_id": "ok"}])


if __name__ == "__main__":
    unittest.main()
