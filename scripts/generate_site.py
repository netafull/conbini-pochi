#!/usr/bin/env python3
"""data/products/*/*.json から docs/ 一式を生成する静的サイトジェネレータ。

林檎ポチ(apple-refurb-site)の骨格を踏襲しつつ、コンビニポチは「入荷イベント」
ではなく「アーカイブ」が軸なので、週(月曜始まり)ごとのページを中心に構成する。
"""

from __future__ import annotations

import datetime
import html
import json
import re
import shutil
import unicodedata
from pathlib import Path

import access_ranking
from icon_guess import guess_icon
from jsonio import read_json, write_json_atomic

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

# ポチシリーズ全体の一覧ページ(ポチフル)へのリンク。関連サイトの直後に1行で出す
SERIES_INDEX_HTML = (
    '<nav class="sites"><span class="lbl">ポチシリーズ一覧：</span>\n'
    '<a href="https://pochi.netaful.jp/">ポチフル</a>\n</nav>'
)
DATA = ROOT / "data"
PRODUCTS = DATA / "products"
REGULAR = DATA / "regular"   # 定番商品(scripts/regular.py。2026-12-29から)
DOCS = ROOT / "docs"
JST = datetime.timezone(datetime.timedelta(hours=9))

CHAINS = CONFIG["chains"]
CHAIN_NAME = {c["slug"]: c["name"] for c in CHAINS}
# セブンの地域別ページのURL名 → 表示名
SEVEN_AREA_NAMES = {
    "hokkaido": "北海道", "tohoku": "東北", "kanto": "関東", "koshinetsu": "甲信越",
    "hokuriku": "北陸", "tokai": "東海", "kinki": "近畿", "chugoku": "中国",
    "shikoku": "四国", "kyushu": "九州", "okinawa": "沖縄",
}

REVIEWS_PATH = DATA / "netaful_reviews.json"


def load_reviews() -> dict:
    try:
        return json.loads(REVIEWS_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"articles": {}, "matches": {}}


REVIEWS = load_reviews()
ARTICLES_BY_ID: dict[int, dict] = {}
for _chain, _arts in REVIEWS.get("articles", {}).items():
    for _a in _arts:
        _a = dict(_a)
        _a["chain"] = _chain
        ARTICLES_BY_ID[_a["id"]] = _a
del _chain, _arts


def item_reviews(item: dict) -> list[dict]:
    """商品にひも付いたネタフルのレビュー記事(新しい順)。"""
    key = f"{item['chain']}-{item['product_id']}"
    ids = REVIEWS.get("matches", {}).get(key, [])
    arts = [ARTICLES_BY_ID[i] for i in ids if i in ARTICLES_BY_ID]
    return sorted(arts, key=lambda a: a.get("date") or "", reverse=True)


def latest_reviews(chain: str | None, limit: int) -> list[dict]:
    arts = list(ARTICLES_BY_ID.values())
    if chain:
        arts = [a for a in arts if a["chain"] == chain]
    return sorted(arts, key=lambda a: a.get("date") or "", reverse=True)[:limit]


def render_review_card(a: dict) -> str:
    thumb = a.get("thumb") or {}
    img_html = ""
    if thumb.get("url"):
        w, h = thumb.get("width"), thumb.get("height")
        wh_attr = f' width="{int(w)}" height="{int(h)}"' if w and h else ""
        img_html = (
            f'<img src="{esc(thumb["url"])}" alt="{esc(a.get("title") or "")}" '
            f'loading="lazy"{wh_attr}>'
        )
    return f"""<a class="review-card" href="{esc(a.get('link') or '')}" target="_blank" rel="noopener">
{img_html}
<div class="rc-body">
<div class="rc-t">{esc(a.get('title') or '')}</div>
<div class="rc-date">{esc((a.get('date') or '')[:10])}</div>
</div>
</a>"""


def render_review_cards(title: str, articles: list[dict]) -> str:
    """ネタフルのレビュー記事を画像付きカードのグリッドで表示する。"""
    if not articles:
        return ""
    cards = "\n".join(render_review_card(a) for a in articles)
    return f"""<h2>{esc(title)}</h2>
<div class="review-grid">
{cards}
</div>"""


def nfkc(s: str | None) -> str:
    return unicodedata.normalize("NFKC", s or "")


RELATED_KEYWORDS: list[dict] = CONFIG.get("related_keywords") or []


def match_keyword_for_name(name: str, keywords: list[dict] | None = None) -> dict | None:
    """商品名にマッチする関連キーワードのうち、一致した語が最も長い(具体的な)
    ものを返す。excludeに指定された語を含む場合、その語による一致は無視する。
    複数のキーワードが同じ長さで一致した場合はkeywordsに書かれた順を優先する。"""
    keywords = RELATED_KEYWORDS if keywords is None else keywords
    name_n = nfkc(name)
    best_kw = None
    best_len = -1
    for kw in keywords:
        excludes = kw.get("exclude") or []
        for w in kw.get("words") or []:
            if w not in name_n:
                continue
            if any(ex in name_n for ex in excludes):
                continue
            if len(w) > best_len:
                best_len = len(w)
                best_kw = kw
            break  # このキーワード内では最初にマッチした語で十分(長さはword単位)
    return best_kw


def articles_for_keyword(keyword: dict, articles: list[dict]) -> list[dict]:
    """記事タイトルにキーワードのいずれかの語を含む記事(除外語を含むものは除く)。"""
    words = keyword.get("words") or []
    excludes = keyword.get("exclude") or []
    result = []
    for a in articles:
        title_n = nfkc(a.get("title"))
        if any(ex in title_n for ex in excludes):
            continue
        if any(w in title_n for w in words):
            result.append(a)
    return result


def select_related_articles(
    item: dict, articles_by_id: dict[int, dict], keywords: list[dict] | None = None,
    limit: int = 4,
) -> tuple[str, list[dict]] | None:
    """商品名から関連キーワードを判定し、そのキーワードに該当する記事(直接ひも
    付いたレビュー記事を除く)を、同じコンビニ優先・新しい順に最大limit件返す。
    該当キーワードが無い、または記事が1件も無ければNoneを返す。"""
    kw = match_keyword_for_name(item.get("name", ""), keywords)
    if not kw:
        return None
    candidates = articles_for_keyword(kw, list(articles_by_id.values()))
    linked_ids = {a["id"] for a in item_reviews(item)}
    candidates = [a for a in candidates if a["id"] not in linked_ids]
    if not candidates:
        return None
    # 日付の新しい順に並べた後、同じコンビニのものを優先する安定ソート
    candidates.sort(key=lambda a: a.get("date") or "", reverse=True)
    candidates.sort(key=lambda a: a.get("chain") != item.get("chain"))
    return kw["label"], candidates[:limit]


def esc(s) -> str:
    return html.escape(s or "", quote=True)


def safe_http_url(url) -> str:
    """外部URLを href に入れてよいか検証する。http(s):// で始まる文字列だけ返し、それ以外（javascript: / data: / 相対 / 空）は空文字。"""
    if not isinstance(url, str):
        return ""
    u = url.strip()
    return u if re.match(r"https?://", u, re.I) and not re.search(r"[\x00-\x20]", u) else ""


def has_asset(name: str) -> bool:
    return (DOCS / "assets" / name).is_file()


def load_all_products() -> list[dict]:
    items = []
    for chain in CHAIN_NAME:
        d = PRODUCTS / chain
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            # 壊れた商品JSONは黙って飛ばさず BrokenJSONError で止める
            # (飛ばすと商品ページが掃除で削除され、sitemapからも消えるため)
            items.append(read_json(f))
    return items


def load_all_regulars(items: list[dict]) -> list[dict]:
    """定番商品(data/regular/)。新商品として記録済みの商品(同じ社・同じ product_id)は、新商品のページが正なので除く。"""
    archived = {(it["chain"], str(it["product_id"])) for it in items}
    out = []
    for chain in CHAIN_NAME:
        d = REGULAR / chain
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            rec = read_json(f)  # 壊れていれば止める(黙って飛ばすと商品ページが掃除で消える)
            if (rec["chain"], str(rec["product_id"])) not in archived:
                out.append(rec)
    return out


def week_start(date_str: str | None) -> str | None:
    """月曜始まりの週の開始日(ISO)を返す。"""
    if not date_str:
        return None
    try:
        d = datetime.date.fromisoformat(date_str)
    except ValueError:
        return None
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def effective_date(item: dict) -> str | None:
    """発売日が無ければ、一覧見出しの週開始日(list_week_start。ファミマの
    キャラクターくじ・雑貨等、詳細ページに発売日が無い商品向け)、
    それも無ければ初回検出日で代替する。

    first_seen_atだけに頼ると、先週の一覧で見つけた商品がクロール実行日を
    基準に今週へ入ってしまう(週アーカイブの取り違え)ため、list_week_startを
    優先する。
    """
    return (
        item.get("launch_date")
        or item.get("list_week_start")
        or (item.get("first_seen_at") or "")[:10]
        or None
    )


# 注意: item_url はサイトルートからの相対パス(先頭に / が無い)。**カードのhrefに使うときは先頭に "/" を付ける**。
# 付け忘れると、/chains/xxx/ や /weeks/xxx/ のような階層のあるページで /chains/xxx/items/… を指して404になる
# (2026-10-15に、ファストフードポチのチェーンページとコンビニポチのチェーン・週別ページで発覚)。
def item_url(item: dict) -> str:
    return f"items/{item['chain']}-{item['product_id']}.html"


def yen(v) -> int:
    """税込価格の表示用。小数（例 494.64）は切り捨てて整数にする（オーナー指示 2026-11-21。既存の表示も切り捨て）。"""
    return int(float(v))


def price_html(item: dict) -> str:
    incl = item.get("price_incl_tax")
    excl = item.get("price_excl_tax")
    if incl is None and excl is None:
        return ""
    parts = []
    if incl is not None:
        parts.append(f"税込{yen(incl)}円")
    if excl is not None:
        v = int(excl) if float(excl) == int(excl) else excl
        parts.append(f"（税抜{v}円）")
    return "".join(parts)


# カテゴリ名 -> アイコン（docs/assets/icons/cat/<slug>.svg）。新発売ポチの CATEGORY_ICONS["conbini"] と同じ対応。
# カテゴリのないセブン・ローソン等は商品名から推定する（推定はアイコンにだけ使い、カテゴリー名としては出さない）。
# 対応表に無いカテゴリーも商品名から推定し、それでも決まらなければ「その他」（other.svg）にする
# （2026-12-17 オーナー決定。新発売ポチと揃え、アイコンが空のカードをなくす）。
def _m(slug, *cats):
    return {c: slug for c in cats}


CATEGORY_ICONS = {
    **_m("onigiri", "おにぎり", "おむすび"), **_m("bento", "お弁当"), **_m("sushi", "お寿司"),
    **_m("sandwich", "サンド", "サンドイッチ・ロールパン・バーガー"), **_m("bread", "パン"),
    **_m("noodles", "そば・うどん・中華めん", "麺"), **_m("pasta", "パスタ"),
    **_m("sozai", "チルド惣菜", "ホットスナック・惣菜"), **_m("salad", "サラダ"),
    **_m("soup", "スープ・グラタン・お好み焼き", "グラタン・ドリア"), **_m("chukaman", "中華まん"),
    **_m("sweets", "デザート", "スイーツ", "和菓子"), **_m("ice", "アイス", "アイスクリーム"),
    **_m("snack", "お菓子"), **_m("drink", "飲料", "コーヒー・フラッペ"), **_m("alcohol", "お酒"),
}
ICON_LABELS = {
    "onigiri": "おにぎり", "bento": "弁当・ごはん", "donburi": "丼・定食", "curry": "カレー", "sushi": "寿司",
    "sandwich": "サンドイッチ", "burger": "ハンバーガー", "bread": "パン", "noodles": "麺", "pasta": "パスタ",
    "cupnoodle": "カップ麺", "sozai": "惣菜・揚げ物", "salad": "サラダ", "soup": "スープ・グラタン",
    "chukaman": "中華まん", "sweets": "スイーツ", "ice": "アイス", "snack": "お菓子", "drink": "ドリンク",
    "alcohol": "お酒", "other": "その他",
}


def category_icon(item: dict) -> tuple[str, str]:
    """商品のカテゴリアイコン (slug, 代替テキスト) を返す。必ず何かを返す（決まらなければ「その他」）。"""
    cat = item.get("category")
    if cat:
        slug = CATEGORY_ICONS.get(cat)
        if slug:
            return slug, cat
    slug = guess_icon(item.get("name"), "conbini")
    if slug:
        return slug, ICON_LABELS[slug]
    return "other", ICON_LABELS["other"]


