#!/usr/bin/env python3
"""6社（セブンイレブン・ファミリーマート・ローソン・デイリーヤマザキ・ミニストップ・セイコーマート）のHTMLから商品情報を
取り出す純粋関数群。ネットワークには一切触れない（テストからfixtureを渡して
呼べるようにするため）。html.parserは使わず正規表現で十分な程度に構造が
単純なので正規表現で抜き出す。

各 parse_*_detail() は取得失敗（テンプレートはあるが本文が無い等）のとき
None を返す。呼び出し側はNoneを「次回再試行」対象として扱う。
"""

from __future__ import annotations

import datetime
import html as html_lib
import re


def _unescape(s: str | None) -> str | None:
    if s is None:
        return None
    return html_lib.unescape(s).strip()


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)


# ---------------------------------------------------------------------------
# 共通: 栄養成分・価格
# ---------------------------------------------------------------------------

def parse_price_yen(text: str) -> int | None:
    m = re.search(r"([\d,]+)\s*円", text or "")
    if not m:
        return None
    return int(m.group(1).replace(",", ""))


def parse_price_pair(text: str) -> tuple[float | None, float | None]:
    """「248円（税込267.84円）」「221円（税込238円）」「297円(税込)」を
    (税抜, 税込) に分解する。税抜が無い(ローソン)場合は None。
    """
    if not text:
        return None, None
    text = text.replace("（", "(").replace("）", ")")
    incl_m = re.search(r"税込\s*([\d,]+(?:\.\d+)?)\s*円", text)
    incl = float(incl_m.group(1).replace(",", "")) if incl_m else None
    excl_m = re.match(r"\s*([\d,]+(?:\.\d+)?)\s*円", text)
    excl = float(excl_m.group(1).replace(",", "")) if excl_m else None
    if excl is not None and excl == int(excl):
        excl = int(excl)
    if incl is not None and incl == int(incl):
        incl = int(incl)
    # 「297円(税込)」のように税込だけの表記では、先頭の数字が税抜ではなく
    # 税込そのものを指す。"(税込)"が直後に続き、その中に金額が無い場合は
    # 税込専用表記と判断し、先頭の数字をinclに回してexclは無しとする
    if re.search(r"円\s*\(税込\)\s*$", text) and incl is None:
        incl = excl
        excl = None
    return excl, incl


def parse_launch_date_iso(text: str) -> str | None:
    """「2026年09月22日」「2026年9月22日」「2026.09.29」を ISO 日付にする。"""
    if not text:
        return None
    m = re.search(r"(\d{4})[年.](\d{1,2})[月.](\d{1,2})", text)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}"


# ---------------------------------------------------------------------------
# セブンイレブン
# ---------------------------------------------------------------------------

SEVEN_ITEM_BLOCK_RE = re.compile(
    r'<div class="list_inner\s+-item-code-(\d{6})">(.*?)</div>\s*</div>\s*</div>',
    re.S,
)

# 一覧はカードごとに固定要素が並ぶので、コードで区切ってから個々を正規表現で抜く
SEVEN_CARD_SPLIT_RE = re.compile(r'-item-code-(\d{6})"')


def parse_seven_list(html: str) -> list[dict]:
    """一覧HTMLから商品カードを抜き出す。1商品につき地域ごとに複数行になりうる
    (セブンは地域別に別URLを持つため、同じ6桁コードが複数回現れる)。
    """
    items: list[dict] = []
    # list_inner を起点に、次の list_inner の手前までを1カードとして扱う
    starts = [
        (m.start(), m.group(1))
        for m in re.finditer(r'<div class="list_inner\s+-item-code-(\d{6})">', html)
    ]
    for i, (pos, code) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(html)
        block = html[pos:end]

        name_m = re.search(r'item_ttl">\s*<p>\s*<a[^>]*>(.*?)</a>', block, re.S)
        price_m = re.search(r'item_price">\s*<p>(.*?)</p>', block, re.S)
        launch_m = re.search(r'item_launch">\s*<p>(.*?)</p>', block, re.S)
        region_m = re.search(r'item_region">\s*<p>(.*?)</p>', block, re.S)
        url_m = re.search(r'<figure>\s*<a href="([^"]+)"', block)

        if not (name_m and url_m):
            continue
        items.append(
            {
                "product_id": code,
                "name": _unescape(_strip_tags(name_m.group(1))),
                "price_text": _unescape(_strip_tags(price_m.group(1))) if price_m else "",
                "launch_text": _unescape(_strip_tags(launch_m.group(1))) if launch_m else "",
                "region_text": _unescape(_strip_tags(region_m.group(1))) if region_m else "",
                "detail_url": url_m.group(1),
            }
        )
    return items


