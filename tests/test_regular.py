#!/usr/bin/env python3
"""定番商品の記録(scripts/regular.py)のテスト。本番へは一切アクセスしない(偽の取得器と合成HTML)。"""

import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import crawl  # noqa: E402
import regular  # noqa: E402
from fetch import BlockedError  # noqa: E402

CATS = [{"slug": "a", "path": "/a/", "label": "おにぎり"},
        {"slug": "b", "path": "/b/", "label": "パン"},
        {"slug": "c", "path": "/c/", "label": "サラダ"}]


def lawson_page(cards: list[tuple[str, str, int]]) -> str:
    """(pid, 名前, 税込価格) のカードを並べた、ローソンのカテゴリ一覧をまねたHTML。"""
    lis = "".join(
        f'<li><a href="/recommend/original/detail/{pid}_1996.html"><p class="ttl">{name}</p>'
        f'<p>1個当たり{100 + i}kcal</p><p class="price"><span>{price}</span><span>円(税込)</span></p></a></li>'
        for i, (pid, name, price) in enumerate(cards))
    return f'<article class="productList"><h3 class="sec-ttl01">スタンダード</h3><ul>{lis}</ul></article>'


class FakeSite:
    """URL(パス)→HTML。取ったURLを覚える。例外を入れると、それを投げる。"""

    def __init__(self, pages: dict):
        self.pages = pages
        self.fetched: list[str] = []

    def __call__(self, chain, url):
        path = url.replace("https://www.lawson.co.jp", "")
        self.fetched.append(path)
        v = self.pages[path]
        if isinstance(v, Exception):
            raise v
        return v


class RegularTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(regular, "PRODUCTS", base / "products"),
            mock.patch.object(regular, "REGULAR", base / "regular"),
            mock.patch.object(regular, "STATE_PATH", base / "regular_state.json"),
            mock.patch.dict(regular.CONFIG, {
                "record_regular": True, "regular_chains": ["lawson"], "regular_max_new_per_run": 20,
                "regular_pages_per_run": {"lawson": 2}, "regular_end_max_per_run": 30,
                "regular_categories": {"lawson": CATS},
            }),
        ]
        for p in self.patches:
            p.start()
        self.base = base

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_day(self, site, day, pending=None, new_products=0):
        stats = {"lawson": {"new_products": new_products}}
        regular.crawl_regular("lawson", pending or {}, stats, site, today=day)
        return stats["lawson"]

    def rec(self, pid):
        return regular.load_regular("lawson", pid)

    def state(self):
        return json.loads((self.base / "regular_state.json").read_text(encoding="utf-8"))


