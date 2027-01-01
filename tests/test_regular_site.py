#!/usr/bin/env python3
"""定番商品の表示(generate_site.py)のテスト。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import generate_site as gs  # noqa: E402


def reg(pid, name="鮭おにぎり", chain="lawson", **kw):
    r = {"chain": chain, "product_id": pid, "kind": "定番", "name": name, "category": "おにぎり",
         "category_slug": "rice", "section": "スタンダード", "price_text": "162円(税込)", "price_excl_tax": None,
         "price_incl_tax": 162, "kcal": 180.0, "kcal_text": "1個当たり180kcal",
         "notes": ["※沖縄地域のローソンではお取り扱いしておりません。"], "regions": None, "region_text": None,
         "region_prefix": None, "area_cap": None,
         "official_url": f"https://www.lawson.co.jp/recommend/original/detail/{pid}_1996.html",
         "list_url": "https://www.lawson.co.jp/recommend/original/rice/",
         "first_seen_at": "2026-12-29T07:00:00+09:00", "last_seen_at": "2026-12-31", "status": "on_sale",
         "ended_observed_at": None,
         "price_history": [{"date": "2026-12-29", "price_excl_tax": None, "price_incl_tax": 162}], "image": None}
    r.update(kw)
    return r


LAWSON = {"slug": "lawson", "name": "ローソン"}


class TestLoad(unittest.TestCase):
    def test_archived_new_product_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "lawson"
            d.mkdir()
            for r in (reg("1"), reg("2")):
                (d / f"{r['product_id']}.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(gs, "REGULAR", Path(tmp)):
                got = gs.load_all_regulars([{"chain": "lawson", "product_id": "1"}])
        self.assertEqual([r["product_id"] for r in got], ["2"])


class TestSection(unittest.TestCase):
    def test_section_groups_and_ended(self):
        html = gs.render_regular_section(LAWSON, [
            reg("1"), reg("2", "昆布", category="おにぎり"), reg("3", "メロンパン", category="ベーカリー"),
            reg("4", "終わった品", status="ended", ended_observed_at="2026-12-31")])
        self.assertIn('id="regular"', html)
        self.assertIn("<h2>定番商品（3品）</h2>", html)
        self.assertIn("<h3>おにぎり（2品）</h3>", html)
        self.assertIn("<h3>公式の一覧から消えた定番（1品）</h3>", html)
        self.assertIn('href="/items/lawson-1.html"', html)
        self.assertIn("2026-12-31に一覧から消えた", html)
        # 公式のカテゴリ順(config の regular_categories)。おにぎり → ベーカリー
        self.assertLess(html.index("おにぎり（"), html.index("ベーカリー（"))
        self.assertEqual(gs.render_regular_section(LAWSON, []), "")

    def test_grid_page_after_body_default_unchanged(self):
        items = [{"chain": "lawson", "product_id": "9", "name": "新商品", "launch_date": "2026-12-29"}]
        a = gs.render_grid_page("t", "d", items, "https://x/")
        b = gs.render_grid_page("t", "d", items, "https://x/", after_body="")
        self.assertEqual(a, b)
        c = gs.render_grid_page("t", "d", items, "https://x/", after_body="<section>定番</section>")
        self.assertIn("<section>定番</section>", c)


class TestItemPage(unittest.TestCase):
    def test_facts_only(self):
        html = gs.render_regular_item_page(reg("1", price_history=[
            {"date": "2026-12-29", "price_excl_tax": None, "price_incl_tax": 162},
            {"date": "2027-01-05", "price_excl_tax": None, "price_incl_tax": 172}], price_incl_tax=172))
        self.assertIn("<h1>鮭おにぎり</h1>", html)
        self.assertIn("定番商品（公式のカテゴリ別の商品一覧に掲載）", html)
        self.assertIn("1個当たり180kcal", html)
        self.assertIn("※沖縄地域のローソンではお取り扱いしておりません。", html)
        self.assertIn("<h2>価格の記録</h2>", html)
        self.assertIn("2027年1月5日", html)
        self.assertIn("アレルギー情報は公式サイトでご確認ください。", html)
        self.assertIn("出典：ローソン公式サイト「おにぎり」の商品一覧（2026年12月31日時点）", html)
        self.assertNotIn("<blockquote", html)  # 説明文は持たない・出さない
        self.assertIn("ローソン「鮭おにぎり」の価格・カロリー（定番商品）", html)

    def test_ended_page(self):
        html = gs.render_regular_item_page(reg("1", status="ended", ended_observed_at="2027-01-10"))
        self.assertIn("一覧から消えた日", html)
        self.assertIn("2027年1月10日", html)
        self.assertIn("公式サイトの商品一覧に載らなくなりました", html)


class TestIndexAndSitemap(unittest.TestCase):
    def test_search_index(self):
        idx = gs.build_search_index([], [reg("1"), reg("2", status="ended")])
        self.assertEqual(idx[0]["u"], "/items/lawson-1.html")
        self.assertEqual(idx[0]["d"], "定番")
        self.assertEqual(idx[1]["d"], "定番（一覧から消えた）")
        self.assertEqual(gs.build_search_index([]), [])

    def test_sitemap_lastmod_not_last_seen(self):
        xml = gs.generate_sitemap([], [], [reg("1", last_seen_at="2027-02-01")])
        self.assertIn("<loc>https://conbini.netaful.jp/items/lawson-1.html</loc><lastmod>2026-12-29</lastmod>", xml)
        self.assertEqual(gs.generate_sitemap([], []), gs.generate_sitemap([], [], []))


if __name__ == "__main__":
    unittest.main()


class TestSevenVariants(unittest.TestCase):
    def test_variants_table_and_card_date(self):
        r = reg("010101", chain="seven", category="手巻おにぎり", kcal=None, kcal_text=None,
                region_text="北海道／関東",
                variants=[
                    {"name": "鮭おにぎり", "price_text": "150円（税込162円）", "price_excl_tax": 150,
                     "price_incl_tax": 162, "regions": ["北海道"], "region_text": "北海道",
                     "official_url": "https://www.sej.co.jp/products/a/item/010101/"},
                    {"name": "鮭おにぎり", "price_text": "160円（税込172.80円）", "price_excl_tax": 160,
                     "price_incl_tax": 172.8, "regions": ["関東"], "region_text": "関東",
                     "official_url": "https://www.sej.co.jp/products/a/item/010101/"},
                ])
        html = gs.render_regular_item_page(r)
        self.assertIn("<h2>地域別の価格</h2>", html)
        self.assertIn("北海道", html)
        self.assertIn("関東", html)
        self.assertIn("一覧で最後に確認", html)
        self.assertIn("2026年12月31日", html)
        card = gs.render_regular_card(r)
        self.assertIn("2026年12月31日に一覧で確認", card)