def parse_seven_detail(html: str) -> dict | None:
    """商品詳細（地域別ページ1枚ぶん）を解析する。

    テンプレートには非表示の `blacklist_error` ブロック(-item-code-hide-NNNNNN)
    が必ず存在する。表示用ブロック(-item-code-NNNNNN、hideを含まない)の中身が
    無ければ取得失敗として None を返す。
    """
    # 可視ブロック（クラス名に "-hide-" を含まない方）を取り出す
    m = re.search(
        r'<div class="detail_wrap -item-code-(?!hide-)(\d{6})">(.*?)<div class="allergy">(.*?)</div>\s*</div>',
        html,
        re.S,
    )
    if not m:
        return None
    code, body, allergy_block = m.group(1), m.group(2), m.group(3)

    name_m = re.search(r'item_ttl">\s*<h1>(.*?)</h1>', body, re.S)
    text_m = re.search(r'item_text">\s*<p>(.*?)</p>', body, re.S)
    price_m = re.search(r'item_price">\s*<p>(.*?)</p>', body, re.S)
    launch_m = re.search(r'item_launch">\s*<p>(.*?)</p>', body, re.S)
    region_m = re.search(r'item_region">\s*<p>(.*?)</p>', body, re.S)

    if not (text_m and price_m):
        # 本文が無ければ取得失敗（blacklist状態）とみなす
        return None

    # アレルゲン: 特定原材料8品目 dd のテキスト。「なし」ならリストは空
    allergen_m = re.search(r"特定原材料8品目</dt>\s*<dd>(.*?)</dd>", allergy_block, re.S)
    allergen_text = _unescape(_strip_tags(allergen_m.group(1))) if allergen_m else ""
    allergens = [] if (not allergen_text or allergen_text == "なし") else re.split(
        r"[・,、]", allergen_text
    )

    # 栄養成分: <tr><th>栄養成分</th><td>...raw...</td></tr>
    nutrition_m = re.search(r"栄養成分</th>\s*<td>(.*?)</td>", allergy_block, re.S)
    nutrition_raw = _unescape(_strip_tags(nutrition_m.group(1))) if nutrition_m else ""
    nutrition = parse_nutrition_seven(nutrition_raw) if nutrition_raw else None

    region_text = _unescape(_strip_tags(region_m.group(1))) if region_m else ""
    region_text = re.sub(r"^販売地域[：:]\s*", "", region_text or "")
    regions = [r for r in re.split(r"[・,、]", region_text) if r] if region_text else []

    return {
        "product_id": code,
        "name": _unescape(_strip_tags(name_m.group(1))) if name_m else None,
        "description": _unescape(_strip_tags(text_m.group(1))),
        "price_text": _unescape(_strip_tags(price_m.group(1))),
        "launch_text": _unescape(_strip_tags(launch_m.group(1))) if launch_m else "",
        "region_text": region_text,
        "regions": regions,
        "allergens": allergens,
        "nutrition": nutrition,
    }


def parse_nutrition_seven(raw: str) -> dict:
    """「熱量：329kcal、たんぱく質：16.0g、脂質：5.0g、炭水化物：57.5g
    （糖質：52.5g、食物繊維：5.0g）、食塩相当量：1.4g」を分解する。
    """
    def grab(label: str) -> float | None:
        m = re.search(label + r"[：:]\s*([\d.]+)", raw)
        return float(m.group(1)) if m else None

    return {
        "kcal": grab("熱量"),
        "protein_g": grab("たんぱく質"),
        "fat_g": grab("脂質"),
        "carbs_g": grab("炭水化物"),
        "sugar_g": grab("糖質"),
        "fiber_g": grab("食物繊維"),
        "salt_g": grab("食塩相当量"),
        "raw": raw,
    }


# ---------------------------------------------------------------------------
# ファミリーマート
# ---------------------------------------------------------------------------

FAMIMA_REGION_LABELS = [
    "北海道", "東北", "関東", "東海", "北陸", "関西", "中国・四国", "九州", "沖縄",
]


def split_famima_name(raw_name: str) -> tuple[str, str | None]:
    """「【北海道・東海】青磯海苔　海老天むす」から地域プレフィックスを分離する。"""
    m = re.match(r"^【([^】]+)】\s*(.*)$", raw_name)
    if m:
        return m.group(2), m.group(1)
    return raw_name, None


def parse_familymart_list(html: str) -> list[dict]:
    """商品カード一覧を抜き出す。

    ネスト構造(div>div>div)が深く`</div>`を数えて閉じを探すのは煩雑なので、
    セブン・ローソンと同じく次のカード開始位置までをカード本体とみなす。
    """
    items: list[dict] = []
    starts = [
        m.start() for m in re.finditer(r'<div class="ly-mod-infoset3[^"]*">', html)
    ]
    for i, pos in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(html)
        block = html[pos:end]
        meta_m = re.search(r'name="metaData" value="([^"]*)"', block)
        url_m = re.search(
            r'<a href="(https://www\.family\.co\.jp/goods/[a-z0-9]+/\d+\.html)"', block
        )
        cate_m = re.search(r'ly-mod-infoset3-cate">([^<]*)</p>', block)
        ttl_m = re.search(r'ly-mod-infoset3-ttl">(.*?)</h3>', block, re.S)
        price_m = re.search(r'ly-mod-infoset3-txt">(.*?)</p>', block, re.S)
        notes = re.findall(r'ly-mod-infoset3-notes">\s*(.*?)\s*</p>', block, re.S)

        if not (url_m and ttl_m):
            continue
        raw_name = _unescape(_strip_tags(ttl_m.group(1)))
        name, region_prefix = split_famima_name(raw_name)
        items.append(
            {
                "product_id": url_m.group(1).rsplit("/", 1)[-1].replace(".html", ""),
                "name": name,
                "region_prefix": region_prefix,
                "category": _unescape(_strip_tags(cate_m.group(1))) if cate_m else "",
                "price_text": _unescape(_strip_tags(price_m.group(1))) if price_m else "",
                "sales_area_meta": meta_m.group(1) if meta_m else "",
                "notes": [_unescape(_strip_tags(n)) for n in notes],
                "detail_url": url_m.group(1),
            }
        )
    return items


FAMIMA_LIST_WEEK_RE = re.compile(
    r"新商品&nbsp;\(?\s*(\d{1,2})/(\d{1,2})\s*[～~]\s*(\d{1,2})/(\d{1,2})\)?"
)


def parse_familymart_list_week_start(html: str, reference_date: datetime.date) -> str | None:
    """一覧見出し「今週の新商品 (09/22～09/28)」等から週の開始日(ISO)を取る。

    見出しには年が無い(MM/DD表記のみ)ため、reference_date(クロール実行日)に
    最も近い年を採用する。年またぎ(12/29〜01/04等)でも、実行日に近い方の
    年を選ぶことで正しく解決できる。
    """
    m = FAMIMA_LIST_WEEK_RE.search(html)
    if not m:
        return None
    start_month, start_day, _end_month, _end_day = (int(x) for x in m.groups())
    best: datetime.date | None = None
    best_diff: int | None = None
    for year in (reference_date.year - 1, reference_date.year, reference_date.year + 1):
        try:
            candidate = datetime.date(year, start_month, start_day)
        except ValueError:
            continue
        diff = abs((candidate - reference_date).days)
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best = candidate
    return best.isoformat() if best else None