def item_head_icon_html(item: dict) -> str:
    """商品ページのh1左に置くアイコン(一覧カードと同じ category_icon)。"""
    icon = category_icon(item)
    if not icon:
        return ""
    return (f'<img class="cat-icon" src="/assets/icons/cat/{icon[0]}.svg" width="32" height="32" '
            f'alt="{esc(icon[1])}" decoding="async">')


def render_card(item: dict, rank: int | None = None) -> str:
    chain_name = CHAIN_NAME.get(item["chain"], item["chain"])
    date = effective_date(item) or ""
    kcal = (item.get("nutrition") or {}).get("kcal")
    kcal_html = f'<span class="kcal">{kcal:g}kcal</span>' if kcal is not None else ""
    review_html = '<div class="review-badge">レビューあり</div>' if item_reviews(item) else ""
    icon = category_icon(item)
    icon_html = (f'<img class="cat-icon" src="/assets/icons/cat/{icon[0]}.svg" width="32" height="32" '
                 f'alt="{esc(icon[1])}" loading="lazy" decoding="async">\n  ') if icon else ""
    rank_html = f'<div class="rank-no">{rank}位</div>\n  ' if rank else ""
    return f"""<a class="item{' has-icon' if icon else ''}" href="/{esc(item_url(item))}" data-kcal="{kcal if kcal is not None else ''}"
   data-date="{esc(date)}" data-chain="{esc(item['chain'])}">
  {icon_html}{rank_html}<div class="badge">{esc(chain_name)}</div>
  <div class="t">{esc(item['name'])}</div>
  <div class="price">{price_html(item)}{kcal_html}</div>
  <div class="meta">{esc(date)} 発売{('・' + esc(item['category'])) if item.get('category') else ''}</div>
  {review_html}
</a>"""


CSS = """
:root {
  --bg: #fafaf7; --card: #ffffff; --text: #1a1a1a; --muted: #6b6b6b;
  --accent: #0071e3; --line: #e5e2dc;
  --seven: #e06a00; --familymart: #00a650; --lawson: #0058a3; --dailyyamazaki: #c62839; --ministop: #7b3fa0; --seicomart: #c2185b;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #14151a; --card: #1e2027; --text: #e8e8e6; --muted: #9a9a96;
    --line: #2c2e36; --accent: #2997ff; }
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: var(--bg); color: var(--text);
  font-family: "Hiragino Sans", "Noto Sans JP", sans-serif; line-height: 1.6; }
a { color: inherit; }
header { padding: 24px 16px 12px; max-width: 980px; margin: 0 auto; }
/* サイト名はトップだけh1、他のページではdiv.site-name(見た目はh1と同じ。h1は各ページの見出しに譲る) */
header .site-name { font-size: 2em; font-weight: bold; }
header h1 a, header .site-name a { text-decoration: none; font-size: 22px;
  display: inline-flex; align-items: center; gap: 8px; }
/* ロゴは文字とほぼ同じ高さに揃える(96px画像を縮小して表示。姉妹サイトと同じ) */
header h1 img, header .site-name img { width: 44px; height: 44px; }
header p { color: var(--muted); font-size: 13px; margin-top: 4px; }
nav.crumbs { font-size: 12px; color: var(--muted); margin-top: 8px; }
nav.crumbs a { text-decoration: none; color: var(--accent); }
.sites { margin-top: 10px; display: flex; gap: 8px; flex-wrap: wrap; align-items: baseline; }
.sites .lbl { font-size: 12px; color: var(--muted); }
.sites a { font-size: 12px; padding: 3px 10px; border-radius: 999px;
  border: 1px solid var(--line); background: var(--card); text-decoration: none; }
main { max-width: 980px; margin: 0 auto; padding: 8px 16px 48px; }
h2, h1.page-title { font-size: 18px; padding-left: 10px; border-left: 4px solid var(--accent); margin: 24px 0 12px; }
.chain-tabs { display: flex; gap: 8px; margin: 16px 0; flex-wrap: wrap; }
.chain-tabs button { font-size: 13px; padding: 6px 14px; border-radius: 999px;
  border: 1px solid var(--line); background: var(--card); cursor: pointer; font-family: inherit; }
.chain-tabs button[aria-selected="true"] { background: var(--text); color: var(--bg); font-weight: 600; }
.sort-bar { display: flex; gap: 8px; margin: 8px 0 16px; flex-wrap: wrap; align-items: center; }
.sort-bar select, .sort-bar input { font-size: 13px; padding: 5px 8px; border-radius: 6px;
  border: 1px solid var(--line); background: var(--card); color: var(--text); font-family: inherit; }
.chain-group h3 { font-size: 15px; margin: 18px 0 8px; padding-left: 8px; border-left: 4px solid var(--line); }
.chain-group[data-chain="seven"] h3 { border-color: var(--seven); }
.chain-group[data-chain="familymart"] h3 { border-color: var(--familymart); }
.chain-group[data-chain="lawson"] h3 { border-color: var(--lawson); }
.chain-group[data-chain="dailyyamazaki"] h3 { border-color: var(--dailyyamazaki); }
.chain-group[data-chain="ministop"] h3 { border-color: var(--ministop); }
.chain-group[data-chain="seicomart"] h3 { border-color: var(--seicomart); }
.grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); }
.item { display: block; background: var(--card); border: 1px solid var(--line);
  border-radius: 10px; padding: 12px; text-decoration: none; }
.item:hover { border-color: var(--accent); }
.item .badge { display: inline-block; font-size: 10px; font-weight: 700; color: #fff;
  border-radius: 4px; padding: 1px 6px; margin-bottom: 6px; }
.item[data-chain="seven"] .badge { background: var(--seven); }
.item[data-chain="familymart"] .badge { background: var(--familymart); }
.item[data-chain="lawson"] .badge { background: var(--lawson); }
.item[data-chain="dailyyamazaki"] .badge { background: var(--dailyyamazaki); }
.item[data-chain="ministop"] .badge { background: var(--ministop); }
.item[data-chain="seicomart"] .badge { background: var(--seicomart); }
.item .t { font-size: 14px; font-weight: 600; display: -webkit-box;
  -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; min-height: 2.6em; }
.item .price { margin-top: 6px; font-size: 13px; }
.item .price .kcal { margin-left: 8px; color: var(--muted); }
.item .meta { font-size: 11px; color: var(--muted); margin-top: 4px; }
/* カードのカテゴリアイコン（ドット絵32px。倍数で出すと点がそろう） */
.cat-icon { width: 48px; height: 48px; flex-shrink: 0; image-rendering: pixelated; }
@media (min-width: 700px) { .cat-icon { width: 64px; height: 64px; } }
.item.has-icon { display: grid; grid-template-columns: auto minmax(0, 1fr); column-gap: 10px; align-items: start; }
.item.has-icon > .cat-icon { grid-column: 1; grid-row: 1 / span 5; }
.item.has-icon > :not(.cat-icon) { grid-column: 2; min-width: 0; }
.item.has-icon .badge { justify-self: start; }
.weeklist { display: flex; flex-direction: column; gap: 6px; margin-top: 12px; }
.weeklist a { text-decoration: none; padding: 10px 14px; background: var(--card);
  border: 1px solid var(--line); border-radius: 8px; font-size: 14px; }
.weeklist a:hover { border-color: var(--accent); }
.weeklist .n { color: var(--muted); font-size: 12px; margin-left: 8px; }
.chainlist { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 8px; }
.chainlist a { text-decoration: none; padding: 8px 16px; border-radius: 999px;
  border: 1px solid var(--line); background: var(--card); font-size: 13px; }
.detail { background: var(--card); border: 1px solid var(--line); border-radius: 12px;
  padding: 20px; margin-top: 12px; }
.detail h1 { font-size: 20px; margin-bottom: 8px; }
.item-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.item-head h1 { margin: 0; min-width: 0; }
.item-head .cat-icon { flex-shrink: 0; }
.detail h1 .sub { font-size: 13px; font-weight: 400; color: var(--muted); }
/* 商品ページの節見出し(h2)。以前のh3と同じ見た目(小さい太字)にそろえる */
.detail h2 { font-size: 14px; padding: 0; border: 0; margin: 16px 0 0; }
.detail ul.linklist { list-style: none; margin-top: 6px; font-size: 13px; }
.detail ul.linklist li { padding: 6px 0; border-bottom: 1px solid var(--line); }
.detail ul.linklist .m { color: var(--muted); font-size: 12px; margin-left: 6px; }
.detail .price { font-size: 18px; font-weight: 700; margin: 8px 0; }
.detail table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 13px; }
.detail table th, .detail table td { border-bottom: 1px solid var(--line); text-align: left;
  padding: 6px 4px; }
.detail table th { color: var(--muted); font-weight: 500; width: 40%; }
.detail blockquote { border-left: 3px solid var(--accent); margin: 12px 0; padding: 8px 14px;
  color: var(--text); background: var(--bg); border-radius: 4px; font-size: 14px; }
.detail .source { font-size: 12px; color: var(--muted); margin-top: 4px; }
.detail .warn { font-size: 12px; color: var(--muted); margin-top: 2px; }
.detail table.facts { max-width: 420px; margin-bottom: 4px; }
.detail .note { font-size: 12px; color: var(--muted); margin-top: 6px; }
.tags { display: flex; gap: 6px; flex-wrap: wrap; margin: 8px 0; }
.tags span { font-size: 11px; border: 1px solid var(--line); border-radius: 4px; padding: 1px 6px; }
.searchbox { margin: 16px 0; }
.searchbox input { width: 100%; font-size: 14px; padding: 10px 12px; border-radius: 8px;
  border: 1px solid var(--line); background: var(--card); color: var(--text); font-family: inherit; }
footer { max-width: 980px; margin: 0 auto; padding: 16px; color: var(--muted); font-size: 12px;
  border-top: 1px solid var(--line); }
.about { max-width: 980px; margin: 40px auto 0; padding: 20px 16px 0; border-top: 1px solid var(--line);
  color: var(--muted); font-size: 13px; line-height: 1.9; }
.about h2 { font-size: 14px; border-left-width: 3px; margin-bottom: 8px; color: var(--text); }
.about p { margin-top: 8px; }
.empty { color: var(--muted); font-size: 14px; padding: 12px 0; }
.item .review-badge { display: inline-block; margin-top: 4px; font-size: 10px; color: var(--accent);
  border: 1px solid var(--accent); border-radius: 4px; padding: 0 5px; }
.review-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: 10px; margin-top: 8px; }
.review-card { display: block; background: var(--card); border: 1px solid var(--line);
  border-radius: 10px; overflow: hidden; text-decoration: none; color: inherit; }
.review-card:hover { border-color: var(--accent); }
.review-card img { width: 100%; height: 110px; object-fit: cover; display: block; background: var(--line); }
.review-card .rc-body { padding: 8px 10px; }
.review-card .rc-t { font-size: 12.5px; font-weight: 600; display: -webkit-box;
  -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.4; }
.review-card .rc-date { color: var(--muted); font-size: 11px; margin-top: 4px; }
.detail .review-grid { margin-top: 4px; }
@media (max-width: 480px) {
  .review-grid { grid-template-columns: repeat(2, 1fr); }
}
/* 手動のAdSense広告枠(Auto adsは使わない)。
   width:100%指定必須: グリッドやflexの中で幅が0に潰れるとAdSenseが配信に失敗する。
   overflow:hiddenは付けない(広告の一部が隠れるとポリシー違反になりうる)。
   既定でdisplay:noneにもしない(幅0だと配信自体が失敗する)。未充填だけ畳む */
.ad-slot { width: 100%; max-width: 960px; margin: 16px auto; background: var(--card);
  border: 1px solid var(--line); border-radius: 10px; padding: 12px; text-align: center; }
.ad-slot:has(ins[data-ad-status="unfilled"]) { display: none; }
/* カード一覧(.grid)の中に差し込まれる枠は、カード1枚ぶんのマス(列幅)を使う */
.grid > .ad-slot { max-width: none; margin: 0; }
"""


# カード一覧の中に差し込む広告枠の間隔と、1ページ全体での上限(ヘッダー下の1枠は別)。
# SORT_JSがこの値を使うので、変えるとJSも変わる
ADS_EVERY = 12
ADS_MAX_PER_GRID = 3


