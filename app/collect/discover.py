# -*- coding: utf-8 -*-
"""发现类数据采集：热搜榜 + 推荐流（纯 HTTP，无需开页面）。

用法：
    python app/collect/discover.py --hot                     # 热搜榜（约 49 条）
    python app/collect/discover.py --feed --count 30         # 推荐流攒 30 条
    python app/collect/discover.py --hot --feed --count 12   # 两个都抓

接口：
    热搜  /aweme/v1/web/hot/search/list/
    推荐  /aweme/v1/web/tab/feed/     （refresh_index 递增，每次约 6 条）
"""
import os
import sys
import json
import time
import random
import datetime
import argparse
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from signer import sign, UA_DEFAULT

BASE = "https://www.douyin.com"
COMMON = {"device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web"}


def num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except Exception:
        return None


def iso(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def get_session():
    import ego
    from patchright.sync_api import sync_playwright
    with sync_playwright() as p:
        b, ctx, page = ego.connect(p)
        cks = ctx.cookies("https://www.douyin.com")
    kv = {c["name"]: c["value"] for c in cks}
    return {
        "cookie": "; ".join(f"{c['name']}={c['value']}" for c in cks),
        "uifid": kv.get("UIFID") or kv.get("UIFID_TEMP", ""),
        "s_v_web_id": kv.get("s_v_web_id", ""),
        "n": len(cks),
    }


def call(path, params, sess, timeout=30):
    """返回 (json, err)"""
    import net
    p = dict(COMMON)
    p.update(params)
    qs = urlencode(p)
    sig = sign(qs, UA_DEFAULT, kind="detail")
    if not sig:
        return None, "签名失败"
    url = f"{BASE}{path}?{qs}&a_bogus={sig}"
    return net.get_json(url, sess["cookie"], referer="https://www.douyin.com/",
                        timeout=timeout)


# ------------------------------------------------------------------ 热搜

def fetch_hot(sess):
    j, err = call("/aweme/v1/web/hot/search/list/",
                  {"detail_list": "1", "source": "6", "board_type": "0",
                   "board_sub_type": ""}, sess)
    if not j:
        return [], err
    data = j.get("data") or {}
    words = data.get("word_list") or data.get("trending_list") or []
    out = []
    for i, w in enumerate(words, 1):
        out.append({
            "rank": i,
            "word": w.get("word") or w.get("sentence") or "",
            "hot_value": num(w.get("hot_value")),
            "label": w.get("label"),
            "position": num(w.get("position")),
            "max_rank": num(w.get("max_rank")),
            "event_time": num(w.get("event_time")),
            "event_time_iso": iso(w.get("event_time")),
            "group_id": str(w.get("group_id") or ""),
            "discuss_video_count": num(w.get("discuss_video_count")),
            "article_detail_count": num(w.get("article_detail_count")),
            "display_style": w.get("display_style"),
            "snapshot_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        })
    return out, ""


# ------------------------------------------------------------------ 推荐流

def normalize_feed(a, refresh_index):
    st = a.get("statistics") or {}
    au = a.get("author") or {}
    v = a.get("video") or {}
    play = (v.get("play_addr") or {}).get("url_list") or []
    cover = (v.get("cover") or {}).get("url_list") or []
    return {
        "aweme_id": str(a.get("aweme_id") or ""),
        "desc": (a.get("desc") or "").strip(),
        "create_time": num(a.get("create_time")),
        "publish_time": iso(a.get("create_time")),
        "duration_ms": num(v.get("duration")),
        "like": num(st.get("digg_count")),
        "comment": num(st.get("comment_count")),
        "collect": num(st.get("collect_count")),
        "share": num(st.get("share_count")),
        "play": num(st.get("play_count")) or None,
        "author_name": au.get("nickname"),
        "author_sec_uid": au.get("sec_uid"),
        "author_fans": num(au.get("follower_count")),
        "video_url": f"https://www.douyin.com/video/{a.get('aweme_id')}",
        "download_urls": play,
        "cover_urls": cover,
        "refresh_index": refresh_index,
        "snapshot_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def fetch_feed(sess, want=20, max_rounds=12, min_delay=2.5, max_delay=4.5):
    seen, out = set(), []
    err = ""
    idx = 1
    stable = 0
    for r in range(max_rounds):
        if len(out) >= want:
            break
        j, err = call("/aweme/v1/web/tab/feed/",
                      {"count": "10", "refresh_index": str(idx), "video_type": "0"}, sess)
        if not j:
            break
        lst = j.get("aweme_list") or []
        if not lst:
            break
        added = 0
        for a in lst:
            aid = str(a.get("aweme_id") or "")
            if not aid or aid in seen:
                continue
            seen.add(aid)
            out.append(normalize_feed(a, idx))
            added += 1
        print(f"  第 {idx} 轮: 返回 {len(lst)} 条, 新增 {added}, 累计 {len(out)}", flush=True)
        idx += 1
        # 连续 2 轮没有新增才停（单轮重复可能是刷新抖动）
        if added == 0:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
        time.sleep(random.uniform(min_delay, max_delay))
    return out[:want], err


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hot", action="store_true", help="抓热搜榜")
    ap.add_argument("--feed", action="store_true", help="抓推荐流")
    ap.add_argument("--count", type=int, default=20, help="推荐流目标条数")
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-delay", type=float, default=2.5)
    ap.add_argument("--max-delay", type=float, default=4.5)
    a = ap.parse_args()

    if not (a.hot or a.feed):
        ap.print_help()
        return 2

    sess = get_session()
    print(f"会话: {sess['n']} cookie | uifid {len(sess['uifid'])} 字符\n", flush=True)

    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if a.hot:
        print("=== 热搜榜 ===", flush=True)
        rows, err = fetch_hot(sess)
        if rows:
            p = os.path.join(a.out, f"hot_{ts}.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"  {len(rows)} 条 → {p}\n", flush=True)
            for r in rows[:10]:
                print(f"  {r['rank']:>2}. {r['hot_value']:>10}  {r['word'][:26]}")
            print(flush=True)
        else:
            print(f"  失败: {err}\n", flush=True)
        time.sleep(random.uniform(a.min_delay, a.max_delay))

    if a.feed:
        print("=== 推荐流 ===", flush=True)
        rows, err = fetch_feed(sess, want=a.count,
                               min_delay=a.min_delay, max_delay=a.max_delay)
        if rows:
            p = os.path.join(a.out, f"feed_{ts}.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"  {len(rows)} 条 → {p}", flush=True)
            print(flush=True)
            for i, r in enumerate(rows, 1):
                print(f"  {i:>2}. 赞{str(r['like']):>8} | {r['desc'][:38]}")
        else:
            print(f"  失败: {err}", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