def parse_familymart_detail(html: str) -> dict | None:
    lead_m = re.search(r'ly-goods-lead">(.*?)</p>', html, re.S)
    # ly-kakaku-usual の中身には「（税込」「）」がそれぞれ入れ子の<span>で
    # 囲まれている(例: 406円<span>（税込</span>438円<span>）</span>)。
    # 外側spanの閉じ(</span></span>と連続する箇所)まで取ってからタグを除去する
    price_m = re.search(r'ly-kakaku-usual">(.*?)</span>\s*</span>', html, re.S)
    # ly-goods-spec の <li> は今のところ「発売日：…」だけ。発売日は launch_text で
    # 別に持つので、それ以外の <li> があるときだけ規格として残す
    spec_ul = re.search(r'ly-goods-spec">(.*?)</ul>', html, re.S)
    spec_lis = [
        t for t in (
            _unescape(_strip_tags(li)).strip()
            for li in re.findall(r"<li[^>]*>(.*?)</li>", spec_ul.group(1) if spec_ul else "", re.S)
        )
        if t and not t.startswith("発売日")
    ]
    launch_m = re.search(r"発売日[：:]\s*(\d{4}年\d{1,2}月\d{1,2}日)", html)

    if not lead_m:
        # 本文が無ければ取得失敗として扱う
        return None

    # 地域タグ: ly-reg-tag(該当) / ly-reg-tag-none(非該当)。先頭2つ("注目"
    # "発売地域"のラベル)を除いた9件が北海道〜沖縄に対応する
    tag_matches = re.findall(
        r'<p class="(ly-reg-tag(?:-none)?)\s*">([^<]*)</p>', html
    )
    regions: list[str] = []
    pref_tags = [t for t in tag_matches if t[1].strip() in FAMIMA_REGION_LABELS]
    for cls, label in pref_tags:
        if cls == "ly-reg-tag":
            regions.append(label.strip())

    nutrition = None
    nut_m = re.search(r'item_nutritional_info">(.*?)</div>', html, re.S)
    if nut_m:
        titles = re.findall(r'class="tit_nut">([^<]+)<br', nut_m.group(1))
        values = re.findall(r'class="con_nut">([\d.]+)', nut_m.group(1))
        table = dict(zip([t.strip() for t in titles], values))
        nutrition = {
            "kcal": _to_float(table.get("熱量")),
            "protein_g": _to_float(table.get("たんぱく質")),
            "fat_g": _to_float(table.get("脂質")),
            "carbs_g": _to_float(table.get("炭水化物")),
            "sugar_g": None,
            "fiber_g": None,
            "salt_g": _to_float(table.get("食塩相当量")),
            "raw": nut_m.group(1),
        }

    allergens = None
    alg_m = re.search(r'item_allergen">(.*?)</div>\s*</div>', html, re.S)
    if alg_m:
        allergens = re.findall(r'alt="([^"]+)"', alg_m.group(1))

    return {
        "description": _unescape(_strip_tags(lead_m.group(1))),
        "price_text": _unescape(_strip_tags(price_m.group(1))) if price_m else "",
        "launch_text": launch_m.group(1) if launch_m else "",
        "regions": regions,
        "spec_text": " / ".join(spec_lis),
        "nutrition": nutrition,
        "allergens": allergens,
    }


def _to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# ローソン
# ---------------------------------------------------------------------------

def parse_meta_refresh(html: str) -> str | None:
    m = re.search(
        r'<meta[^>]*http-equiv=["\']refresh["\'][^>]*content=["\'][^;]*;\s*URL=([^"\']+)',
        html,
        re.I,
    )
    return m.group(1) if m else None


def parse_lawson_nav_urls(html: str) -> list[str]:
    """発売日別ページへのリンク一覧(現在のページ自身は含まれないので、
    呼び出し側で最初にたどり着いたURLも合わせて対象にすること)。"""
    nav_m = re.search(r'<ul class="contentsNav">(.*?)</ul>', html, re.S)
    if not nav_m:
        return []
    return re.findall(r'<a href="([^"]+)">', nav_m.group(1))


def parse_lawson_list(html: str) -> list[dict]:
    """商品カード一覧を抜き出す。

    各カードは `<li><a href="/recommend/original/detail/...">...</a>
    [<div class="smalltxt">...(自身も<li>を含む)...</div>]</li>` という形で、
    末尾の注記divが入れ子の<li>を持つことがあるため、`</li>`を頼りに閉じを
    探すと注記側の内側の</li>で止まってしまう。代わりにカード開始位置
    (`<a href="/recommend/original/detail/...`)で区切る。
    """
    items: list[dict] = []
    list_m = re.search(r'<ul class="col-3\s+heightLineParent">', html)
    if not list_m:
        return items
    # 商品リンクは col-3 のグリッド内にしか現れないため、開始位置以降の
    # 全体から拾えばよい(終端を`</ul>`で探すと、末尾の注記div自身が持つ
    # 入れ子の`<ul><li>...</li></ul>`に引っかかって早期に止まってしまう)
    body = html[list_m.end():]

    starts = [
        m.start()
        for m in re.finditer(r'<a href="(/recommend/original/detail/[^"]+)"', body)
    ]
    for i, pos in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(body)
        block = body[pos:end]
        url_m = re.search(r'<a href="([^"]+)"', block)
        ttl_m = re.search(r'class="ttl">([^<]*)</p>', block)
        price_m = re.search(r'class="price">(.*?)</p>', block, re.S)
        date_m = re.search(r'class="date">.*?<span>([^<]*)</span>', block, re.S)
        note_m = re.search(r'class="smalltxt"[^>]*>(.*?)</div>', block, re.S)
        if not (url_m and ttl_m):
            continue
        url = url_m.group(1)
        pid = url.rsplit("/", 1)[-1].split("_", 1)[0]
        items.append(
            {
                "product_id": pid,
                "name": _unescape(ttl_m.group(1)),
                "price_text": _unescape(_strip_tags(price_m.group(1))) if price_m else "",
                "launch_text": _unescape(date_m.group(1)) if date_m else "",
                "note": _unescape(_strip_tags(note_m.group(1))) if note_m else "",
                "detail_url": url,
            }
        )
    return items