def render_ad_slot() -> str:
    """手動設置のディスプレイ広告ユニット。

    adsense_client_id / adsense_ad_slot のどちらかが未設定なら何も出さない。
    サーバー側でHTMLに置くのはヘッダー下と商品ページの枠だけ。カード一覧(.grid)の
    中の枠は、並び替え・社別絞り込みのたびに位置が変わるのでSORT_JSが差し込む
    (render_ad_template参照)。push(読み込み)は枠ごとのインラインscriptではなく、
    ページ下部のAD_JS(syncAds)がまとめて行う。
    data-ad-formatはrectangle(autoだと縦長の広告が来る)
    """
    ad_slot = CONFIG.get("adsense_ad_slot", "")
    adsense_id = CONFIG.get("adsense_client_id", "")
    if not ad_slot or not adsense_id:
        return ""
    return f"""<div class="ad-slot">
<ins class="adsbygoogle"
     style="display:block"
     data-ad-client="{esc(adsense_id)}"
     data-ad-slot="{esc(ad_slot)}"
     data-ad-format="rectangle"
     data-full-width-responsive="true"></ins>
</div>"""


def render_ad_template() -> str:
    """SORT_JSがカード一覧に差し込む広告枠の雛形。広告未設定なら空(=JSは何も差し込まない)。

    <template>の中身はDOMに入らないので、これ自体はpushされない。
    JS無効・検索エンジンにはカードだけが全件見える"""
    ad = render_ad_slot()
    return f'<template id="ad-template">{ad}</template>' if ad else ""


# 広告のpush(AdSenseへ読み込みを依頼する)をまとめて行う。広告が設定されているページだけに入る。
# 一度pushした<ins>は再利用できないので、印(dataset.pushed)を付けて二重pushを防ぐ。
# 隠れている枠は幅0で失敗し、あとで表示しても二度と入らないので、adsbygoogleクラスを
# 外してAdSenseの対象から除外しておく(次のsyncAdsで表示中なら戻してpushする)
AD_JS = """
<script>
function syncAds() {
  document.querySelectorAll("ins[data-ad-slot]").forEach(function (ins) {
    if (ins.dataset.pushed) return;
    if (ins.offsetParent === null) {
      ins.classList.remove("adsbygoogle");
      return;
    }
    ins.classList.add("adsbygoogle");
    ins.dataset.pushed = "1";
    (window.adsbygoogle = window.adsbygoogle || []).push({});
  });
}
syncAds();
</script>
"""


def updated_label(now: datetime.datetime | None = None) -> str:
    """トップの「最終更新: 2026年10月14日 07:37」。電書・家電・林檎ポチと同じ書式(日本時間)。
    トップページだけに出す(全ページに入れると、毎日すべてのページのファイルが変わってしまう)。"""
    now = now or datetime.datetime.now(JST)
    return f"最終更新: {now.strftime('%Y年%m月%d日 %H:%M')}"


def page_shell(title: str, description: str, body: str, canonical: str, extra_head: str = "",
               header_ad: bool = False, header_note: str = "", is_top: bool = False) -> str:
    site_url = CONFIG.get("site_url", "")
    # トップページのtitleは、サイト名のあとに説明を添える(姉妹サイトと同じ「名前｜説明」の形)
    page_title = (f'{esc(title)}｜{esc(CONFIG["site_title"])}' if title != CONFIG["site_title"]
                  else esc(CONFIG.get("top_title") or title))

    ga_id = CONFIG.get("ga_measurement_id")
    ga_tag = ""
    if ga_id:
        ga_tag = (
            f'<script async src="https://www.googletagmanager.com/gtag/js?id={esc(ga_id)}"></script>\n'
            "<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
            f"gtag('js',new Date());gtag('config','{esc(ga_id)}');</script>"
        )

    # AdSenseの広告コード。ads.txtはルートドメイン(netaful.jp)のものがサブドメインにも
    # 適用されるため、このサイトでは置かない
    adsense_id = CONFIG.get("adsense_client_id", "")
    adsense_tag = (
        '<script async src="https://pagead2.googlesyndication.com/pagead/js/'
        f'adsbygoogle.js?client={esc(adsense_id)}" crossorigin="anonymous"></script>'
        if adsense_id else ""
    )
    header_ad_html = render_ad_slot() if header_ad else ""
    ad_js = AD_JS if adsense_id and CONFIG.get("adsense_ad_slot") else ""

    # 見出しの左に置くポチシリーズ共通のアイコン。ファビコン等と同じく、
    # 画像が置かれていなければ何も出さない
    logo_img = (
        '<img src="/assets/logo.png" alt="" width="44" height="44">'
        if has_asset("logo.png") else ""
    )
    icon_tags = []
    if has_asset("favicon.png"):
        # Googleの検索結果に出るファビコンは48pxの倍数が必要(32pxだと地球儀になる)。
        # favicon.png は96px(2026-10-07)。sizes を明示してGoogleに伝える
        icon_tags.append('<link rel="icon" type="image/png" sizes="96x96" href="/assets/favicon.png">')
    if has_asset("apple-touch-icon.png"):
        icon_tags.append('<link rel="apple-touch-icon" href="/assets/apple-touch-icon.png">')
    ogp_tags = []
    if has_asset("ogp.jpg"):
        ogp_tags = [
            f'<meta property="og:image" content="{esc(site_url)}assets/ogp.jpg">',
            '<meta property="og:image:width" content="1200">',
            '<meta property="og:image:height" content="630">',
            '<meta name="twitter:card" content="summary_large_image">',
        ]

    related = CONFIG.get("related_sites") or []
    links = "\n".join(
        f'<a href="{esc(s["url"])}">{esc(s["name"])}'
        + (f'<span class="lbl"> {esc(s["desc"])}</span>' if s.get("desc") else "")
        + "</a>"
        for s in related
    )
    related_html = f'<nav class="sites"><span class="lbl">関連サイト</span>\n{links}\n</nav>' if related else ""

    # 広告・解析の開示文(実際に使っているものだけ書く)
    if adsense_id and ga_id:
        disclosure = "当サイトはGoogle AdSenseを掲載し、Googleアナリティクスを使っています。いずれもCookieを使うことがあります。"
    elif ga_id:
        disclosure = "当サイトはアクセス解析（Googleアナリティクス）を使っています。Cookieを使うことがあります。"
    else:
        disclosure = ""
    disclosure_line = disclosure + "\n" if disclosure else ""
    ranking_footer_link = ' ｜ <a href="/ranking/">アクセスランキング</a>' if RANKING else ""

    # h1は1ページに1つ。トップだけサイト名をh1にし、他のページは各ページの見出しがh1になる
    site_name_tag = (
        f'<h1><a href="/">{logo_img}{esc(CONFIG["site_title"])}</a></h1>'
        if is_top
        else f'<div class="site-name"><a href="/">{logo_img}{esc(CONFIG["site_title"])}</a></div>'
    )
    out = f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{esc(canonical)}">
{ga_tag}
{adsense_tag}
{chr(10).join(icon_tags)}
<meta property="og:type" content="website">
<meta property="og:title" content="{page_title}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{esc(canonical)}">
<meta property="og:site_name" content="{esc(CONFIG['site_title'])}">
<meta property="og:locale" content="ja_JP">
{chr(10).join(ogp_tags)}
<style>{CSS}{RANKING_CSS if RANKING else ''}</style>
{extra_head}
</head>
<body>
<header>
{site_name_tag}
<p>{esc(CONFIG["site_description"])}{(" ｜ " + esc(header_note)) if header_note else ""}</p>
</header>
{header_ad_html}
<main>
{body}
</main>
<footer>
価格・発売日・在庫は取得時点のものです。最新の状況は各社公式サイトでご確認ください。
当サイトはセブン-イレブン・ジャパン、ファミリーマート、ローソン、デイリーヤマザキ、ミニストップ、セイコーマート各社とは関係のない非公式サイトです。
{disclosure_line}｜ <a href="/weeks/">週別アーカイブ</a>{ranking_footer_link}
{related_html}
{SERIES_INDEX_HTML}
</footer>
{ad_js}
</body>
</html>
"""
    if adsense_id:
        # AdSenseダッシュボードではvignette(全画面)広告をサブドメイン単位で無効化
        # できないため、リンクごとにdata-google-vignette="false"を付ける
        # (SEARCH_JSが組み立てるリンクも同じ正規表現で拾う)
        out = re.sub(r'<a (?![^>]*data-google-vignette)', '<a data-google-vignette="false" ', out)
    return out


# 広告の配置計算。DOMに触れない純粋関数(テストからnodeで単体実行する)。
# counts: グリッドごとの「見えているカード数」(見えていないグリッドは0)
# 返り値: グリッドごとの、広告を差し込む位置(その位置のカードの直前)の配列
AD_PLAN_JS = """
function computeAdPlan(counts, every, max) {
  var eligible = [];
  counts.forEach(function (n, i) { if (n > every) eligible.push(i); });
  var chosen = eligible;
  if (eligible.length > max) {
    chosen = [];
    for (var k = 0; k < max; k++) chosen.push(eligible[Math.floor(k * eligible.length / max)]);
  }
  var perGrid = Math.max(1, Math.floor(max / (chosen.length || 1)));
  var left = max;
  var plan = counts.map(function () { return []; });
  chosen.forEach(function (gi) {
    var placed = 0;
    for (var i = every; i < counts[gi] && left > 0 && placed < perGrid; i += every) {
      plan[gi].push(i);
      left--;
      placed++;
    }
  });
  return plan;
}
"""


SORT_JS = """
<script>
__AD_PLAN__(function () {
  // 社ごとのグループ(.chain-group)内でだけ並び替える。絞り込みはグループ単位で隠す
  var grids = Array.prototype.slice.call(document.querySelectorAll('[data-sortable]'));
  if (!grids.length) return;
  var select = document.getElementById('sort-select');
  var chainSel = document.getElementById('chain-filter');
  // 広告枠。サーバー側はグリッドに枠を置かず、並び替え・絞り込みのたびにここで差し込み直す。
  // 雛形(#ad-template)が無ければ(広告未設定・非対応ブラウザ)何もしない
  var AD_EVERY = __ADS_EVERY__;
  var AD_MAX = __ADS_MAX__;
  var adTpl = document.getElementById('ad-template');
  function placeAds() {
    var proto = adTpl && adTpl.content && adTpl.content.firstElementChild;
    if (!proto) return;
    // 広告枠(.ad-slot)は、表示済みの広告を読み込み直さないよう、DOMから外さない。
    // 並べ替えで動かすのはカード(.item)だけ。枠をDOMから外すのは、下の「余った枠を捨てる」1か所だけ。
    // 必要な枠数が今の枠数と同じなら枠はそのまま、足りない分だけ新規に作る(pushは新しい枠だけ)。
    // 見えていないグリッドの枠は触らず残しておき、再表示されたら再利用する
    var allItems = function (g) { return Array.prototype.slice.call(g.querySelectorAll('.item')); };
    var visibleItems = allItems;
    var shown = grids.map(function (g) { return g.offsetParent !== null; });
    var counts = grids.map(function (g, i) { return shown[i] ? visibleItems(g).length : 0; });
    var plan = computeAdPlan(counts, AD_EVERY, AD_MAX);
    grids.forEach(function (grid, gi) {
      if (!shown[gi]) return;
      var pos = plan[gi];
      var slots = Array.prototype.filter.call(grid.children, function (el) {
        return el.classList.contains('ad-slot');
      });
      while (slots.length > pos.length) {
        var extra = slots.pop();
        extra.parentNode.removeChild(extra);
      }
      while (slots.length < pos.length) {
        var fresh = proto.cloneNode(true);
        grid.appendChild(fresh);
        slots.push(fresh);
      }
      if (!slots.length) return;
      var put = function (el, ref) {
        if (el.classList.contains('ad-slot')) return;
        if (ref) grid.insertBefore(el, ref); else grid.appendChild(el);
      };
      var vis = visibleItems(grid);
      var hidden = allItems(grid).filter(function (el) { return vis.indexOf(el) < 0; });
      var from = 0;
      pos.forEach(function (p, j) {
        for (var k = from; k < p; k++) put(vis[k], slots[j]);
        from = p;
      });
      for (var k = from; k < vis.length; k++) put(vis[k], null);
      hidden.forEach(function (el) { put(el, null); });
    });
  }
  function apply() {
    var mode = select ? select.value : 'date';
    var chain = chainSel ? chainSel.value : 'all';
    grids.forEach(function (grid) {
      var group = grid.closest('.chain-group');
      if (group) group.style.display = (chain === 'all' || group.dataset.chain === chain) ? '' : 'none';
      var items = Array.prototype.slice.call(grid.querySelectorAll('.item'));
      items.sort(function (a, b) {
        if (mode === 'kcal') {
          return parseFloat(b.dataset.kcal || '-1') - parseFloat(a.dataset.kcal || '-1');
        }
        return (b.dataset.date || '').localeCompare(a.dataset.date || '');
      });
      items.forEach(function (el) { grid.appendChild(el); });
    });
    placeAds();
    // 初回はページ末尾のAD_JSがpushするので、まだ無ければ何もしない
    if (window.syncAds) window.syncAds();
  }
  if (select) select.addEventListener('change', apply);
  if (chainSel) chainSel.addEventListener('change', apply);
  apply();
})();
</script>
""".replace("__AD_PLAN__", AD_PLAN_JS).replace("__ADS_EVERY__", str(ADS_EVERY)).replace("__ADS_MAX__", str(ADS_MAX_PER_GRID))


def render_grouped(items: list[dict], sortable: bool = True) -> str:
    """商品を社ごと(config.jsonのchains順)にまとめ、各社の中は発売日の新しい順に並べる。"""
    attr = " data-sortable" if sortable else ""
    sections = []
    active = [c for c in CHAINS if any(it["chain"] == c["slug"] for it in items)]
    for c in active:
        group = [it for it in items if it["chain"] == c["slug"]]
        group.sort(key=lambda it: effective_date(it) or "", reverse=True)
        cards = "\n".join(render_card(it) for it in group)
        sections.append(
            f'<section class="chain-group" data-chain="{esc(c["slug"])}">\n'
            f'<h3>{esc(c["name"])} ({len(group)}件)</h3>\n'
            # 広告枠はここでは置かない(SORT_JSが見えているカードの間に差し込む)
            f'<div class="grid"{attr}>\n{cards}\n</div>\n</section>'
        )
    return "\n".join(sections)


SEARCH_JS = """
<script>
(function () {
  var box = document.getElementById('search-input');
  var results = document.getElementById('search-results');
  if (!box || !results) return;
  var index = null;
  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function safeUrl(u) {
    u = String(u == null ? '' : u);
    return (/^(https?:\\/\\/|\\/)/.test(u) && u.indexOf('//') !== 0) ? u : '#';
  }
  box.addEventListener('input', function () {
    var q = box.value.trim();
    if (!q) { results.innerHTML = ''; return; }
    function render() {
      var lower = q.toLowerCase();
      var hits = index.filter(function (it) {
        return it.n.toLowerCase().indexOf(lower) !== -1;
      }).slice(0, 50);
      results.innerHTML = hits.map(function (it) {
        return '<a class="item" data-chain="' + esc(it.c) + '" href="' + esc(safeUrl(it.u)) + '">' +
          '<div class="badge">' + esc(it.cn) + '</div><div class="t">' + esc(it.n) +
          '</div><div class="meta">' + esc(it.d || '') + '</div></a>';
      }).join('');
    }
    if (index) { render(); return; }
    fetch('/search-index.json').then(function (r) { return r.json(); }).then(function (data) {
      index = data; render();
    });
  });
})();
</script>
"""


def build_search_index(items: list[dict], regulars: list[dict] | None = None) -> list[dict]:
    """regulars: 定番商品。日付の欄には「定番」と出す(発売日ではないため)。"""
    return [
        {
            "n": it["name"],
            "u": "/" + item_url(it),
            "c": it["chain"],
            "cn": CHAIN_NAME.get(it["chain"], it["chain"]),
            "d": effective_date(it) or "",
        }
        for it in items
    ] + [
        {
            "n": r["name"],
            "u": "/" + item_url(r),
            "c": r["chain"],
            "cn": CHAIN_NAME.get(r["chain"], r["chain"]),
            "d": "定番" + ("（一覧から消えた）" if is_regular_ended(r) else ""),
        }
        for r in regulars or []
    ]


def chain_options() -> str:
    """社別絞り込みの<option>。config.jsonのchains順で、社が増えても自動で並ぶ。"""
    return "".join(f'<option value="{esc(c["slug"])}">{esc(c["name"])}</option>' for c in CHAINS)


def render_grid_page(title: str, description: str, items: list[dict], canonical: str,
                      show_filters: bool = True, review_chain: str | None = None,
                      heading: str | None = None,
                      crumbs: list[tuple[str, str]] | None = None,
                      lead_html: str = "",
                      ld_crumbs: list[tuple[str, str]] | None = None,
                      after_body: str = "") -> str:
    """heading: ページ見出し(h1)。省略時はtitleと同じ。titleは検索結果に出る<title>用で、
    チェーン別ページのように見出しと変えたいときに分ける。crumbs: パンくずの(名前, URL)の並び。
    ld_crumbs: 見えるパンくずは出さず、BreadcrumbList の JSON-LD だけ出したいときの並び(crumbs があればそちらが優先)。"""
    heading = heading or title
    leadline = (lead_html + "\n") if lead_html else ""   # 導入文が無いページでは空行も出さない（従来の出力と完全一致）
    ld = breadcrumb_ld(crumbs or ld_crumbs) if (crumbs or ld_crumbs) else ""
    nav = breadcrumb_nav(crumbs) if crumbs else ""
    navline = (nav + "\n") if nav else ""   # パンくずが無いページでは空白行も出さない（従来の出力と完全一致させる）
    reviews_section = render_review_cards("ネタフルの最新レビュー", latest_reviews(review_chain, 5))
    if not items:
        body = (f"<h1 class='page-title'>{esc(heading)}</h1>{nav}<p class='empty'>商品がありません。</p>\n"
                + (f"{after_body}\n" if after_body else "") + f"{reviews_section}")
        return page_shell(title, description, body, canonical, extra_head=ld)
    filters = ""
    if show_filters:
        filters = f"""<div class="sort-bar">
