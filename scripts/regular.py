#!/usr/bin/env python3
"""定番商品の記録(2026-12-29から。ローソン・ファミリーマート。セブンイレブンは2027-01-01から試運転)。

新商品のアーカイブ(data/products/)とは別に、公式の「カテゴリ別の商品一覧」に今載っている商品を、
事実だけ(名前・価格・カロリー・販売地域・注記)で data/regular/{chain}/{product_id}.json に記録する。
目的は、定番商品の価格・カロリーの変遷と、一覧から消えた日を残すこと。
カフェポチ・回転寿司ポチ・ファミレスポチの定番と同じ考え方で、コンビニポチの形に合わせている。

- **新商品の記録は変えない。** data/products/ は今までどおり上書きせず、終了も追わない。
  新商品として記録済みの商品(同じ product_id)は定番として作らない(商品ページは新商品のものが正)。
  定番として記録した後で新商品としても記録された商品は、表示では新商品のページを優先する(generate_site.py)。
- **説明文・画像は持たない。詳細ページは取らない。** 一覧ページに載っている事実だけ。アレルゲンは一覧に無いので持たない。
- **取り方**: config の regular_categories の各カテゴリ(1ページずつ・ページ送りなし)を、
  1回の巡回で regular_pages_per_run 本まで順番に取る(続きの位置は data/regular_state.json)。
  間隔は regular_request_interval_seconds 以上(新商品の巡回より長め)。403・429・チャレンジ画面は
  BlockedError として、その社の定番の取得をその場でやめる(迂回しない)。取得・解析に失敗したら
  その回の定番の取得をやめ、続きの位置は進めない(翌日取り直す)。
- **作る件数の上限**: 1回の巡回で新しく作る定番は regular_max_new_per_run(20)から、その回の新商品の
  新規件数を引いた分まで。残りは、そのカテゴリを次に取る回に回す(初回導入で数百件を一度に作らない)。
- **終了の判定**: 定番が最後に一覧で見えた日より後に、**すべてのカテゴリが2回ずつ正常に取れた**のに一度も
  見えなければ、一覧から消えたとして status=ended にする(並びのずれ・カテゴリの移動で誤って終了にしない)。
  件数が前回の半分未満に急減したカテゴリは、3回続くまで「正常に取れた」に数えない(構造変更の疑い)。
  1回で終了になる件数が regular_end_max_per_run を超えたら、判定の崩れを疑ってその回は終了にしない。
  終了した定番がまた一覧に出たら販売中に戻し、relaunched_at に日付を残す。
- **record_regular を false にすると**、新しい定番は作らない(記録済みの追跡は続く。記録が1件も無ければ取りにも行かない)。
- **セブンイレブン(試運転)**: 確認済みの8サブカテゴリだけを、火曜日を避けて1日1サブカテゴリ取る
  (regular_skip_weekdays)。新商品の巡回でブロック・一覧失敗があった日は休む
  (regular_skip_on_new_product_failure)。定番の取得で403・429・チャレンジが出たら
  regular_state.json に suspended を残して自動停止し、再開は suspended を消す操作
  (マサト確認後)までしない(regular_suspend_on_block)。同じ商品コードの地域違いは
  variants に残す。対象カテゴリが一部だけの間は終了判定をしない(regular_no_ended)。
  作る上限は1サブカテゴリ分まで広げる(regular_max_new_per_run_by_chain)。
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import parsers  # noqa: E402
from fetch import BlockedError  # noqa: E402
from jsonio import read_json, write_json_atomic  # noqa: E402

CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DATA = ROOT / "data"
PRODUCTS = DATA / "products"
REGULAR = DATA / "regular"
STATE_PATH = DATA / "regular_state.json"
JST = datetime.timezone(datetime.timedelta(hours=9))

KIND = "定番"
PARSERS = {
    "lawson": parsers.parse_lawson_category,
    "familymart": parsers.parse_familymart_category,
    "seven": parsers.parse_seven_category,
}
LOW_RATIO = 0.5        # 前回の件数のこの割合を下回ったら急減とみなす
LOW_MIN_PREV = 4       # 前回がこの件数未満のカテゴリは急減を見ない(小さいカテゴリの自然な増減)
LOW_ACCEPT_TIMES = 3   # 急減がこの回数続いたら受け入れる(本当に減った)
OK_DATES_KEEP = 3


def enabled_chains() -> list[str]:
    return [c for c in CONFIG.get("regular_chains", []) if c in PARSERS]


def record_enabled() -> bool:
    return bool(CONFIG.get("record_regular", True))


def categories(chain: str) -> list[dict]:
    return list((CONFIG.get("regular_categories") or {}).get(chain) or [])


def base_url(chain: str) -> str:
    for c in CONFIG.get("chains", []):
        if c["slug"] == chain:
            return c["base_url"].rstrip("/")
    raise KeyError(chain)


def regular_path(chain: str, pid: str) -> Path:
    return REGULAR / chain / f"{pid}.json"


def load_regular(chain: str, pid: str) -> dict | None:
    # 壊れていれば BrokenJSONError で止める(黙って作り直すと記録開始日が今日に戻る)
    return read_json(regular_path(chain, pid), None)


def save_regular(chain: str, rec: dict) -> None:
    write_json_atomic(regular_path(chain, rec["product_id"]), rec, ensure_ascii=False, indent=1)


def load_chain_regulars(chain: str) -> list[dict]:
    d = REGULAR / chain
    if not d.is_dir():
        return []
    return [read_json(f) for f in sorted(d.glob("*.json"))]


def in_archive(chain: str, pid: str) -> bool:
    """新商品として記録済みか(data/products/ にあるか)。"""
    return (PRODUCTS / chain / f"{pid}.json").is_file()


def load_state() -> dict:
    return read_json(STATE_PATH, {})


def save_state(state: dict) -> None:
    write_json_atomic(STATE_PATH, state, ensure_ascii=False, indent=1, sort_keys=True)


def to_entry(chain: str, item: dict, cat: dict) -> dict:
    """パーサの1件を、記録に使う形にそろえる。"""
    excl, incl = parsers.parse_price_pair(item.get("price_text") or "")
    url = item.get("detail_url") or ""
    if url.startswith("/"):
        url = base_url(chain) + url
    variants = None
    if item.get("variants"):
        variants = []
        for v in item["variants"]:
            vexcl, vincl = parsers.parse_price_pair(v.get("price_text") or "")
            vurl = v.get("detail_url") or ""
            if vurl.startswith("/"):
                vurl = base_url(chain) + vurl
            variants.append({
                "name": v.get("name"),
                "price_text": v.get("price_text") or None,
                "price_excl_tax": vexcl,
                "price_incl_tax": vincl,
                "regions": list(v.get("regions") or []) or None,
                "region_text": v.get("region_text") or None,
                "official_url": vurl or None,
            })
    return {
        "pid": item["product_id"],
        "name": item["name"],
        "category": cat["label"],
        "category_slug": cat["slug"],
        "section": item.get("section") or None,
        "price_text": item.get("price_text") or None,
        "price_excl_tax": excl,
        "price_incl_tax": incl,
        "kcal": item.get("kcal"),
        "kcal_text": item.get("kcal_text") or None,
        "notes": list(item.get("notes") or []),
        "regions": list(item.get("regions") or []) or None,
        "region_text": item.get("area_text") or None,
        "region_prefix": item.get("region_prefix") or None,
        "area_cap": item.get("cap") or None,
        "official_url": url or None,
        "variants": variants,
        "list_url": base_url(chain) + cat["path"],
    }


# 一覧の項目から記録に写すフィールド(変わったら記録を更新する。価格は price_history も残す)
COPY_FIELDS = ("name", "section", "price_text", "price_excl_tax", "price_incl_tax", "kcal", "kcal_text",
               "notes", "regions", "region_text", "region_prefix", "area_cap", "official_url", "variants")


def build_record(chain: str, e: dict, now: str, today: str) -> dict:
    rec = {"chain": chain, "product_id": e["pid"], "kind": KIND,
           "category": e["category"], "category_slug": e["category_slug"], "list_url": e["list_url"]}
    for k in COPY_FIELDS:
        if k == "variants" and e.get(k) is None:
            continue  # 地域variantsの無い社(ローソン・ファミマ)の記録は今までどおり
        rec[k] = e[k]
    rec.update({
        "first_seen_at": now,
        "last_seen_at": today,
        "status": "on_sale",
        "ended_observed_at": None,
        "price_history": [{"date": today, "price_excl_tax": e["price_excl_tax"],
                           "price_incl_tax": e["price_incl_tax"]}],
        "image": None,  # 公式の画像は保存しない(新商品と同じ。将来のAI生成画像用の予約)
    })
    return rec


def update_record(rec: dict, e: dict, today: str) -> None:
    """記録済みの定番に、その回の一覧の内容を反映する。カテゴリ(最初に見たカテゴリ)は変えない。"""
    if rec.get("status") != "on_sale":
        rec["status"] = "on_sale"
        rec["ended_observed_at"] = None
        rec.setdefault("relaunched_at", []).append(today)
    price_changed = (rec.get("price_incl_tax"), rec.get("price_excl_tax")) != (e["price_incl_tax"], e["price_excl_tax"])
    for k in COPY_FIELDS:
        if k == "variants" and e.get(k) is None:
            continue
        rec[k] = e[k]
    if price_changed and (e["price_incl_tax"] is not None or e["price_excl_tax"] is not None):
        hist = rec.setdefault("price_history", [])
        if hist and hist[-1].get("date") == today:
            hist[-1] = {"date": today, "price_excl_tax": e["price_excl_tax"], "price_incl_tax": e["price_incl_tax"]}
        else:
            hist.append({"date": today, "price_excl_tax": e["price_excl_tax"], "price_incl_tax": e["price_incl_tax"]})
    rec["last_seen_at"] = today  # 日付だけ(同じ日に何度実行しても差分が増えない)


def _count(st: dict, key: str, n: int = 1) -> None:
    st[key] = st.get(key, 0) + n


def fetch_categories(chain: str, getter, cs: dict, today: str, st: dict) -> dict[str, dict]:
    """その回に取るカテゴリを順に取り、{product_id: 項目} を返す。cs(その社の状態)の
    続きの位置と、カテゴリごとの「正常に取れた日」を更新する。"""
    cats = categories(chain)
    parse = PARSERS[chain]
    per = int((CONFIG.get("regular_pages_per_run") or {}).get(chain, 0))
    n = min(per, len(cats))
    pos = int(cs.get("next") or 0) % len(cats) if cats else 0
    cat_state = cs.setdefault("cats", {})
    seen: dict[str, dict] = {}
    done = 0
    for k in range(n):
        cat = cats[(pos + k) % len(cats)]
        slug = cat["slug"]
        url = base_url(chain) + cat["path"]
        try:
            html = getter(chain, url)
        except BlockedError as ex:
            st["blocked"] = True
            st["regular_blocked"] = True
            st["regular_blocked_reason"] = str(ex)
            print(f"[blocked] {chain} 定番の一覧 {slug}: {ex}(この社の定番の取得をやめる)", file=sys.stderr)
            break
        except Exception as ex:  # noqa: BLE001
            _count(st, "regular_requests")
            st.setdefault("regular_failed", f"fetch {slug}: {ex}")
            print(f"[warn] {chain} 定番の一覧 {slug} 取得失敗: {ex}(続きは翌日)", file=sys.stderr)
            break
        _count(st, "regular_requests")
        items = parse(html)
        if items is None:
            st.setdefault("regular_failed", f"structure {slug}")
            print(f"[warn] {chain} 定番の一覧 {slug}: 商品一覧の枠が無い(構造変更の疑い。続きは翌日)", file=sys.stderr)
            break
        cur = cat_state.setdefault(slug, {})
        prev = int(cur.get("count") or 0)
        ok = True
        if prev >= LOW_MIN_PREV and len(items) < prev * LOW_RATIO:
            low = int(cur.get("low_times") or 0)
            if cur.get("low_date") != today:
                low += 1
            cur["low_times"], cur["low_date"] = low, today
            if low < LOW_ACCEPT_TIMES:
                ok = False
                _count(st, "regular_low")
                print(f"[WARNING] {chain} 定番の一覧 {slug}: {len(items)}件(前回{prev}件)に急減。"
                      f"{low}回目なので、正常に取れた回に数えない", file=sys.stderr)
        if ok:
            cur.pop("low_times", None)
            cur.pop("low_date", None)
            cur["count"] = len(items)
            dates = [d for d in (cur.get("ok_dates") or []) if d != today] + [today]
            cur["ok_dates"] = dates[-OK_DATES_KEEP:]
        for it in items:
            seen.setdefault(it["product_id"], to_entry(chain, it, cat))
        done += 1
    if cats:
        cs["next"] = (pos + done) % len(cats)
    return seen


def record_seen(chain: str, seen: dict[str, dict], pending: dict, now: str, today: str, st: dict) -> None:
    cap_by_chain = (CONFIG.get("regular_max_new_per_run_by_chain") or {}).get(chain)
    if cap_by_chain is not None:
        cap = max(0, int(cap_by_chain))
    else:
        cap = max(0, int(CONFIG.get("regular_max_new_per_run", 20)) - int(st.get("new_products") or 0))
    made = 0
    chain_pending = pending.get(chain) or {}
    for pid, e in seen.items():
        rec = load_regular(chain, pid)
        if rec is None:
            if not record_enabled():
                continue
            if in_archive(chain, pid):
                _count(st, "regular_in_archive")  # 新商品として記録済み(そちらが正)
                continue
            if pid in chain_pending:
                continue  # 新商品の詳細の取得待ち。新商品として記録されるのを待つ
            if made >= cap:
                _count(st, "regular_deferred")
                continue
            rec = build_record(chain, e, now, today)
            made += 1
            _count(st, "regular_created")
        else:
            update_record(rec, e, today)
            _count(st, "regular_seen")
        save_regular(chain, rec)
    if st.get("regular_deferred"):
        print(f"[info] {chain}: 新しい定番のうち{st['regular_deferred']}件は上限({cap}件)を超えたので次の回に回す",
              file=sys.stderr)


def apply_ended(chain: str, cs: dict, today: str, st: dict) -> None:
    """最後に見えた日より後に、全カテゴリが2回ずつ正常に取れたのに見えなかった定番を終了にする。"""
    slugs = [c["slug"] for c in categories(chain)]
    if not slugs:
        return
    cat_state = cs.get("cats") or {}

    def gone(last_seen: str) -> bool:
        return all(sum(1 for d in (cat_state.get(s) or {}).get("ok_dates") or [] if d > last_seen) >= 2
                   for s in slugs)

    due = [r for r in load_chain_regulars(chain)
           if r.get("status") == "on_sale" and gone(str(r.get("last_seen_at") or ""))]
    limit = int(CONFIG.get("regular_end_max_per_run", 30))
    if len(due) > limit:
        st["regular_end_held"] = len(due)
        print(f"[WARNING] {chain}: 定番{len(due)}件が一度に一覧から消えた(上限{limit}件)。"
              "判定の崩れの疑いがあるので、この回は終了にしない", file=sys.stderr)
        return
    for r in due:
        r["status"] = "ended"
        r["ended_observed_at"] = today
        save_regular(chain, r)
        _count(st, "regular_ended")


def crawl_regular(chain: str, pending: dict, stats: dict, getter, today: str | None = None,
                  now: str | None = None) -> None:
    """1社の定番の巡回。新商品の巡回の後に呼ぶ(同じ回の新規件数を上限から引くため)。"""
    if chain not in enabled_chains() or not categories(chain):
        return
    st = stats.setdefault(chain, {})
    now_dt = datetime.datetime.now(JST)
    today = today or now_dt.date().isoformat()
    now = now or (now_dt.isoformat(timespec="seconds") if today == now_dt.date().isoformat()
                  else f"{today}T07:00:00+09:00")
    state = load_state()
    cs = state.setdefault(chain, {})
    if cs.get("suspended"):
        # ブロックで自動停止中。再開はマサト確認後に regular_state.json の suspended を消してから
        st["regular_suspended"] = cs["suspended"]
        print(f"[info] {chain} 定番は自動停止中({cs['suspended']})。再開は確認後", file=sys.stderr)
        return
    if st.get("blocked"):
        return  # 新商品の巡回でブロックされた社には行かない
    if chain in (CONFIG.get("regular_skip_on_new_product_failure") or []) and st.get("list_failed"):
        st["regular_skipped"] = "new_product_list_failed"
        print(f"[info] {chain} 新商品の一覧取得に失敗した日は定番を休む", file=sys.stderr)
        return
    skip_weekdays = (CONFIG.get("regular_skip_weekdays") or {}).get(chain) or []
    if datetime.date.fromisoformat(today).weekday() in [int(d) for d in skip_weekdays]:
        st["regular_skipped"] = "weekday"
        print(f"[info] {chain} 定番はこの曜日は休む({today})", file=sys.stderr)
        return
    if not record_enabled() and not load_chain_regulars(chain):
        return
    seen = fetch_categories(chain, getter, cs, today, st)
    if st.get("regular_blocked"):
        if chain in (CONFIG.get("regular_suspend_on_block") or []):
            cs["suspended"] = {"date": today, "reason": st.get("regular_blocked_reason") or "blocked"}
            save_state(state)
            st["regular_suspended"] = cs["suspended"]
            print(f"[WARNING] {chain} 定番を自動停止した。再開はマサト確認後", file=sys.stderr)
        return  # ブロックされた回は何も記録しない(続きの位置も進めない)
    record_seen(chain, seen, pending, now, today, st)
    if chain not in (CONFIG.get("regular_no_ended") or []):
        apply_ended(chain, cs, today, st)
    save_state(state)