LAWSON_ALLERGEN_28 = [
    "えび", "かに", "くるみ", "小麦", "そば", "卵", "乳成分",
    "落花生", "アーモンド", "あわび", "いか", "いくら", "オレンジ", "カシューナッツ",
    "キウイフルーツ", "牛肉", "ごま", "さけ", "さば", "大豆", "鶏肉",
    "バナナ", "豚肉", "マカダミアナッツ", "もも", "やまいも", "りんご", "ゼラチン",
]


def parse_lawson_detail(html: str) -> dict | None:
    text_m = re.search(r'<p class="text">(.*?)</p>', html, re.S)
    price_m = re.search(r'<dl class="price">.*?<dd>(.*?)</dd>', html, re.S)
    if not (text_m and price_m):
        return None

    spec_m = re.search(r'<dl class="detail">(.*?)</dl>', html, re.S)
    spec_text = ""
    if spec_m:
        dt = re.search(r"<dt>([^<]*)</dt>", spec_m.group(1))
        dd = re.search(r"<dd>([^<]*)</dd>", spec_m.group(1))
        if dt and dd:
            spec_text = f"{_unescape(dt.group(1))}: {_unescape(dd.group(1))}"

    nutrition = None
    nut_m = re.search(
        r'class="nutritionFacts_table[^"]*">(.*?)</div>\s*</div>\s*</div>', html, re.S
    )
    if nut_m:
        block = nut_m.group(1)
        pairs = re.findall(r"<dt>([^<]*)</dt>\s*<dd>([^<]*)</dd>", block)
        table = {k.strip(): v.strip() for k, v in pairs}
        nutrition = {
            "kcal": _to_float(re.sub("[^0-9.]", "", table.get("熱量", ""))),
            "protein_g": _to_float(re.sub("[^0-9.]", "", table.get("たんぱく質", ""))),
            "fat_g": _to_float(re.sub("[^0-9.]", "", table.get("脂質", ""))),
            "carbs_g": _to_float(re.sub("[^0-9.]", "", table.get("炭水化物", ""))),
            "sugar_g": _to_float(re.sub("[^0-9.]", "", table.get("糖質", ""))),
            "fiber_g": _to_float(re.sub("[^0-9.]", "", table.get("食物繊維", ""))),
            "salt_g": _to_float(re.sub("[^0-9.]", "", table.get("食塩相当量", ""))),
            "raw": block,
        }

    allergens = None
    alg_m = re.search(r'class="allergie_table[^"]*">(.*?)<ul>', html, re.S)
    if alg_m:
        cells = re.findall(r'<td([^>]*)>([^<]*)</td>', alg_m.group(1))
        on_names = [name for attrs, name in cells if 'class="on"' in attrs]
        allergens = on_names

    return {
        "description": _unescape(_strip_tags(text_m.group(1))),
        "price_text": _unescape(_strip_tags(price_m.group(1))),
        "spec_text": spec_text,
        "nutrition": nutrition,
        "allergens": allergens,
    }


# ---------------------------------------------------------------------------
# デイリーヤマザキ
# ---------------------------------------------------------------------------
# 商品詳細は別ページではなく、/new/ 1枚の中のモーダル(<div id="product130607"
# class="c-products-modal">)。idの数字はWordPressの投稿IDで、日付や連番を含まず安定。
# 発売日はモーダルには無く、一覧側の見出し(「10月13日（火）発売の新商品」)と、
# その下に並ぶ商品リンク(<a href="#product130607">)の位置関係から決める。

DAILYYAMAZAKI_MODAL_RE = re.compile(r'<div id="product(\d+)" class="c-products-modal">')
DAILYYAMAZAKI_HEADING_RE = re.compile(r'<h3 class="c-title03">(.*?)</h3>', re.S)
DAILYYAMAZAKI_LINK_RE = re.compile(r'<a href="#product(\d+)"')


def resolve_month_day(month: int, day: int, reference_date: datetime.date) -> str | None:
    """年の無い「月/日」を、reference_date(クロール実行日)に最も近い年で補ってISO日付にする。
    年またぎ(12月に1月発売分が載る等)でも、近い方の年を選べば正しく解決できる。"""
    best: datetime.date | None = None
    best_diff: int | None = None
    for year in (reference_date.year - 1, reference_date.year, reference_date.year + 1):
        try:
            candidate = datetime.date(year, month, day)
        except ValueError:
            continue
        diff = abs((candidate - reference_date).days)
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best = candidate
    return best.isoformat() if best else None


def parse_dailyyamazaki_launch_dates(html: str, today: datetime.date) -> dict[str, tuple[str, str | None]]:
    """一覧部分(最初のモーダルより前)の見出しと商品リンクから、
    {商品ID: (見出しの原文, 発売日ISO)} を作る。

    見出しは「10月13日（火）発売の新商品」「10月度(10月15日(木)発売)のデイリーホット新商品」
    の2種類があり、どちらも最初に現れる「M月D日」が発売日。商品リンクは、直前の見出しの
    ものとみなす。
    """
    first_modal = DAILYYAMAZAKI_MODAL_RE.search(html)
    listing = html[: first_modal.start()] if first_modal else html
    events: list[tuple[int, str, str]] = []
    for m in DAILYYAMAZAKI_HEADING_RE.finditer(listing):
        events.append((m.start(), "heading", _unescape(_strip_tags(m.group(1)))))
    for m in DAILYYAMAZAKI_LINK_RE.finditer(listing):
        events.append((m.start(), "link", m.group(1)))
    events.sort()

    result: dict[str, tuple[str, str | None]] = {}
    heading_text = ""
    heading_date: str | None = None
    for _pos, kind, value in events:
        if kind == "heading":
            heading_text = value
            md = re.search(r"(\d{1,2})月(\d{1,2})日", value)
            heading_date = resolve_month_day(int(md.group(1)), int(md.group(2)), today) if md else None
        elif heading_text and value not in result:
            result[value] = (heading_text, heading_date)
    return result