<label>並び替え: <select id="sort-select"><option value="date">発売日順</option>
<option value="kcal">カロリー順</option></select></label>
<label>絞り込み: <select id="chain-filter"><option value="all">すべて</option>
{chain_options()}</select></label>
</div>"""
    body = f"""<h1 class="page-title">{esc(heading)} ({len(items)}件)</h1>
{navline}{leadline}{filters}
{render_grouped(items)}
{after_body + chr(10) if after_body else ""}{render_ad_template() if show_filters else ""}
{SORT_JS if show_filters else ""}
{reviews_section}"""
    return page_shell(title, description, body, canonical, extra_head=ld, header_ad=True)


# --- アクセスランキング(直近7日) ---------------------------------------------
# 集計は別サービス。ここでは data/access_ranking.json(scripts/access_ranking.py が保存)を読むだけで、
# ネットワークには行かない。表示回数は画面に出さない。ranking_url が空・データ無し・古い・
# 突き合わせて0件のときは、トップの欄もランキングページもフッターのリンクも出さない。
RANKING_TOP_LIMIT = 5
RANKING_PAGE_LIMIT = 20
# 順位表示のCSS。ランキングが有効なときだけ出す(無効時は全ページの出力を従来と完全に一致させる)
RANKING_CSS = ".item .rank-no { font-size: 12px; font-weight: 700; color: var(--accent); margin-bottom: 2px; }\n"
# トップのランキング枠で、5件目のカードと「もっと見る」の間を空ける（オーナー要望 2026-12-10）
RANKING_CSS += ".ranking-more { margin-top: 20px; }\n"
RANKING: list[tuple[int, dict]] = []   # main() が set_ranking() で設定する [(順位, 商品), ...]
RANKING_PERIOD = ""


def set_ranking(entries: list[tuple[int, dict]], period: str = "") -> None:
    global RANKING, RANKING_PERIOD
    RANKING, RANKING_PERIOD = list(entries), period


def build_ranking(items: list[dict], now: datetime.datetime | None = None, path: Path | None = None):
    """保存済みランキングを、実在する商品ページだけに絞って [(順位, 商品), ...] と期間表記を返す。"""
    saved = access_ranking.load_saved(path or access_ranking.RANKING_PATH, now)
    valid = {"/" + item_url(it): it for it in items}
    entries = access_ranking.match_items(saved, valid, RANKING_PAGE_LIMIT)
    return entries, (access_ranking.period_label(saved) if saved and entries else "")


def render_ranking_top() -> str:
    if not RANKING:
        return ""
    cards = "\n".join(render_card(it, rank) for rank, it in RANKING[:RANKING_TOP_LIMIT])
    return f"""<h2>よく見られている商品（直近7日）</h2>
<div class="grid">
{cards}
</div>
<p class="ranking-more"><a href="/ranking/">ランキングをもっと見る →</a></p>"""


def render_ranking_page() -> str:
    cards = "\n".join(render_card(it, rank) for rank, it in RANKING[:RANKING_PAGE_LIMIT])
    site_url = CONFIG.get("site_url", "")
    body = f"""<h1 class="page-title">よく見られている商品ランキング（直近7日）</h1>
<p class="empty">{esc(RANKING_PERIOD)}に、このサイトでよく見られたページです。毎日更新しています。</p>
<div class="grid">
{cards}
</div>"""
    return page_shell("アクセスランキング（直近7日）",
                       f"{RANKING_PERIOD}に、コンビニポチでよく見られた商品のランキングです。毎日更新しています。",
                       body, site_url + "ranking/",
                       extra_head=breadcrumb_ld([("トップ", site_url), ("アクセスランキング", site_url + "ranking/")]),
                       header_ad=True)


def render_top(items: list[dict], today: datetime.date | None = None) -> str:
    weeks = sorted({w for it in items if (w := week_start(effective_date(it)))}, reverse=True)
    weeks_set = set(weeks)

    # トップは「今日(Asia/Tokyo)を含む週」を主に表示する。来週発売分だけの
    # 週が最大の週になっていても、それをトップに出さない(未来週バグ対策)。
    # 今週が0件なら直近の過去週を出す。
    today_week = week_start((today or datetime.datetime.now(JST).date()).isoformat())
    if today_week in weeks_set:
        current_week = today_week
    else:
        past_weeks = [w for w in weeks if w <= today_week]
        current_week = past_weeks[0] if past_weeks else (weeks[0] if weeks else None)
    current_items = [it for it in items if week_start(effective_date(it)) == current_week]

    next_week = None
    next_items: list[dict] = []
    if today_week:
        candidate_next = (
            datetime.date.fromisoformat(today_week) + datetime.timedelta(days=7)
        ).isoformat()
        if candidate_next in weeks_set and candidate_next != current_week:
            next_week = candidate_next
            next_items = [it for it in items if week_start(effective_date(it)) == next_week]

    site_url = CONFIG.get("site_url", "")
    search_html = """<div class="searchbox"><input id="search-input" type="search"
placeholder="商品名で検索（例: おむすび、チョコ）"></div>
<div class="grid" id="search-results"></div>"""

    weeks_link = f'<p><a href="/weeks/">週別アーカイブ一覧（全{len(weeks)}週）を見る →</a></p>' if weeks else ""

    chain_links = "\n".join(
        f'<a href="/chains/{c["slug"]}/">{esc(c["name"])}</a>' for c in CHAINS
    )

    about = CONFIG.get("about") or []
    about_html = ""
    if about:
        paras = "\n".join(f"<p>{esc(x)}</p>" for x in about)
        about_html = f'<section class="about"><h2>{esc(CONFIG["site_title"])}について</h2>\n{paras}\n</section>'

    current_label = f"{current_week} の週の新商品" if current_week else "新商品"
    next_section = ""
    if next_items:
        next_section = f"""<h2>来週の新商品 ({len(next_items)}件)</h2>
{render_grouped(next_items, sortable=False)}"""

    ranking_html = render_ranking_top()
    ranking_block = (ranking_html + "\n") if ranking_html else ""   # 無いときは出力を従来と完全に一致させる

    summary_html = top_summary(items, current_week, "今週" if current_week == today_week else "直近の週")

    body = f"""{summary_html}<div class="chainlist">
{chain_links}
</div>
<h2>商品名で検索</h2>
{search_html}
{SEARCH_JS}
{ranking_block}{render_review_cards("ネタフルの最新レビュー", latest_reviews(None, 6))}
<h2>{esc(current_label)} ({len(current_items)}件)</h2>
<div class="sort-bar">
<label>並び替え: <select id="sort-select"><option value="date">発売日順</option>
<option value="kcal">カロリー順</option></select></label>
<label>絞り込み: <select id="chain-filter"><option value="all">すべて</option>
{chain_options()}</select></label>
</div>
{render_grouped(current_items)}
{render_ad_template()}
{SORT_JS}
{next_section}
{weeks_link}
{about_html}"""
    # 検索結果のサイト名。サブドメイン(conbini.netaful.jp)は何も指定しないと親ドメインの
    # 「ネタフル」と表示されるので、トップページに WebSite 構造化データでサイト名を伝える
    # (2026-10-07)。反映までは数日〜数週間かかる
    site_name_ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": CONFIG["site_title"],
        "alternateName": ["Conbini Pochi"],
        "url": site_url,
    }, ensure_ascii=False).replace("<", "\\u003c")
    return page_shell(
        CONFIG["site_title"], CONFIG["site_description"], body, site_url,
        extra_head=f'<script type="application/ld+json">{site_name_ld}</script>',
        header_ad=True,
        header_note=updated_label(),
        is_top=True,
    )


def render_weeks_index(items: list[dict]) -> str:
    by_week: dict[str, int] = {}
    for it in items:
        w = week_start(effective_date(it))
        if w:
            by_week[w] = by_week.get(w, 0) + 1
    rows = "\n".join(
        f'<a href="/weeks/{w}/">{w} の週<span class="n">{n}件</span></a>'
        for w, n in sorted(by_week.items(), reverse=True)
    )
    body = f"""<h1 class="page-title">週別アーカイブ ({len(by_week)}週)</h1>
