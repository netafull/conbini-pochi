#!/usr/bin/env python3
"""定番商品(カテゴリ別の商品一覧)のパーサのテスト。

公式ページのコピーはリポジトリに入れない(規約対策)ので、構造だけをまねた合成HTMLで確かめる。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import parsers  # noqa: E402

LAWSON_HTML = """<html><body>
<article class="productList clearfix">
<h3 class="sec-ttl01">プレミアム</h3>
<ul>
<li><a href="/recommend/original/detail/1536005_1996.html"><p class="img"><img src="x.jpg"></p>
<p class="ttl">プレミアムおにぎり　いくら醤油漬</p>
<p>1包装当たり196kcal</p><p class="price"><span>354</span><span>円(税込)</span></p>
<div class="smalltxt"><ul><li>※沖縄地域のローソンではお取り扱いしておりません。</li></ul></div></a></li>
</ul>
<h3 class="sec-ttl01">スタンダード</h3>
<ul>
<li><p class="img"><a href="/recommend/original/detail/1500001_1996.html"><img src="y.jpg"></a></p>
<p class="ttl">鮭おにぎり</p><p>1個当たり1,180kcal</p>
<p class="price"><span>162</span><span>円(税込)</span></p></li>
<li><a href="/recommend/original/detail/1500002_1996.html"><p class="ttl">からあげクン　パーティーセット</p>
<p class="price"><span>デリバリー価格1,528</span><span>円(税込)</span></p></a></li>
</ul>
</article>
<a href="/recommend/original/detail/9999999_1996.html"><p class="ttl">枠の外</p></a>
</body></html>"""

FAMIMA_HTML = """<html><body><div class="js-goods-inner">
<ul><li class="ly-mod-layout-clm"><div class="ly-mod-infoset3 js-imgbox-size-rel">
<input type="hidden" name="metaData" value="{&#034;tags&#034;:[&#034;familymart:goods/category/omusubi&#034;],&#034;salesArea&#034;:[&#034;hokkaido&#034;,&#034;kanto&#034;,&#034;chugoku_shikoku&#034;]}">
<a href="https://www.family.co.jp/goods/omusubi/0410113.html" class="ly-mod-infoset3-link">
<p class="ly-mod-infoset3-name">手巻　シーチキン®マヨネーズ</p>
<p class="ly-mod-infoset3-price">
 184円
   （税込198円）
 </p></a>
<p class="ly-mod-infoset3-notes">
 発売地域：北海道、関東、中国・四国</p></div></li>