def parse_dailyyamazaki_list(html: str, today: datetime.date) -> list[dict]:
    """/new/ のモーダルを1件ずつ取り出す。todayは発売日の年を補うための基準日(JST)。

    栄養成分は「熱量：214kcal」だけが載る商品がある(無い商品も多い)。たんぱく質等の
    項目はページに存在しないので、熱量のみ持つ。アレルゲンは画像のalt(卵・小麦・乳成分等)
    と、画像にならない品目の文字列(<li class="other">)の両方から集める。
    """
    launch_by_id = parse_dailyyamazaki_launch_dates(html, today)
    starts = list(DAILYYAMAZAKI_MODAL_RE.finditer(html))
    items: list[dict] = []
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(html)
        block = html[m.end():end]
        pid = m.group(1)

        name_m = re.search(r'<h3 class="ttl"[^>]*>(.*?)</h3>', block, re.S)
        if not name_m:
            continue
        num_m = re.search(r'<span class="num">\s*([\d,]+(?:\.\d+)?)\s*</span>', block)
        tax_m = re.search(r'<span class="tax">(.*?)</span>', block, re.S)
        txt_m = re.search(r'<p class="txt01">(.*?)</p>', block, re.S)
        kcal_m = re.search(r'<p class="kcal">\s*熱量[：:]\s*([\d.]+)\s*kcal', block)
        cate_alts = re.findall(
            r'<ul class="cate">(.*?)</ul>', block, re.S
        )
        categories = re.findall(r'alt="([^"]+)"', cate_alts[0]) if cate_alts else []
        categories = [c for c in categories if c != "DailyHot"]  # 販売形態のバッジで、食品カテゴリではない

        price_text = ""
        if num_m:
            price_text = num_m.group(1) + "円" + (_unescape(_strip_tags(tax_m.group(1))) if tax_m else "")

        allergens = None
        alg_m = re.search(r'<section class="allergen">(.*?)</section>', block, re.S)
        if alg_m:
            allergens = [_unescape(a) for a in re.findall(r'<li><img[^>]*alt="([^"]+)"', alg_m.group(1))]
            for other in re.findall(r'<li class="other">(.*?)</li>', alg_m.group(1), re.S):
                text = _unescape(_strip_tags(other)) or ""
                text = text.replace("※その他", "").replace("を含む。", "")
                for name in re.split(r"[、,・「」\s　]+", text):
                    if name and name not in allergens:
                        allergens.append(name)

        launch_text, launch_date = launch_by_id.get(pid, ("", None))
        items.append(
            {
                "product_id": pid,
                "name": _unescape(_strip_tags(name_m.group(1))),
                "category": categories[0] if categories else None,
                "price_text": price_text,
                "description": _unescape(_strip_tags(txt_m.group(1))) if txt_m else None,
                "nutrition": (
                    {
                        "kcal": float(kcal_m.group(1)),
                        "protein_g": None, "fat_g": None, "carbs_g": None,
                        "sugar_g": None, "fiber_g": None, "salt_g": None,
                        "raw": f"熱量：{kcal_m.group(1)}kcal",
                    }
                    if kcal_m else None
                ),
                "allergens": allergens,
                "launch_text": launch_text,
                "launch_date": launch_date,
            }
        )
    return items


# ---------------------------------------------------------------------------
# ミニストップ
# ---------------------------------------------------------------------------
# 一覧は JSON(/syohin/js/recommend.json)。要素は {price, release, region, title, link,
# image, new} で、priceは「本体価格168円<br>(税込181.44円)」、releaseは「2026年10月13日」、
# linkは「/syohin/products/detail053758.html」。商品IDはlinkの数字(日付等を含まない。
# 同名の地域別商品は別コード)。詳細ページ(静的HTML)に価格・発売地域・発売日・商品特徴
# (説明文)があり、カテゴリはパンくず(Home > 商品情報 > お寿司 > 商品名)の3番目。
# 栄養成分・アレルゲンは新商品の詳細ページに載っていない(店内加工品の検索ページは別物)ので、
# nutrition / allergens は取らない(=呼び出し側でnull)。

MINISTOP_DETAIL_ID_RE = re.compile(r"detail(\d+)\.html")


def ministop_price_text(raw: str | None) -> str:
    """「本体価格168円<br>(税込181.44円)」を parse_price_pair が読める
    「168円(税込181.44円)」にする。「本体価格」の接頭辞が無ければそのまま。"""
    text = _unescape(_strip_tags(raw or "")) or ""
    text = re.sub(r"\s+", "", text)
    return text.replace("本体価格", "", 1)


def ministop_regions(region_text: str | None) -> list[str] | None:
    """「東北、関東、東海」→ ["東北", "関東", "東海"]。「全国」始まり(「全国※エリアにより
    発売日が異なります。」を含む)は地域の絞り込みが無いのでNone(表示はregion_textを使う)。"""
    text = (region_text or "").strip()
    if not text or text.startswith("全国"):
        return None
    text = text.split("※")[0]
    regions = [r.strip() for r in re.split(r"[、,・]", text) if r.strip()]
    return regions or None