class TestFetchAndRecord(RegularTestBase):
    def test_rotation_and_record(self):
        site = FakeSite({"/a/": lawson_page([("1", "鮭", 162)]), "/b/": lawson_page([("2", "メロンパン", 140)]),
                         "/c/": lawson_page([("3", "ポテサラ", 300)])})
        st = self.run_day(site, "2026-12-29")
        self.assertEqual(site.fetched, ["/a/", "/b/"])
        self.assertEqual(st["regular_created"], 2)
        self.assertEqual(self.state()["lawson"]["next"], 2)
        r = self.rec("1")
        self.assertEqual(r["kind"], "定番")
        self.assertEqual(r["category"], "おにぎり")
        self.assertEqual(r["price_incl_tax"], 162)
        self.assertIsNone(r["price_excl_tax"])
        self.assertEqual(r["kcal"], 100.0)
        self.assertEqual(r["official_url"], "https://www.lawson.co.jp/recommend/original/detail/1_1996.html")
        self.assertEqual(r["status"], "on_sale")
        self.assertEqual(r["price_history"], [{"date": "2026-12-29", "price_excl_tax": None, "price_incl_tax": 162}])
        # 説明文・画像は持たない
        self.assertNotIn("description", r)
        self.assertIsNone(r["image"])
        site.fetched.clear()
        self.run_day(site, "2026-12-30")
        self.assertEqual(site.fetched, ["/c/", "/a/"])  # 続きから、一巡したら先頭へ
        self.assertEqual(self.state()["lawson"]["next"], 1)

    def test_skip_archived_and_pending(self):
        (self.base / "products" / "lawson").mkdir(parents=True)
        (self.base / "products" / "lawson" / "1.json").write_text("{}", encoding="utf-8")
        site = FakeSite({"/a/": lawson_page([("1", "新商品", 200), ("4", "取得待ち", 100), ("5", "定番", 120)]),
                         "/b/": lawson_page([])})
        st = self.run_day(site, "2026-12-29", pending={"lawson": {"4": {"reason": "x"}}})
        self.assertIsNone(self.rec("1"))
        self.assertIsNone(self.rec("4"))
        self.assertIsNotNone(self.rec("5"))
        self.assertEqual(st["regular_in_archive"], 1)

    def test_cap_and_defer(self):
        regular.CONFIG["regular_max_new_per_run"] = 3
        site = FakeSite({"/a/": lawson_page([(str(i), f"品{i}", 100) for i in range(1, 6)]), "/b/": lawson_page([])})
        st = self.run_day(site, "2026-12-29", new_products=1)  # 上限3 − 新商品1 = 2
        self.assertEqual(st["regular_created"], 2)
        self.assertEqual(st["regular_deferred"], 3)
        self.assertEqual(len(regular.load_chain_regulars("lawson")), 2)

    def test_record_disabled(self):
        regular.CONFIG["record_regular"] = False
        site = FakeSite({"/a/": lawson_page([("1", "鮭", 162)]), "/b/": lawson_page([])})
        self.run_day(site, "2026-12-29")
        self.assertEqual(site.fetched, [])  # 記録が無ければ取りにも行かない
        self.assertIsNone(self.rec("1"))

    def test_price_change_history(self):
        site = FakeSite({"/a/": lawson_page([("1", "鮭", 162)]), "/b/": lawson_page([]), "/c/": lawson_page([])})
        regular.CONFIG["regular_pages_per_run"] = {"lawson": 3}
        self.run_day(site, "2026-12-29")
        site.pages["/a/"] = lawson_page([("1", "鮭", 172)])
        self.run_day(site, "2026-12-30")
        self.run_day(site, "2026-12-31")
        r = self.rec("1")
        self.assertEqual(r["price_incl_tax"], 172)
        self.assertEqual([h["price_incl_tax"] for h in r["price_history"]], [162, 172])
        self.assertEqual(r["last_seen_at"], "2026-12-31")
        self.assertTrue(r["first_seen_at"].startswith("2026-12-29"))


class TestFailures(RegularTestBase):
    def test_blocked_records_nothing(self):
        site = FakeSite({"/a/": lawson_page([("1", "鮭", 162)]), "/b/": BlockedError("HTTP 403")})
        st = self.run_day(site, "2026-12-29")
        self.assertTrue(st["blocked"])
        self.assertIsNone(self.rec("1"))
        self.assertFalse((self.base / "regular_state.json").exists())

    def test_blocked_by_new_product_crawl_skips(self):
        site = FakeSite({})
        stats = {"lawson": {"blocked": True}}
        regular.crawl_regular("lawson", {}, stats, site, today="2026-12-29")
        self.assertEqual(site.fetched, [])

    def test_fetch_error_keeps_position(self):
        site = FakeSite({"/a/": lawson_page([("1", "鮭", 162)]), "/b/": RuntimeError("timeout")})
        st = self.run_day(site, "2026-12-29")
        self.assertIn("fetch b", st["regular_failed"])
        self.assertIsNotNone(self.rec("1"))  # 取れたカテゴリの分は記録する
        self.assertEqual(self.state()["lawson"]["next"], 1)  # 失敗したカテゴリから翌日やり直す

    def test_structure_change(self):
        site = FakeSite({"/a/": "<html>メンテナンス</html>", "/b/": lawson_page([])})
        st = self.run_day(site, "2026-12-29")
        self.assertIn("structure a", st["regular_failed"])
        self.assertEqual(site.fetched, ["/a/"])
        self.assertEqual(self.state()["lawson"]["next"], 0)

    def test_get_regular_429_is_blocked(self):
        err = urllib.error.HTTPError("https://x/", 429, "Too Many Requests", {}, None)
        with mock.patch.object(crawl, "fetch", side_effect=err) as f, \
                mock.patch.object(crawl.THROTTLE, "wait") as w:
            with self.assertRaises(BlockedError):
                crawl.get_regular("lawson", "https://www.lawson.co.jp/a/")
        self.assertEqual(f.call_args.kwargs.get("retries"), 0)
        self.assertGreaterEqual(w.call_args.args[1], 8)