<div class="weeklist">
{rows}
</div>"""
    site_url = CONFIG.get("site_url", "")
    return page_shell("週別アーカイブ", "週ごとの新商品一覧", body,
                       site_url + "weeks/",
                       extra_head=breadcrumb_ld([("トップ", site_url), ("週別アーカイブ", site_url + "weeks/")]))


def render_chains_top() -> str:
    links = "\n".join(f'<a href="/chains/{c["slug"]}/">{esc(c["name"])}</a>' for c in CHAINS)
    body = f'<h1 class="page-title">コンビニ一覧</h1><div class="chainlist">{links}</div>'
    site_url = CONFIG.get("site_url", "")
    return page_shell("コンビニ一覧", "・".join(c["name"] for c in CHAINS) + "の商品一覧", body,
                       site_url + "chains/",
                       extra_head=breadcrumb_ld([("トップ", site_url), ("コンビニ一覧", site_url + "chains/")]))


def week_breadcrumbs(week: str) -> list[tuple[str, str]]:
    """週別ページ(/weeks/YYYY-MM-DD/)の BreadcrumbList 用。トップ > 週別アーカイブ > その週。"""
    site_url = CONFIG.get("site_url", "")
    return [("トップ", site_url), ("週別アーカイブ", site_url + "weeks/"),
            (f"{week} の週", site_url + f"weeks/{week}/")]


# ---------------------------------------------------------------------------
# SEO: パンくず・同名商品の書き分け・関連商品・チェーン別ページの説明文
# ---------------------------------------------------------------------------

def breadcrumb_ld(crumbs: list[tuple[str, str]]) -> str:
    """BreadcrumbList の JSON-LD(<script>タグ)。crumbsは(名前, 絶対URL)をトップから順に並べたもの。"""
    data = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": name, "item": url}
            for i, (name, url) in enumerate(crumbs, 1)
        ],
    }
    # 商品名に </script> が入っても script から抜け出せないよう < をエスケープする
    ld_json = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{ld_json}</script>'


def breadcrumb_nav(crumbs: list[tuple[str, str]]) -> str:
    """見えるパンくず（タイトルの下）。JSON-LD と同じ crumbs を渡し、末尾（現在のページ）はリンクにしない。
    href はサイト内パスにする（商品ページの既存の nav.crumbs と同じ書き方）。"""
    site_url = CONFIG.get("site_url", "")
    parts = []
    for name, url in crumbs[:-1]:
        href = url[len(site_url):] if site_url and url.startswith(site_url) else url
        parts.append(f'<a href="/{esc(href.lstrip("/"))}">{esc(name)}</a>')
    if crumbs:
        parts.append(f'<span aria-current="page">{esc(crumbs[-1][0])}</span>')
    return '<nav class="crumbs" aria-label="パンくずリスト">' + " &gt; ".join(parts) + "</nav>"


def item_regions(item: dict) -> list[str]:
    """商品ページの「販売地域」に出す地域のリスト。
    セブンは地域別ページごとに書き方が少し違う(後から九州が加わる等)ので和集合をとる。"""
    all_regions = list(item.get("regions") or [])
    for v in (item.get("variants") or {}).values():
        for r in v.get("regions") or []:
            if r not in all_regions:
                all_regions.append(r)
    return all_regions


# ローソンの region_text は「※中部地域のローソンのみのお取り扱いとなります。」のような注記。
# この2つの定型文だけ地域名を取り出す(それ以外の注記は地域として使わない)
LAWSON_ONLY_RE = re.compile(r"^※(.+?)(?:地域)?のローソンのみのお取り扱いとなります。$")
LAWSON_EXCEPT_RE = re.compile(r"^※(.+?)(?:地域)?のローソンではお取り扱いしておりません。$")

REGION_SHORT_MAX = 10   # 地域名をそのまま補足に使う長さの上限(これを超えたら「先頭＋ほか」)
REGION_FULL_MAX = 20    # 「先頭＋ほか」でも区別できないとき、全地域を出してよい長さの上限


def region_label(item: dict) -> tuple[str, str]:
    """同名商品の補足に使う販売地域を(短い形, 全部の形)で返す。地域が分からなければ空文字。
    短い形は、長いときだけ「北海道ほか」のように先頭＋ほかにする。"""
    regions = item_regions(item)
    if regions:
        full = "・".join(regions)
        short = full if len(full) <= REGION_SHORT_MAX else regions[0] + "ほか"
        return short, full
    text = item.get("region_text") or ""
    m = LAWSON_ONLY_RE.match(text)
    if m:
        label = f"{m.group(1)}のみ"
        return label, label
    m = LAWSON_EXCEPT_RE.match(text)
    if m:
        label = f"{m.group(1)}を除く"
        return label, label
    if text and len(text) <= REGION_SHORT_MAX and "※" not in text:
        return text, text
    return "", ""


def launch_labels(item: dict) -> tuple[str, str]:
    """発売日の補足を(「2026年10月発売」, 「2026年10月20日発売」)で返す。launch_dateが無ければ空文字。
    effective_date(週開始日や初検出日の代替)は発売日ではないので使わない。"""
    try:
        d = datetime.date.fromisoformat(item.get("launch_date") or "")
    except ValueError:
        return "", ""
    return f"{d.year}年{d.month}月発売", f"{d.year}年{d.month}月{d.day}日発売"


def price_label(item: dict) -> str:
    incl = item.get("price_incl_tax")
    return f"税込{yen(incl)}円" if incl is not None else ""


def name_key(name: str | None) -> str:
    """同名判定用の商品名。NFKCにして空白を除く。"""
    return re.sub(r"\s+", "", nfkc(name))


def disambiguation_labels(group: list[dict]) -> dict[str, str] | None:
    """同じチェーンで同名の商品群に、互いを区別できる短い補足(product_id→補足)を付ける。
    販売地域 → 地域＋発売月 → 地域＋発売日 → 地域＋発売日＋価格 の順に詳しくしていき、
    全員の補足が空でなく、かつ重ならない最初の段階を使う(群の中は同じ段階でそろえる)。
    どの段階でも区別できなければNone(無理に作らない)。"""
    def parts(item: dict) -> dict[str, str]:
        short, full = region_label(item)
        month, day = launch_labels(item)
        return {"short": short, "full": full if len(full) <= REGION_FULL_MAX else "",
                "month": month, "day": day, "price": price_label(item)}

    levels = [
        ["short"], ["full"], ["short", "month"], ["short", "day"],
        ["full", "day"], ["short", "day", "price"], ["full", "day", "price"],
        ["day"], ["day", "price"], ["price"],
    ]
    infos = {it["product_id"]: parts(it) for it in group}
    for keys in levels:
        labels = {pid: "・".join(info[k] for k in keys if info[k]) for pid, info in infos.items()}
        # その段階で材料が足りない商品(補足が空)がいれば、その段階は使えない
        if all(labels.values()) and len(set(labels.values())) == len(labels):
            return labels
    return None


def build_context(items: list[dict]) -> dict:
    """商品ページに必要な、サイト全体を見ないと決まらない情報(同名商品・関連商品の材料)を作る。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for it in items:
        groups.setdefault((it["chain"], name_key(it["name"])), []).append(it)
    same_name: dict[tuple[str, str], list[dict]] = {}
    labels: dict[tuple[str, str], str] = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        group = sorted(group, key=lambda it: it["product_id"])
        found = disambiguation_labels(group)
        for it in group:
            key = (it["chain"], it["product_id"])
            same_name[key] = group
            if found:
                labels[key] = found[it["product_id"]]
    by_chain: dict[str, list[dict]] = {}
    for it in items:
        by_chain.setdefault(it["chain"], []).append(it)
    return {"same_name": same_name, "labels": labels, "by_chain": by_chain}


RELATED_LIMIT = 6


def related_items(item: dict, ctx: dict, limit: int = RELATED_LIMIT) -> tuple[str, list[dict]]:
    """同じチェーンの他の商品を最大limit件。(見出しの種類, 商品)を返す。
    同じカテゴリを先に、足りなければチェーン内から補う。どちらも基準日(effective_date)が
    近い順で、同名商品と自分自身は除く。同じ日の中は(自分,相手)の組から決まるハッシュ順で、
    毎回同じ結果になる。基準日が離れた商品は新商品が増えても入れ替わらない。"""
    import hashlib
    me = (item["chain"], item["product_id"])
    same = {it["product_id"] for it in ctx["same_name"].get(me, [])}
    my_key = name_key(item["name"])
    base = effective_date(item)
    try:
        base_day = datetime.date.fromisoformat(base) if base else None
    except ValueError:
        base_day = None

    def distance(other: dict) -> tuple:
        od = effective_date(other)
        try:
            gap = abs((datetime.date.fromisoformat(od) - base_day).days) if od and base_day else 10**6
        except ValueError:
            gap = 10**6
        tie = hashlib.md5(f"{item['product_id']}|{other['product_id']}".encode()).hexdigest()
        return (gap, tie)

    pool = [
        it for it in ctx["by_chain"].get(item["chain"], [])
        if it["product_id"] != item["product_id"] and it["product_id"] not in same
        and name_key(it["name"]) != my_key
    ]
    category = item.get("category")
    in_cat = sorted([it for it in pool if category and it.get("category") == category], key=distance)[:limit]
    picked = list(in_cat)
    kind = "category"
    if len(picked) < limit:
        taken = {it["product_id"] for it in picked}
        rest = sorted([it for it in pool if it["product_id"] not in taken], key=distance)
        picked += rest[: limit - len(picked)]
        kind = "chain" if not in_cat else "mixed"
    return kind, picked


def render_link_list(items: list[dict], labels: dict[tuple[str, str], str] | None = None,
                     with_date: bool = False) -> str:
    """商品名リンク＋価格・kcal(・発売日)の小さなリスト。リンクは普通の<a href>(カードと同じ「/」始まり)。"""
    rows = []
    for it in items:
        label = (labels or {}).get((it["chain"], it["product_id"]))
        shown = it["name"] + (f"（{label}）" if label else "")
        meta = []
        price = price_html(it)
        if price:
            meta.append(price)
        kcal = (it.get("nutrition") or {}).get("kcal")
        if kcal is not None:
            meta.append(f"{kcal:g}kcal")
        if with_date and it.get("launch_date"):
            meta.append(f"{it['launch_date']}発売")
        meta_html = f'<span class="m">{esc("・".join(meta))}</span>' if meta else ""
        rows.append(f'<li><a href="/{esc(item_url(it))}">{esc(shown)}</a>{meta_html}</li>')
    return '<ul class="linklist">\n' + "\n".join(rows) + "\n</ul>"


def render_same_name_block(item: dict, ctx: dict) -> str:
    """同じチェーンで同名の他の商品へのリンク。補足が作れなかった組は商品番号で見分けられるようにする。"""
    group = ctx["same_name"].get((item["chain"], item["product_id"]))
    if not group:
        return ""
    others = [it for it in group if it["product_id"] != item["product_id"]]
    shown = {}
    for it in others:
        key = (it["chain"], it["product_id"])
        shown[key] = ctx["labels"].get(key) or f"商品番号{it['product_id']}"
    return (f'<h2>同じ名前の商品（他に{len(others)}件）</h2>\n'
            f'{render_link_list(others, shown, with_date=True)}')