def parse_ministop_recommend(json_text: str) -> list[dict]:
    """recommend.json を {product_id, name, price_text, launch_text, launch_date,
    region_text, detail_url} のリストにする。JSONが壊れていれば ValueError。
    配列でない・商品IDやタイトルが取れない要素は読み飛ばす(結果が空なら呼び出し側が
    「一覧が空」として扱う)。画像は保存も表示もしないので読まない。"""
    import json

    try:
        data = json.loads(json_text)
    except (ValueError, TypeError) as e:
        raise ValueError(f"invalid json: {e}") from e
    if not isinstance(data, list):
        return []
    items: list[dict] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        link = str(row.get("link") or "")
        id_m = MINISTOP_DETAIL_ID_RE.search(link)
        name = _unescape(_strip_tags(str(row.get("title") or "")))
        if not id_m or not name:
            continue
        launch_text = _unescape(str(row.get("release") or "")) or ""
        items.append(
            {
                "product_id": id_m.group(1),
                "name": name,
                "price_text": ministop_price_text(row.get("price")),
                "launch_text": launch_text,
                "launch_date": parse_launch_date_iso(launch_text),
                "region_text": _unescape(_strip_tags(str(row.get("region") or ""))) or None,
                "detail_url": link,
            }
        )
    return items


def parse_ministop_detail(html: str) -> dict | None:
    """商品詳細ページから価格・発売地域・発売日・商品特徴・カテゴリを取り出す。
    価格・発売地域・発売日・商品特徴の表(<div class="detailBlock">)が無ければNone。"""
    block_m = re.search(r'<div class="detailBlock">(.*?)</div>', html, re.S)
    if not block_m:
        return None
    fields: dict[str, str] = {}
    for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", block_m.group(1), re.S):
        fields[_unescape(_strip_tags(dt)) or ""] = dd

    def text_of(key: str) -> str | None:
        dd = fields.get(key)
        if dd is None:
            return None
        return _unescape(_strip_tags(dd)) or None

    name_m = re.search(r'<h1 class="title01"><span class="headTx1">(.*?)</span>', html, re.S)
    # パンくず: Home > 商品情報 > カテゴリ > 商品名(最後だけリンクではない)
    category = None
    nav_m = re.search(r'<div class="topicNav">(.*?)</div>', html, re.S)
    if nav_m:
        crumbs = [
            _unescape(_strip_tags(c)) or ""
            for c in re.findall(r"<li><a [^>]*>(.*?)</a></li>", nav_m.group(1), re.S)
        ]
        crumbs = [c for c in crumbs if c not in ("Home", "商品情報")]
        category = crumbs[0] if crumbs else None
    launch_text = text_of("発売日")
    price_dd = fields.get("価格")
    return {
        "name": _unescape(_strip_tags(name_m.group(1))) if name_m else None,
        "price_text": ministop_price_text(price_dd) if price_dd is not None else "",
        "region_text": text_of("発売地域"),
        "launch_text": launch_text,
        "launch_date": parse_launch_date_iso(launch_text or ""),
        "description": text_of("商品特徴"),
        "category": category,
    }


# ---------------------------------------------------------------------------
# セイコーマート
# ---------------------------------------------------------------------------
# 一覧は /instore/new.html 1枚だけ(週次更新・月曜始まりの週)。詳細ページは無い。
# 商品ブロックは大型(<div class="snd_large_ba2">)とグリッド(<div class="grid_new">)
# の2形式で、どちらも h5=商品名、続く <p>=説明文、table.price_table(地域/価格/
# 発売日)という同一構造。カテゴリはリボン画像のみ(alt無し)でテキスト取得できない
# ため category は None(表示アイコンは icon_guess.py が商品名から推定する)。
#
# 【重要】HTMLコメントの中に、コメントアウトされた過去週の商品ブロックが
# そのまま複数残っている。コメントを除去してから解析しないと、過去商品を
# 新商品として誤登録する。
#
# 価格・発売日は地域(北海道 / 茨城県・埼玉県)で行ごとに違うことがある。
# 代表値は北海道行(無ければ最初の行)とし、全行を variants に残す。
# 商品を一意に指す公式コードは無いので、商品画像のファイル名
# (images/instore/new/YYYYMMDD_NN.jpg)の stem を product_id にする。

SEICOMART_BLOCK_RE = re.compile(r'<div class="(?:snd_large_ba2|grid_new)[^"]*"')
SEICOMART_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
SEICOMART_IMG_RE = re.compile(r"images/instore/new/(\d{8}_\d+)\.jpg")
SEICOMART_MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")


def seicomart_price_text(raw: str | None) -> str:
    """価格セル「1個 350円 (8%税込378.00円）」を parse_price_pair が読める
    「350円 (8%税込378.00円）」にする。先頭の「N個」のような数量表記は
    価格の一部ではないので落とす(数量表記が無い商品はそのまま)。"""
    text = _unescape(_strip_tags(raw or "")) or ""
    text = re.sub(r"[ \t\r\n\f\v]+", " ", text).strip()
    return re.sub(r"^\d+\s*個\s*", "", text)


def _seicomart_region(cell_html: str) -> tuple[str, list[str]]:
    """地域セル「茨城県<br>埼玉県」を ("茨城県・埼玉県", ["茨城県", "埼玉県"]) にする。"""
    text = re.sub(r"<br\s*/?>", "・", cell_html)
    text = _unescape(_strip_tags(text)) or ""
    text = re.sub(r"\s+", "", text)
    return text, [p for p in text.split("・") if p]


def _seicomart_row(row_html: str, today: datetime.date) -> dict | None:
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
    if len(cells) < 3:
        return None
    region_text, regions = _seicomart_region(cells[0])
    if not region_text:
        return None
    launch_text = _unescape(_strip_tags(cells[2])) or ""
    launch_text = re.sub(r"\s+", "", launch_text)
    md = SEICOMART_MONTH_DAY_RE.search(launch_text)
    # 発売日に年は書かれないので、today(クロール実行日)に最も近い年で補う
    # (デイリーヤマザキの見出しと同じ方式)
    launch_date = (
        resolve_month_day(int(md.group(1)), int(md.group(2)), today) if md else None
    )
    return {
        "region_text": region_text,
        "regions": regions,
        "price_text": seicomart_price_text(cells[1]),
        "launch_text": launch_text,
        "launch_date": launch_date,
    }