class TestEnding(RegularTestBase):
    def setUp(self):
        super().setUp()
        regular.CONFIG["regular_pages_per_run"] = {"lawson": 3}
        self.site = FakeSite({"/a/": lawson_page([("1", "鮭", 162), ("2", "昆布", 150)]),
                              "/b/": lawson_page([("3", "メロンパン", 140)]), "/c/": lawson_page([])})
        self.run_day(self.site, "2026-12-29")

    def test_ends_after_two_full_cycles(self):
        self.site.pages["/a/"] = lawson_page([("1", "鮭", 162)])
        self.run_day(self.site, "2026-12-30")
        self.assertEqual(self.rec("2")["status"], "on_sale")
        st = self.run_day(self.site, "2026-12-31")
        self.assertEqual(self.rec("2")["status"], "ended")
        self.assertEqual(self.rec("2")["ended_observed_at"], "2026-12-31")
        self.assertEqual(st["regular_ended"], 1)
        self.assertEqual(self.rec("1")["status"], "on_sale")
        # 再登場したら販売中に戻す
        self.site.pages["/a/"] = lawson_page([("1", "鮭", 162), ("2", "昆布", 150)])
        self.run_day(self.site, "2027-01-01")
        r = self.rec("2")
        self.assertEqual(r["status"], "on_sale")
        self.assertIsNone(r["ended_observed_at"])
        self.assertEqual(r["relaunched_at"], ["2027-01-01"])

    def test_moved_category_not_ended(self):
        self.site.pages["/a/"] = lawson_page([("1", "鮭", 162)])
        self.site.pages["/c/"] = lawson_page([("2", "昆布", 150)])
        self.run_day(self.site, "2026-12-30")
        self.run_day(self.site, "2026-12-31")
        self.assertEqual(self.rec("2")["status"], "on_sale")
        self.assertEqual(self.rec("2")["category"], "おにぎり")  # 最初に見たカテゴリのまま

    def test_not_all_categories_fetched_not_ended(self):
        regular.CONFIG["regular_pages_per_run"] = {"lawson": 1}
        self.site.pages["/a/"] = lawson_page([("1", "鮭", 162)])
        for day in ("2026-12-30", "2026-12-31"):
            self.run_day(self.site, day)  # a と b しか取れていない(c は1回だけ)
        self.assertEqual(self.rec("2")["status"], "on_sale")

    def test_sharp_drop_not_counted(self):
        self.site.pages["/a/"] = lawson_page([(str(i), f"品{i}", 100) for i in range(10, 20)])
        self.run_day(self.site, "2026-12-30")  # 10件になった(基準を10件に)
        self.site.pages["/a/"] = lawson_page([("10", "品10", 100)])  # 1件に急減
        st = self.run_day(self.site, "2026-12-31")
        self.assertEqual(st["regular_low"], 1)
        st = self.run_day(self.site, "2027-01-01")
        self.assertEqual(self.rec("11")["status"], "on_sale")  # 急減の2回は正常に数えない
        st = self.run_day(self.site, "2027-01-02")  # 3回目で受け入れる(1回目の正常)
        self.assertEqual(self.rec("11")["status"], "on_sale")
        self.run_day(self.site, "2027-01-03")  # 2回目の正常
        self.assertEqual(self.rec("11")["status"], "ended")

    def test_mass_end_held(self):
        regular.CONFIG["regular_end_max_per_run"] = 1
        self.site.pages["/a/"] = lawson_page([])
        self.site.pages["/b/"] = lawson_page([])
        self.run_day(self.site, "2026-12-30")
        st = self.run_day(self.site, "2026-12-31")
        self.assertEqual(st["regular_end_held"], 3)
        self.assertEqual(self.rec("1")["status"], "on_sale")


class TestCrawlSummary(unittest.TestCase):
    def test_regular_failed_is_problem(self):
        problems = crawl.collect_problems({"lawson": {"regular_failed": "fetch a: x"}, "seven": {}})
        self.assertEqual(problems["regular_failed"], ["lawson"])

    def test_notify_mentions_regular_failed(self):
        import notify
        summary = {"new": {}, "blocked": [], "list_failed": [], "errors": [], "regular_failed": ["lawson"],
                   "streaks": {"lawson": 2}, "detail_failed": {}}
        title, body, prio = notify.build_summary_message(summary, {"lawson": "ローソン"})
        self.assertIn("ローソン", title)
        self.assertIn("定番の一覧の取得に失敗(2日連続)", body)
        self.assertEqual(prio, 4)


if __name__ == "__main__":
    unittest.main()