def render_related_block(item: dict, ctx: dict, chain_name: str) -> str:
    kind, picked = related_items(item, ctx)
    if not picked:
        return ""
    if kind == "category":
        heading = f"{chain_name}の同じカテゴリ（{item['category']}）の商品"
    elif kind == "chain":
        heading = f"同じ時期の{chain_name}の商品"
    else:
        heading = f"{chain_name}の関連商品"
    return f'<h2>{esc(heading)}</h2>\n{render_link_list(picked)}'


def chain_page_title(chain_name: str) -> str:
    return f"{chain_name}の新商品一覧（発売日順）"


def chain_page_heading(chain_name: str) -> str:
    return f"{chain_name}の新商品一覧"


def _md(iso: str) -> str:
    d = datetime.date.fromisoformat(iso)
    return f"{d.month}月{d.day}日"


def chain_page_lead(items: list[dict], today: datetime.date | None = None) -> str:
    """チェーン別ページの導入文(事実のみ)。最新の発売日とその件数、今週(JST)の件数と週アーカイブへのリンク。"""
    dates = []
    for it in items:
        d = effective_date(it)
        if d:
            try:
                datetime.date.fromisoformat(d)
            except ValueError:
                continue
            dates.append(d)
    if not dates:
        return ""
    newest = max(dates)
    text = f"最新は{esc(_md(newest))}発売の{dates.count(newest)}件。"
    today = today or datetime.datetime.now(JST).date()
    wk = week_start(today.isoformat())
    n_week = sum(1 for d in dates if week_start(d) == wk)
    if n_week:
        text += (f'<a href="/weeks/{wk}/">今週（{esc(_md(wk))}〜）の新商品</a>は{n_week}件です。')
    return f'<p class="lead" style="font-size:14px;color:var(--muted);margin:8px 0 12px">{text}</p>'


SUMMARY_STYLE = "font-size:14px;color:var(--muted);margin:8px 0 12px"
SUMMARY_CATEGORY_LIMIT = 6
SUMMARY_RANKING_LIMIT = 3


def _week_items(items: list[dict], wk: str) -> list[dict]:
    return [it for it in items if week_start(effective_date(it)) == wk]


def _range_text(lo, hi, fmt) -> str:
    return fmt(lo) if lo == hi else f"{fmt(lo)}〜{fmt(hi)}"


def chain_page_summary(chain_slug: str, items: list[dict], today: datetime.date | None = None,
                       weeks: set[str] | None = None,
                       ranking: list[tuple[int, dict]] | None = None) -> str:
    """チェーン別ページの要約ブロック(導入文の直下)。data/products と保存済みランキングだけから、
    生成時に計算する。事実のみ。公式カテゴリ・カロリーは、今週分の半分以上に値があるときだけ出す
    (商品名からの推定は件数に使わない)。weeks: サイト全体で商品がある週の集合(前週ページの有無の判定用)。"""
    today = today or datetime.datetime.now(JST).date()
    wk = week_start(today.isoformat())
    prev = (datetime.date.fromisoformat(wk) - datetime.timedelta(days=7)).isoformat()
    weeks = weeks if weeks is not None else {w for it in items if (w := week_start(effective_date(it)))}
    cur = _week_items(items, wk)
    n_prev = len(_week_items(items, prev))
    rows: list[str] = []

    if cur:
        row = f"今週の新商品 {len(cur)}件"
        if n_prev and prev in weeks:
            row += f'（<a href="/weeks/{prev}/">前週</a> {n_prev}件）'
        else:
            row += f"（前週 {n_prev}件）"
        rows.append(row)

        incl = [float(it["price_incl_tax"]) for it in cur if it.get("price_incl_tax") is not None]
        excl = [float(it["price_excl_tax"]) for it in cur if it.get("price_excl_tax") is not None]
        if incl:
            rows.append("今週分の価格帯 " + _range_text(min(incl), max(incl), lambda v: f"¥{yen(v)}"))
        elif excl:
            rows.append("今週分の価格帯 " + _range_text(min(excl), max(excl), lambda v: f"¥{yen(v)}") + "（税抜）")

        cats: dict[str, int] = {}
        for it in cur:
            if it.get("category"):
                cats[it["category"]] = cats.get(it["category"], 0) + 1
        n_cat = sum(cats.values())
        if n_cat and n_cat * 2 >= len(cur):
            ordered = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))
            parts = [f"{esc(c)} {n}件" for c, n in ordered[:SUMMARY_CATEGORY_LIMIT]]
            rest = sum(n for _, n in ordered[SUMMARY_CATEGORY_LIMIT:])
            if rest:
                parts.append(f"ほか {rest}件")
            rows.append("カテゴリ内訳（公式カテゴリ）: " + "・".join(parts))

        kcals = [float((it.get("nutrition") or {})["kcal"]) for it in cur
                 if (it.get("nutrition") or {}).get("kcal") is not None]
        if kcals and len(kcals) * 2 >= len(cur):
            rows.append("今週分のカロリー帯 " + _range_text(min(kcals), max(kcals), lambda v: f"{int(v)}") + "kcal")
    else:
        past = sorted((w for w in {week_start(effective_date(it)) for it in items} if w and w < wk), reverse=True)
        if past:
            rows.append(f"今週（{esc(_md(wk))}〜）の新商品はまだありません。"
                        f'直近は<a href="/weeks/{past[0]}/">{esc(_md(past[0]))}の週</a>の'
                        f"{len(_week_items(items, past[0]))}件です。")

    ranked = [it for _, it in (RANKING if ranking is None else ranking) if it.get("chain") == chain_slug]
    if ranked:
        links = "・".join(f'<a href="/{item_url(it)}">{esc(it["name"])}</a>'
                          for it in ranked[:SUMMARY_RANKING_LIMIT])
        rows.append(f"よく見られている商品（直近7日）: {links}")

    others = "・".join(f'<a href="/chains/{c["slug"]}/">{esc(c["name"])}</a>' for c in CHAINS
                      if c["slug"] != chain_slug)
    if others:
        rows.append(f"ほかのコンビニ: {others}")

    lis = "\n".join(f"<li>{r}</li>" for r in rows)
    return (f'<div class="summary" style="{SUMMARY_STYLE}">\n'
            f'<ul style="margin:0;padding-left:1.2em;list-style:disc">\n{lis}\n</ul>\n</div>')


def top_summary(items: list[dict], wk: str | None, label: str) -> str:
    """トップの冒頭1文。指定週のチェーン別件数を、多い順(同数はCHAINSの並び)に並べる。0件のチェーンは省く。"""
    if not wk:
        return ""
    counts = {c["slug"]: len(_week_items([it for it in items if it["chain"] == c["slug"]], wk)) for c in CHAINS}
    order = sorted((c for c in CHAINS if counts[c["slug"]]), key=lambda c: -counts[c["slug"]])
    if not order:
        return ""
    total = sum(counts.values())
    parts = "・".join(f'<a href="/chains/{c["slug"]}/">{esc(c["name"])}</a> {counts[c["slug"]]}件' for c in order)
    return (f'<p class="summary" style="{SUMMARY_STYLE}">{esc(label)}（{esc(_md(wk))}〜）の新商品は全{total}件。{parts}。</p>\n')


def chain_page_description(chain_name: str, items: list[dict]) -> str:
    """チェーン別ページの説明文。件数と、いちばん新しい商品名(最大3件)の事実の組み立てだけ。
    載せていない項目(ミニストップのカロリー等)は名乗らない。長くなるときは商品名を減らす。"""
    ranked = sorted(items, key=lambda it: (effective_date(it) or "", it.get("first_seen_at") or "",
                                           it["product_id"]), reverse=True)
    names: list[str] = []
    for it in ranked:
        if it["name"] not in names:
            names.append(it["name"])
        if len(names) == 3:
            break
    has_kcal = any((it.get("nutrition") or {}).get("kcal") is not None for it in items)
    facts = "カロリー・価格・栄養成分" if has_kcal else "価格・発売日"
    desc = ""
    for n in (3, 2, 1, 0):
        recent = f"最近の新商品は{'・'.join('「' + x + '」' for x in names[:n])}など。" if n else ""
        desc = f"{chain_name}の新商品{len(items)}件を発売日順に記録。{recent}{facts}を掲載。"
        if len(desc) <= 120:
            break
    return desc