def parse_seicomart_list(html: str, today: datetime.date) -> list[dict]:
    """/instore/new.html から今週の新商品を取り出す。todayは発売日の年を
    補うための基準日(JST)。

    戻り値の各要素は {product_id, name, category(None), description,
    price_text, launch_text, launch_date, regions, region_text, variants}。
    price_text・launch_* は代表行(北海道行、無ければ最初の行)の値で、
    variants は地域行ごとの {region_text, regions, price_text, launch_text,
    launch_date} を地域名キーで持つ(価格の分解は呼び出し側で行う)。
    栄養成分・アレルゲン・規格はページに無いので、ここでは返さない
    (呼び出し側で None を入れる)。
    """
    cleaned = SEICOMART_COMMENT_RE.sub("", html)
    starts = [m.start() for m in SEICOMART_BLOCK_RE.finditer(cleaned)]
    items: list[dict] = []
    for i, pos in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(cleaned)
        block = cleaned[pos:end]
        img_m = SEICOMART_IMG_RE.search(block)
        name_m = re.search(r"<h5>(.*?)</h5>", block, re.S)
        table_m = re.search(r'<table class="price_table">(.*?)</table>', block, re.S)
        if not (img_m and name_m and table_m):
            continue

        rows: list[dict] = []
        for row_html in re.findall(r"<tr>(.*?)</tr>", table_m.group(1), re.S):
            if "<th" in row_html:
                continue  # 見出し行(地域/価格/発売日)
            row = _seicomart_row(row_html, today)
            if row is not None:
                rows.append(row)
        if not rows:
            continue

        # 説明文は h5 の直後から価格表の手前までにある <p>(大型・グリッドとも
        # 同じ位置)。グリッド形式では <p> が価格表を内包したまま閉じるので、
        # タグを除いたテキストだけを取り出す
        desc_segment = block[name_m.end():table_m.start()]
        description = _unescape(_strip_tags(desc_segment))
        description = re.sub(r"[ \t\r\n\f\v]+", " ", description).strip() if description else None

        representative = next(
            (r for r in rows if r["region_text"] == "北海道"), rows[0]
        )
        regions: list[str] = []
        for r in rows:
            for region in r["regions"]:
                if region not in regions:
                    regions.append(region)
        items.append(
            {
                "product_id": img_m.group(1),
                "name": _unescape(_strip_tags(name_m.group(1))),
                "category": None,
                "description": description,
                "price_text": representative["price_text"],
                "launch_text": representative["launch_text"],
                "launch_date": representative["launch_date"],
                "regions": regions or None,
                "region_text": "、".join(r["region_text"] for r in rows),
                "variants": {r["region_text"]: r for r in rows},
            }
        )
    return items


# ---------------------------------------------------------------------------
# 定番商品(カテゴリ別の商品一覧。2026-12-29から)
# ---------------------------------------------------------------------------
# 新商品の一覧とは別に、公式の「カテゴリ別の商品一覧」から、今載っている商品を事実だけ
# (名前・価格・カロリー・注記)読む。説明文・画像は読まない。詳細ページは取らない。

KCAL_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*kcal", re.I)


def _kcal(text: str) -> float | None:
    m = KCAL_RE.search(text or "")
    if not m:
        return None
    return _to_float(m.group(1).replace(",", ""))


def parse_lawson_category(html: str) -> list[dict] | None:
    """ローソンのオリジナル商品のカテゴリ一覧(/recommend/original/{カテゴリ}/)。

    カードは `<li><a href="/recommend/original/detail/1536005_1996.html"> … <p class="ttl">名前</p>
    <p>1包装当たり196kcal</p><p class="price"><span>354</span><span>円(税込)</span></p>
    [<div class="smalltxt"><ul><li>※注記</li></ul></div>]</a></li>`。
    小見出し(プレミアム・スタンダード等)は `<h3 class="sec-…">`。
    商品一覧の枠(`<article … class="productList`)が無ければ None(作り変え。取得失敗として扱う)。
    """
    art = re.search(r'<article[^>]*class="productList[^"]*"[^>]*>', html)
    if not art:
        return None
    end = html.find("</article>", art.end())
    body = html[art.end(): end if end != -1 else len(html)]
    heads = [(m.start(), _unescape(_strip_tags(m.group(1))))
             for m in re.finditer(r'<h3 class="sec-[^"]*">(.*?)</h3>', body, re.S)]
    # カードは2つの形がある。名前・価格が <a> の中にある形(おにぎり等)と、<p class="img"> の
    # <a> は画像だけで、名前・価格がその後ろに並ぶ形(お惣菜・アイス・ナチュラルローソン菓子)。
    # どちらも、次のカードの商品リンクまでを1枚とみなす
    starts = [m.start() for m in re.finditer(r'<a href="/recommend/original/detail/[^"]+"', body)]
    items: list[dict] = []
    for i, pos in enumerate(starts):
        stop = starts[i + 1] if i + 1 < len(starts) else len(body)
        card = body[pos:stop]
        url_m = re.match(r'<a href="(/recommend/original/detail/(\d+)_\d+\.html)"', card)
        ttl_m = re.search(r'class="ttl">(.*?)</p>', card, re.S)
        if not (url_m and ttl_m):
            continue
        price_m = re.search(r'class="price">(.*?)</p>', card, re.S)
        plain = [_unescape(_strip_tags(p)) for p in re.findall(r"<p>(.*?)</p>", card, re.S)]
        kcal_text = next((p for p in plain if KCAL_RE.search(p)), "")
        small_m = re.search(r'class="smalltxt"[^>]*>(.*?)</div>', card, re.S)
        notes = [_unescape(_strip_tags(n)) for n in
                 re.findall(r"<li>(.*?)</li>", small_m.group(1) if small_m else "", re.S)]
        section = ""
        for hpos, name in heads:
            if hpos < pos:
                section = name
        price_text = re.sub(r"\s+", "", _unescape(_strip_tags(price_m.group(1)))) if price_m else ""
        if price_text.startswith("デリバリー"):
            # 揚げ物のページにあるデリバリー専用のセット(「デリバリー価格1,528円(税込)」)。店頭の商品ではない
            continue
        items.append({
            "product_id": url_m.group(2),
            "name": _unescape(_strip_tags(ttl_m.group(1))),
            "price_text": price_text,
            "kcal": _kcal(kcal_text),
            "kcal_text": kcal_text,
            "notes": [n for n in notes if n],
            "section": section,
            "detail_url": url_m.group(1),
        })
    return items