<li class="ly-mod-layout-clm"><div class="ly-mod-infoset3 js-imgbox-size-rel">
<input type="hidden" name="metaData" value="{&#034;salesArea&#034;:[&#034;hokuriku&#034;]}">
<a href="https://www.family.co.jp/goods/omusubi/0415323.html" class="ly-mod-infoset3-link">
<p class="ly-mod-infoset3-img"><span class="ly-mod-infoset3-cap">北陸限定</span></p>
<p class="ly-mod-infoset3-name">【北陸】青磯海苔　海老マヨネーズ</p>
<p class="ly-mod-infoset3-price">227円（税込245円）</p></a>
<p class="ly-mod-infoset3-notes">発売地域：北陸</p></div></li>
</ul></div></body></html>"""


class TestLawsonCategory(unittest.TestCase):
    def test_cards_both_forms(self):
        items = parsers.parse_lawson_category(LAWSON_HTML)
        self.assertEqual([i["product_id"] for i in items], ["1536005", "1500001"])
        a, b = items
        self.assertEqual(a["name"], "プレミアムおにぎり　いくら醤油漬")
        self.assertEqual(a["price_text"], "354円(税込)")
        self.assertEqual(a["kcal"], 196.0)
        self.assertEqual(a["section"], "プレミアム")
        self.assertEqual(a["notes"], ["※沖縄地域のローソンではお取り扱いしておりません。"])
        self.assertEqual(a["detail_url"], "/recommend/original/detail/1536005_1996.html")
        # 画像だけが <a> の中にある形
        self.assertEqual(b["name"], "鮭おにぎり")
        self.assertEqual(b["kcal"], 1180.0)
        self.assertEqual(b["section"], "スタンダード")
        self.assertEqual(b["notes"], [])

    def test_delivery_set_and_outside_cards_skipped(self):
        names = [i["name"] for i in parsers.parse_lawson_category(LAWSON_HTML)]
        self.assertNotIn("からあげクン　パーティーセット", names)
        self.assertNotIn("枠の外", names)

    def test_no_frame_is_none(self):
        self.assertIsNone(parsers.parse_lawson_category("<html><body>メンテナンス中</body></html>"))
        self.assertEqual(parsers.parse_lawson_category('<article class="productList"></article>'), [])


class TestFamilymartCategory(unittest.TestCase):
    def test_cards(self):
        items = parsers.parse_familymart_category(FAMIMA_HTML)
        self.assertEqual([i["product_id"] for i in items], ["0410113", "0415323"])
        a, b = items
        self.assertEqual(a["name"], "手巻　シーチキン®マヨネーズ")
        self.assertEqual(a["price_text"], "184円（税込198円）")
        self.assertEqual(parsers.parse_price_pair(a["price_text"]), (184, 198))
        self.assertEqual(a["regions"], ["北海道", "関東", "中国・四国"])
        self.assertEqual(a["area_text"], "北海道、関東、中国・四国")
        self.assertIsNone(a["region_prefix"])
        self.assertEqual(b["name"], "青磯海苔　海老マヨネーズ")
        self.assertEqual(b["region_prefix"], "北陸")
        self.assertEqual(b["cap"], "北陸限定")

    def test_no_frame_is_none(self):
        self.assertIsNone(parsers.parse_familymart_category("<html></html>"))


if __name__ == "__main__":
    unittest.main()


def seven_card(code, name, price, region):
    return (f'<div class="list_inner -item-code-{code}"><figure><a href="/products/a/item/{code}/">'
            f'<img src="x.jpg"></a></figure><div class="item_ttl"><p><a href="/products/a/item/{code}/">'
            f'{name}</a></p></div><div class="item_price"><p>{price}</p></div>'
            f'<div class="item_launch"><p></p></div>'
            f'<div class="item_region"><p>販売地域：{region}</p></div></div></div></div>')


SEVEN_HTML = ("<html><body><p>3件中 1-3件表示</p>"
              + seven_card("010101", "手巻おにぎり　鮭", "150円（税込162円）", "北海道")
              + seven_card("010101", "手巻おにぎり　鮭", "160円（税込172.80円）", "関東")
              + seven_card("010102", "手巻おにぎり　鮭", "150円（税込162円）", "九州")
              + "</body></html>")


class TestSevenCategory(unittest.TestCase):
    def test_same_code_grouped_same_name_separate(self):
        items = parsers.parse_seven_category(SEVEN_HTML)
        self.assertEqual([i["product_id"] for i in items], ["010101", "010102"])
        a = items[0]
        self.assertEqual(len(a["variants"]), 2)
        self.assertEqual([v["region_text"] for v in a["variants"]], ["北海道", "関東"])
        self.assertEqual(a["variants"][1]["price_text"], "160円（税込172.80円）")
        self.assertEqual(a["regions"], ["北海道", "関東"])
        self.assertEqual(a["detail_url"], "/products/a/item/010101/")
        self.assertEqual(len(items[1]["variants"]), 1)

    def test_no_frame_and_incomplete_are_none(self):
        self.assertIsNone(parsers.parse_seven_category("<html><body>メンテナンス中</body></html>"))
        self.assertIsNone(parsers.parse_seven_category("<p>121件中 1-100件表示</p>"))