def item_lastmod(item: dict) -> str | None:
    """商品ページのlastmod(日付)。初検出日と取得日のうち新しいほう。
    fetched_atは、セブンでは新しい地域ページを取り込んだとき、他社では新規保存のときだけ
    書き換わる(毎回の巡回では更新されない)ので、「データが実際に変わった日」として使える。"""
    days = [(item.get(k) or "")[:10] for k in ("first_seen_at", "fetched_at")]
    days = [d for d in days if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
    return max(days) if days else None


def jp_date(iso: str) -> str:
    """2026-10-27 → 2026年10月27日(ゼロ埋めなし)。日付の形でなければそのまま返す。"""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", iso or "")
    return f"{int(m[1])}年{int(m[2])}月{int(m[3])}日" if m else (iso or "")


def launch_fact(item: dict, date: str) -> tuple[str, str]:
    """基本情報の表の「発売日」行(行名, 値)。
    launch_date があれば「発売日」。公式の書き方(「…以降順次発売」など)は添えて残す。
    無い商品(ファミマの一部など)は週開始日・初検出日で代替しているので「発売週」とする。"""
    if not date:
        return "発売日", ""
    base = jp_date(date)
    if not item.get("launch_date"):
        return "発売週", base
    text = (item.get("launch_text") or "").strip()
    if not text:
        return "発売日", base
    # 公式の文言が日付だけ、または先頭の日付が発売日と同じなら、文言をそのまま使う(二重にしない)
    m = re.search(r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})", text)
    if m and f"{int(m[1])}-{int(m[2]):02d}-{int(m[3]):02d}" == item["launch_date"]:
        if re.fullmatch(r"\d{4}\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}\s*日?", text):
            return "発売日", base
        return "発売日", re.sub(r"(?<!\d)0(\d)(?=[月日])", r"\1", text)
    # 年の無い「10月6日（火）発売の新商品」型で月日が発売日と同じなら、年を前に付けて1つにする(二重にしない)
    md = re.match(r"\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if md and f"{int(md[1]):02d}-{int(md[2]):02d}" == item["launch_date"][5:]:
        return "発売日", f"{int(item['launch_date'][:4])}年" + re.sub(r"(?<!\d)0(\d)(?=[月日])", r"\1", text.strip())
    return "発売日", f"{base}（{text}）"


def render_item_page(item: dict, ctx: dict | None = None) -> str:
    chain_name = CHAIN_NAME.get(item["chain"], item["chain"])
    nutrition = item.get("nutrition")
    nut_rows = ""
    if nutrition:
        labels = [
            ("kcal", "熱量", "kcal"), ("protein_g", "たんぱく質", "g"),
            ("fat_g", "脂質", "g"), ("carbs_g", "炭水化物", "g"),
            ("sugar_g", "　糖質", "g"), ("fiber_g", "　食物繊維", "g"),
            ("salt_g", "食塩相当量", "g"),
        ]
        trs = []
        for key, label, unit in labels:
            v = nutrition.get(key)
            if v is None:
                continue
            trs.append(f"<tr><th>{esc(label)}</th><td>{v:g}{unit}</td></tr>")
        if trs:
            nut_rows = f"<h2>栄養成分</h2><table>{''.join(trs)}</table>"

    # アレルゲンの値は表示しない(オーナー決定 2026-12-04: 誤りが食べた人の体に直結する
    # デリケートな情報のため、全ポチ共通で転記表示をやめ、公式での確認の案内に替える)。
    # 収集は続けていて、アレルゲンのデータが有る商品にだけ案内を出す
    # (データが無い商品は今まで通り何も出さない)
    allergen_html = ""
    if item.get("allergens") is not None:
        allergen_html = "<p class='note'>アレルギー情報は公式サイトでご確認ください。</p>"

    # 基本情報の表(table.facts)。データが無い項目は行ごと出さない
    fact_rows: list[tuple[str, str]] = []
    date = effective_date(item) or ""
    date_label, date_value = launch_fact(item, date)
    if date_value:
        fact_rows.append((date_label, date_value))
    # セブンは地域別ページごとに販売地域の書き方が少し違う(後から九州が加わる等)ので和集合をとる
    all_regions = item_regions(item)
    if all_regions:
        fact_rows.append(("発売地域", "・".join(all_regions)))
    elif item.get("region_text"):
        fact_rows.append(("発売地域", item["region_text"]))
    if item.get("spec"):
        # 「規格（内容量）: 4個」型の接頭辞は表の行名(内容量)と重複するので外す
        fact_rows.append(("内容量", re.sub(r"^規格（内容量）\s*[:：]\s*", "", item["spec"])))
    if item.get("category"):
        fact_rows.append(("カテゴリ", item["category"]))
    facts_html = ""
    if fact_rows:
        trs = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in fact_rows)
        facts_html = f"<table class='facts'>{trs}</table>"

    # セブンは同じ商品が地域別ページ(URLの /hokkaido/ 等)に重複して載る。
    # 価格が地域で違うときだけ、地域名つきで価格を並べる
    variants_html = ""
    variants = item.get("variants") or {}
    if len({v.get("price_incl_tax") for v in variants.values()}) > 1:
        rows = []
        for key, v in variants.items():
            price = f"税込{yen(v['price_incl_tax'])}円" if v.get("price_incl_tax") is not None else ""
            rows.append(f"<tr><th>{esc(SEVEN_AREA_NAMES.get(key, key))}</th><td>{price}</td></tr>")
        variants_html = f"<h2>地域別の価格</h2><table>{''.join(rows)}</table>"

    official_url = safe_http_url(item.get("official_url") or (item.get("official_urls") or [None])[0])
    # 商品説明(あれば)→出典の行。説明が無い商品にも、公式URLがあれば出典の行を出す
    quote_html = ""
    if item.get("description"):
        quote_html = f"""<blockquote cite="{esc(official_url or '')}">{esc(item['description'])}</blockquote>"""
    fetched = (item.get("fetched_at") or item.get("first_seen_at") or "")[:10]
    source_html = ""
    if fetched or official_url:
        stamp = f"（{esc(jp_date(fetched))}時点）" if fetched else ""
        link = (f' ・\n<a href="{esc(official_url)}" target="_blank" rel="noopener">公式ページを見る</a>'
                if official_url else "")
        source_html = f'<p class="source">出典：{esc(chain_name)}公式サイト{stamp}{link}</p>'
        if item.get("description"):
            source_html += "\n<p class=\"warn\">※現在は公式ページが削除されている、または内容が変更されている場合があります。</p>"

    title = item["name"]
    canonical = CONFIG.get("site_url", "") + item_url(item)

    reviews_html = ""
    reviews = item_reviews(item)
    if reviews:
        reviews_html = f"""<h2>ネタフルのレビュー</h2>
<div class="review-grid">
{chr(10).join(render_review_card(a) for a in reviews)}
</div>"""

    related_html = ""
    related = select_related_articles(item, ARTICLES_BY_ID)
    if related:
        label, related_articles_list = related
        related_html = f"""<h2>関連するネタフルの記事（{esc(label)}）</h2>
<div class="review-grid">
{chr(10).join(render_review_card(a) for a in related_articles_list)}
</div>"""

    # 直接のレビューもキーワードの関連記事も無い商品には、そのコンビニの最新レビューを出す。
    # 商品名の完全一致にこだわらず、どの商品ページからもネタフルへ行けるようにする
    # (レビュー数がそれほど増えないため。2026-09-29 コグレ判断)
    if not reviews and not related:
        recent = latest_reviews(item["chain"], 4)
        if recent:
            related_html = f"""<h2>{esc(chain_name)}のネタフル最新レビュー</h2>
<div class="review-grid">
{chr(10).join(render_review_card(a) for a in recent)}
</div>"""

    # 商品ページの本文内の広告は1枠だけ。栄養成分・アレルゲン・地域別価格がある商品は
    # その下(ネタフルのレビュー欄の上)、無い商品はページ末尾に置く。どちらも公式説明文の
    # 引用ブロック(出典・注意書き含む)のすぐ隣にはならない。
    # これとは別に、ヘッダー下の枠(トップページと同じ枠)を2026-12-04のオーナー決定で
    # 追加した(page_shellのheader_adで出す)。2026-10-07時点では「スマホで最初の画面が
    # 広告で埋まる」ため上部には置かない判断だったが、デザイン統一を優先して置く
    has_extras = bool(nut_rows or allergen_html or variants_html)
    mid_ad = render_ad_slot() if has_extras else ""
    bottom_ad = "" if has_extras else render_ad_slot()

    # 同名商品の補足(販売地域・発売月など)と、同名商品・関連商品のリンク。
    # ctxが無い(単体で描画する)ときは何も足さない
    dup_label = (ctx or {}).get("labels", {}).get((item["chain"], item["product_id"]), "")
    dup_html = render_same_name_block(item, ctx) if ctx else ""
    more_html = render_related_block(item, ctx, chain_name) if ctx else ""
    h1_sub = f' <span class="sub">（{esc(dup_label)}）</span>' if dup_label else ""
    site_url = CONFIG.get("site_url", "")
    ld = breadcrumb_ld([
        ("トップ", site_url),
        (chain_name, f"{site_url}chains/{item['chain']}/"),
        (item["name"], canonical),
    ])

    h1_html = f"<h1>{esc(item['name'])}{h1_sub}</h1>"
    head_icon = item_head_icon_html(item)
    head_html = f'<div class="item-head">{head_icon}{h1_html}</div>' if head_icon else h1_html
    body = f"""<nav class="crumbs"><a href="/">トップ</a> &gt; <a href="/chains/{esc(item['chain'])}/">{esc(chain_name)}</a></nav>
<div class="detail">
<div class="badge" style="display:inline-block;font-size:11px;font-weight:700;color:#fff;
border-radius:4px;padding:2px 8px;background:var(--{esc(item['chain'])})">{esc(chain_name)}</div>
{head_html}
<p class="price">{price_html(item)}</p>
{facts_html}
{quote_html}
{source_html}
{nut_rows}
{allergen_html}
{variants_html}
{mid_ad}
{reviews_html}
{related_html}
{dup_html}
{more_html}
{bottom_ad}
</div>"""
    # 検索では「セブン ○○ カロリー」のようにコンビニ名や栄養成分も一緒に入力されやすいので、
    # タイトルと説明文にコンビニ名・カロリー・価格を入れる(2026-09-30)。
    # カロリーが載っていない商品(ファミマのパン等)は「カロリー」を名乗らない
    nut = item.get("nutrition") or {}
    facts = "カロリー・価格・栄養成分" if nut.get("kcal") is not None else "価格・発売日"
    # 同名商品だけ、「」の直後に全角かっこで補足を入れる(同名でない商品の title・説明文は変えない)
    dup_paren = f"（{dup_label}）" if dup_label else ""
    seo_title = f"{chain_name}「{title}」{dup_paren}の{facts}"
    bits = [f"{chain_name}の新商品「{title}」{dup_paren}"]
    if nut.get("kcal") is not None:
        bits.append(f"{nut['kcal']:g}kcal")
    if item.get("price_incl_tax") is not None:
        bits.append(f"税込{yen(item['price_incl_tax'])}円")
    if date:
        bits.append(f"{date}発売")
    seo_desc = "、".join(bits) + "。" + (item.get("description") or "")
    return page_shell(seo_title, seo_desc[:200], body, canonical, extra_head=ld, header_ad=True)


# ---------------------------------------------------------------------------
# 定番商品(2026-12-29から。ローソン・ファミリーマート。セブンイレブンは2027-01-01から試運転。記録は scripts/regular.py)
# ---------------------------------------------------------------------------
# 新商品のアーカイブとは別の種類。トップ・週別アーカイブ・ランキングには出さず、チェーン別ページの末尾の
# 「定番商品（N品）」と、商品ページ・検索・サイトマップに出す(カフェポチ・回転寿司ポチ・ファミレスポチの定番と同じ形)。
# 公式の一覧に載っている事実だけ(名前・価格・カロリー・販売地域・注記)で、説明文・画像は持たない。

def is_regular_ended(rec: dict) -> bool:
    return rec.get("status") == "ended"


def regular_kcal(rec: dict):
    return rec.get("kcal")


def regular_area(rec: dict) -> str:
    """販売地域の短い表示(ファミマの「北陸限定」など)。全国・ほぼ全国の品は空。"""
    return rec.get("area_cap") or ""


def render_regular_card(rec: dict) -> str:
    chain_name = CHAIN_NAME.get(rec["chain"], rec["chain"])
    kcal = regular_kcal(rec)
    kcal_html = f'<span class="kcal">{kcal:g}kcal</span>' if kcal is not None else ""
    icon = category_icon(rec)
    icon_html = (f'<img class="cat-icon" src="/assets/icons/cat/{icon[0]}.svg" width="32" height="32" '
                 f'alt="{esc(icon[1])}" loading="lazy" decoding="async">\n  ')
    meta = ["定番"]
    if regular_area(rec):
        meta.append(regular_area(rec))
    if rec.get("last_seen_at"):
        meta.append(f"{jp_date(rec['last_seen_at'])}に一覧で確認")
    if is_regular_ended(rec) and rec.get("ended_observed_at"):
        meta.append(f"{rec['ended_observed_at']}に一覧から消えた")
    return f"""<a class="item has-icon" href="/{esc(item_url(rec))}" data-kcal="{kcal if kcal is not None else ''}"
   data-chain="{esc(rec['chain'])}">
  {icon_html}<div class="badge">{esc(chain_name)}</div>
  <div class="t">{esc(rec['name'])}</div>
  <div class="price">{price_html(rec)}{kcal_html}</div>
  <div class="meta">{esc('・'.join(meta))}</div>
</a>"""


def render_regular_section(chain: dict, recs: list[dict]) -> str:
    """チェーン別ページの「定番商品（N品）」。新商品の一覧の後ろに、公式のカテゴリごとに並べる。
    一覧から消えた定番は最後にまとめる。ここのカードは並び替え・絞り込みの対象にしない。"""
    if not recs:
        return ""
    on = [r for r in recs if not is_regular_ended(r)]
    ended = [r for r in recs if is_regular_ended(r)]
    order = {c["label"]: i for i, c in enumerate((CONFIG.get("regular_categories") or {}).get(chain["slug"]) or [])}
    groups: dict[str, list[dict]] = {}
    for r in on:
        groups.setdefault(r.get("category") or "その他", []).append(r)
    parts = []
    for name in sorted(groups, key=lambda n: (order.get(n, len(order)), n)):
        group = sorted(groups[name], key=lambda r: (nfkc(r.get("name")), str(r["product_id"])))
        parts.append(f'<h3>{esc(name)}（{len(group)}品）</h3>\n<div class="grid">\n'
                     + "\n".join(render_regular_card(r) for r in group) + "\n</div>")
    if ended:
        ended = sorted(ended, key=lambda r: (str(r.get("ended_observed_at") or ""), str(r["product_id"])), reverse=True)
        parts.append(f'<h3>公式の一覧から消えた定番（{len(ended)}品）</h3>\n<div class="grid">\n'
                     + "\n".join(render_regular_card(r) for r in ended) + "\n</div>")
    return (f'<section class="regular-menu" id="regular">\n<h2>定番商品（{len(on)}品）</h2>\n'
            f'<p class="lead">{esc(chain["name"])}公式サイトのカテゴリ別の商品一覧に載っている商品を、記録を始めた日から'
            f'価格の変わった日と合わせて残しています。新商品として記録した商品は上の一覧にあります。</p>\n'
            + "\n".join(parts) + "\n</section>")