FAMIMA_AREA_SLUGS = {
    "hokkaido": "北海道", "tohoku": "東北", "kanto": "関東", "tokai": "東海", "hokuriku": "北陸",
    "kansai": "関西", "chugoku_shikoku": "中国・四国", "kyushu": "九州", "okinawa": "沖縄",
}


def parse_familymart_category(html: str) -> list[dict] | None:
    """ファミリーマートのカテゴリ別一覧(/goods/{カテゴリ}.html。1ページに全件、ページ送りなし)。

    カードは `<div class="ly-mod-infoset3 …">` で、hidden の metaData(JSON。tags・salesArea)、
    `ly-mod-infoset3-name`(名前。「【北陸】」のような地域の接頭辞つきのことがある)、
    `ly-mod-infoset3-price`(「184円（税込198円）」)、`ly-mod-infoset3-notes`(「発売地域：…」)。
    一覧の枠(`js-goods-inner`)が無ければ None(作り変え)。
    """
    if "js-goods-inner" not in html:
        return None
    starts = [m.start() for m in re.finditer(r'<div class="ly-mod-infoset3[ "]', html)]
    items: list[dict] = []
    for i, pos in enumerate(starts):
        stop = starts[i + 1] if i + 1 < len(starts) else len(html)
        block = html[pos:stop]
        url_m = re.search(r'<a href="(https://www\.family\.co\.jp/goods/[a-z0-9_]+/(\d{7})\.html)"', block)
        name_m = re.search(r'ly-mod-infoset3-name">(.*?)</p>', block, re.S)
        if not (url_m and name_m):
            continue
        price_m = re.search(r'ly-mod-infoset3-price">(.*?)</p>', block, re.S)
        notes_m = re.search(r'ly-mod-infoset3-notes">(.*?)</p>', block, re.S)
        cap_m = re.search(r'ly-mod-infoset3-cap">(.*?)</span>', block, re.S)
        meta_m = re.search(r'name="metaData" value="([^"]*)"', block)
        areas: list[str] = []
        if meta_m:
            meta = html_lib.unescape(meta_m.group(1))
            sa = re.search(r'"salesArea"\s*:\s*\[(.*?)\]', meta)
            if sa:
                areas = [FAMIMA_AREA_SLUGS.get(s, s) for s in re.findall(r'"([^"]+)"', sa.group(1))]
        raw_name = _unescape(_strip_tags(name_m.group(1)))
        name, region_prefix = split_famima_name(raw_name)
        notes = re.sub(r"\s+", "", _unescape(_strip_tags(notes_m.group(1)))) if notes_m else ""
        items.append({
            "product_id": url_m.group(2),
            "name": name,
            "region_prefix": region_prefix,
            "price_text": re.sub(r"\s+", "", _unescape(_strip_tags(price_m.group(1)))) if price_m else "",
            "area_text": re.sub(r"^発売地域[：:]", "", notes),
            "regions": areas,
            "cap": _unescape(_strip_tags(cap_m.group(1))) if cap_m else "",
            "detail_url": url_m.group(1),
        })
    return items


def parse_seven_category(html: str) -> list[dict] | None:
    """セブンイレブンのサブカテゴリ別ラインナップ(/products/a/cat/{コード}/1/l100/)。

    試運転(2027-01-01から)。全国向け一覧に地域違いのカードが混ざって並ぶ。
    同じ商品コードが複数回出たら1件にまとめ、地域ごとの価格・販売地域・詳細URLを
    variants に残す(同じ名前でもコードが違えば別商品として別々に返す)。
    一覧の枠(「N件中 A-B件表示」)が無ければ None(作り変え)。
    表示が全件でない(100件超で2ページ目が要る)場合も None を返す。
    1日1サブカテゴリ・1リクエストの試運転では、ページ送りをしてまで取らないため。
    詳細ページは取らない。説明文・画像は読まない。カロリーは一覧に無い。
    """
    m = re.search(r"([\d,]+)件中\s*([\d,]+)-([\d,]+)件表示", html)
    if not m:
        return None
    total, _start, end = (int(g.replace(",", "")) for g in m.groups())
    if end < total:
        return None
    items: list[dict] = []
    by_code: dict[str, dict] = {}
    for card in parse_seven_list(html):
        region_text = re.sub(r"^販売地域[：:]\s*", "", card.get("region_text") or "")
        regions = [r for r in re.split(r"[・,、]", region_text) if r] if region_text else []
        variant = {
            "name": card["name"],
            "price_text": re.sub(r"\s+", "", card.get("price_text") or ""),
            "region_text": region_text,
            "regions": regions,
            "detail_url": card["detail_url"],
        }
        item = by_code.get(card["product_id"])
        if item is None:
            item = {
                "product_id": card["product_id"],
                "name": card["name"],
                "price_text": variant["price_text"],
                "regions": list(regions),
                "area_text": region_text,
                "detail_url": card["detail_url"],
                "variants": [variant],
            }
            by_code[card["product_id"]] = item
            items.append(item)
        else:
            item["variants"].append(variant)
            for r in regions:
                if r not in item["regions"]:
                    item["regions"].append(r)
            texts = [v["region_text"] for v in item["variants"] if v["region_text"]]
            item["area_text"] = "／".join(dict.fromkeys(texts))
    return items