def regular_lastmod(rec: dict) -> str | None:
    """定番の商品ページの lastmod。記録開始・価格の変更・終了・再登場のうち最新の日(毎回の確認日は使わない)。"""
    days = [(rec.get("first_seen_at") or "")[:10], rec.get("ended_observed_at") or ""]
    days += [h.get("date") or "" for h in rec.get("price_history") or []]
    days += list(rec.get("relaunched_at") or [])
    days = [d for d in days if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
    return max(days) if days else None


def render_regular_item_page(rec: dict) -> str:
    chain_name = CHAIN_NAME.get(rec["chain"], rec["chain"])
    fact_rows: list[tuple[str, str]] = [("種別", "定番商品（公式のカテゴリ別の商品一覧に掲載）")]
    if rec.get("category"):
        fact_rows.append(("カテゴリ", rec["category"]))
    if rec.get("section"):
        fact_rows.append(("区分", rec["section"]))
    if rec.get("kcal_text"):
        fact_rows.append(("熱量", rec["kcal_text"]))
    if rec.get("region_text"):
        fact_rows.append(("発売地域", rec["region_text"]))
    elif rec.get("region_prefix"):
        fact_rows.append(("発売地域", rec["region_prefix"]))
    for n in rec.get("notes") or []:
        fact_rows.append(("注記", n))
    first = (rec.get("first_seen_at") or "")[:10]
    if first:
        fact_rows.append(("記録開始日", jp_date(first)))
    if is_regular_ended(rec):
        if rec.get("last_seen_at"):
            fact_rows.append(("一覧で最後に確認", jp_date(rec["last_seen_at"])))
        if rec.get("ended_observed_at"):
            fact_rows.append(("一覧から消えた日", jp_date(rec["ended_observed_at"])))
    elif rec.get("last_seen_at"):
        fact_rows.append(("一覧で最後に確認", jp_date(rec["last_seen_at"])))
    trs = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in fact_rows)
    facts_html = f"<table class='facts'>{trs}</table>"
    variants = rec.get("variants") or []
    if len(variants) > 1:
        vrows = ""
        for v in variants:
            vurl = safe_http_url(v.get("official_url"))
            link = f' <a href="{esc(vurl)}" target="_blank" rel="noopener">公式ページ</a>' if vurl else ""
            vrows += (f"<tr><th>{esc(v.get('region_text') or '販売地域不明')}</th>"
                      f"<td>{esc(price_html(v))}{link}</td></tr>")
        facts_html += f"<h2>地域別の価格</h2><table class='facts'>{vrows}</table>"

    hist = [h for h in rec.get("price_history") or [] if h.get("price_incl_tax") is not None or h.get("price_excl_tax") is not None]
    history_html = ""
    if len(hist) > 1:
        rows = "".join(f"<tr><th>{esc(jp_date(h.get('date') or ''))}</th><td>{esc(price_html(h))}</td></tr>"
                       for h in reversed(hist))
        history_html = f"<h2>価格の記録</h2><table>{rows}</table>"

    ended_html = ""
    if is_regular_ended(rec):
        ended_html = ("<p class='warn'>※公式サイトの商品一覧に載らなくなりました。"
                      "販売が終わった、または名前・商品番号が変わった可能性があります。</p>")
    official_url = safe_http_url(rec.get("official_url"))
    stamp = f"（{esc(jp_date(rec['last_seen_at']))}時点）" if rec.get("last_seen_at") else ""
    link = (f' ・\n<a href="{esc(official_url)}" target="_blank" rel="noopener">公式ページを見る</a>'
            if official_url else "")
    cat = f"「{esc(rec['category'])}」の商品一覧" if rec.get("category") else "の商品一覧"
    source_html = f'<p class="source">出典：{esc(chain_name)}公式サイト{cat}{stamp}{link}</p>'
    # アレルゲンは一覧に無いので持っていない。値は出さず、公式での確認を案内する(2026-12-04 オーナー決定と同じ方針)
    allergen_html = "<p class='note'>アレルギー情報は公式サイトでご確認ください。</p>"

    related_html = ""
    recent = latest_reviews(rec["chain"], 4)
    if recent:
        related_html = f"""<h2>{esc(chain_name)}のネタフル最新レビュー</h2>
<div class="review-grid">
{chr(10).join(render_review_card(a) for a in recent)}
</div>"""

    site_url = CONFIG.get("site_url", "")
    canonical = site_url + item_url(rec)
    ld = breadcrumb_ld([
        ("トップ", site_url),
        (chain_name, f"{site_url}chains/{rec['chain']}/"),
        (rec["name"], canonical),
    ])
    h1_html = f"<h1>{esc(rec['name'])}</h1>"
    head_html = f'<div class="item-head">{item_head_icon_html(rec)}{h1_html}</div>'
    body = f"""<nav class="crumbs"><a href="/">トップ</a> &gt; <a href="/chains/{esc(rec['chain'])}/">{esc(chain_name)}</a> &gt; <a href="/chains/{esc(rec['chain'])}/#regular">定番商品</a></nav>
<div class="detail">
<div class="badge" style="display:inline-block;font-size:11px;font-weight:700;color:#fff;
border-radius:4px;padding:2px 8px;background:var(--{esc(rec['chain'])})">{esc(chain_name)}</div>
{head_html}
<p class="price">{price_html(rec)}</p>
{facts_html}
{ended_html}
{source_html}
{allergen_html}
{history_html}
{related_html}
{render_ad_slot()}
</div>"""
    kcal = regular_kcal(rec)
    facts = "価格・カロリー" if kcal is not None else "価格"
    seo_title = f"{chain_name}「{rec['name']}」の{facts}（定番商品）"
    bits = [f"{chain_name}の定番商品「{rec['name']}」"]
    if kcal is not None:
        bits.append(f"{kcal:g}kcal")
    if rec.get("price_incl_tax") is not None:
        bits.append(f"税込{yen(rec['price_incl_tax'])}円")
    if rec.get("category"):
        bits.append(f"カテゴリは{rec['category']}")
    seo_desc = "、".join(bits) + "。公式サイトの商品一覧に載っている価格を、記録を始めた日から残しています。"
    return page_shell(seo_title, seo_desc[:200], body, canonical, extra_head=ld, header_ad=True)


# AIの学習データ集め専用のクローラーは断る。商品説明は各社公式サイトからの引用なので、
# 引用元への配慮として学習用にまとめて持っていかれるのは避ける(2026-09-25 コグレ判断)。
# 検索やAI検索の表示に使うクローラー(Googlebot, Bingbot, OAI-SearchBot, ChatGPT-User,
# PerplexityBot 等)は集客の入口なので止めない。
# 漫画ポチ(manga.netaful.jp)は通信量課金対策で調査系ボットも止めているが、
# GitHub Pages は通信量に課金されないので、その理由はここには当てはまらない。
AI_TRAINING_BOTS = [
    "GPTBot", "CCBot", "Google-Extended", "Applebot-Extended", "anthropic-ai",
    "ClaudeBot", "Bytespider", "meta-externalagent", "cohere-training-data-crawler",
    "Diffbot", "Omgilibot",
]


def generate_robots() -> str:
    lines = [f"User-agent: {bot}" for bot in AI_TRAINING_BOTS]
    lines += ["Disallow: /", "", "User-agent: *", "Allow: /", "",
              f"Sitemap: {CONFIG.get('site_url', '')}sitemap.xml", ""]
    return "\n".join(lines)


def generate_sitemap(items: list[dict], weeks: list[str], regulars: list[dict] | None = None) -> str:
    """lastmodは、商品ページはその商品のデータが変わった日(item_lastmod)、
    一覧ページ(トップ・チェーン別・週別・アーカイブ)はそこに載る商品の最大値。
    以前は全URLを生成日にしていたが、毎日変わる値はGoogleに無視される。"""
    site_url = CONFIG.get("site_url", "")

    def newest(group: list[dict]) -> str | None:
        days = [d for d in map(item_lastmod, group) if d]
        return max(days) if days else None

    entries: list[tuple[str, str | None]] = [
        (site_url, newest(items)), (site_url + "weeks/", newest(items)), (site_url + "chains/", newest(items)),
    ]
    if RANKING:
        entries.append((site_url + "ranking/", None))
    regulars = regulars or []
    for c in CHAINS:
        days = [d for d in [newest([it for it in items if it["chain"] == c["slug"]])]
                + [regular_lastmod(r) for r in regulars if r["chain"] == c["slug"]] if d]
        entries.append((f"{site_url}chains/{c['slug']}/", max(days) if days else None))
    for w in weeks:
        entries.append((f"{site_url}weeks/{w}/", newest([it for it in items if week_start(effective_date(it)) == w])))
    for it in items:
        entries.append((site_url + item_url(it), item_lastmod(it)))
    for r in regulars:
        entries.append((site_url + item_url(r), regular_lastmod(r)))
    body = "\n".join(
        f"<url><loc>{esc(u)}</loc>" + (f"<lastmod>{d}</lastmod>" if d else "") + "</url>"
        for u, d in entries
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{body}
</urlset>
"""


def main() -> int:
    items = load_all_products()
    regulars = load_all_regulars(items)
    DOCS.mkdir(parents=True, exist_ok=True)

    # アクセスランキング。0件なら欄もページもリンクも出さない(前回のページが残っていれば消す)
    ranking_entries, ranking_period = build_ranking(items)
    set_ranking(ranking_entries, ranking_period)
    if RANKING:
        (DOCS / "ranking").mkdir(parents=True, exist_ok=True)
        (DOCS / "ranking" / "index.html").write_text(render_ranking_page(), encoding="utf-8")
    elif (DOCS / "ranking").is_dir():
        shutil.rmtree(DOCS / "ranking")

    (DOCS / "index.html").write_text(render_top(items), encoding="utf-8")

    weeks = sorted({w for it in items if (w := week_start(effective_date(it)))})
    (DOCS / "weeks").mkdir(parents=True, exist_ok=True)
    (DOCS / "weeks" / "index.html").write_text(render_weeks_index(items), encoding="utf-8")
    for w in weeks:
        week_items = [it for it in items if week_start(effective_date(it)) == w]
        wdir = DOCS / "weeks" / w
        wdir.mkdir(parents=True, exist_ok=True)
        page = render_grid_page(
            f"{w} の週の新商品", f"{w}の週に発売された新商品一覧", week_items,
            CONFIG.get("site_url", "") + f"weeks/{w}/",
            ld_crumbs=week_breadcrumbs(w),
        )
        (wdir / "index.html").write_text(page, encoding="utf-8")

    # 商品削除(対象外カテゴリの掃除等)で商品が0件になった週は、既存のディレクトリが
    # 残ったままにならないよう削除する
    stale_weeks = 0
    if (DOCS / "weeks").is_dir():
        current_weeks = set(weeks)
        for wdir in (DOCS / "weeks").iterdir():
            if wdir.is_dir() and wdir.name not in current_weeks:
                shutil.rmtree(wdir)
                stale_weeks += 1

    (DOCS / "chains").mkdir(parents=True, exist_ok=True)
    (DOCS / "chains" / "index.html").write_text(render_chains_top(), encoding="utf-8")
    all_weeks = set(weeks)
    for c in CHAINS:
        cdir = DOCS / "chains" / c["slug"]
        cdir.mkdir(parents=True, exist_ok=True)
        chain_items = sorted(
            [it for it in items if it["chain"] == c["slug"]],
            key=lambda it: effective_date(it) or "", reverse=True,
        )
        canonical = CONFIG.get("site_url", "") + f"chains/{c['slug']}/"
        page = render_grid_page(
            chain_page_title(c["name"]), chain_page_description(c["name"], chain_items), chain_items,
            canonical, review_chain=c["slug"], heading=chain_page_heading(c["name"]),
            lead_html="\n".join(h for h in (chain_page_lead(chain_items),
                                            chain_page_summary(c["slug"], chain_items, weeks=all_weeks)) if h),
            crumbs=[("トップ", CONFIG.get("site_url", "")), (c["name"], canonical)],
            after_body=render_regular_section(c, [r for r in regulars if r["chain"] == c["slug"]]),
        )
        (cdir / "index.html").write_text(page, encoding="utf-8")

    (DOCS / "items").mkdir(parents=True, exist_ok=True)
    ctx = build_context(items)
    for it in items:
        (DOCS / item_url(it)).write_text(render_item_page(it, ctx), encoding="utf-8")
    for r in regulars:
        (DOCS / item_url(r)).write_text(render_regular_item_page(r), encoding="utf-8")

    # 商品削除で不要になった旧itemページ(オーファン)を掃除する(定番の商品ページは残す)
    valid_item_files = {(DOCS / item_url(it)).name for it in items} | {(DOCS / item_url(r)).name for r in regulars}
    stale_items = 0
    for f in (DOCS / "items").glob("*.html"):
        if f.name not in valid_item_files:
            f.unlink()
            stale_items += 1

    write_json_atomic(DOCS / "search-index.json", build_search_index(items, regulars), ensure_ascii=False)
    (DOCS / "sitemap.xml").write_text(generate_sitemap(items, weeks, regulars), encoding="utf-8")
    (DOCS / "robots.txt").write_text(generate_robots(), encoding="utf-8")
    (DOCS / "CNAME").write_text(
        CONFIG.get("site_url", "").replace("https://", "").strip("/") + "\n", encoding="utf-8"
    )
    (DOCS / ".nojekyll").write_text("", encoding="utf-8")

    print(
        f"generated: index.html, {len(weeks)} weeks, {len(CHAINS)} chain pages, "
        f"{len(items)} item pages, {len(regulars)} regular item pages, sitemap.xml, search-index.json"
        + (f" / removed {stale_items} stale item pages" if stale_items else "")
        + (f" / removed {stale_weeks} stale week dirs" if stale_weeks else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
