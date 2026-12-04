# -*- coding: utf-8 -*-
"""视频详情采集（纯 HTTP，不开浏览器）。

链路：
    cookie 取自 live 浏览器 → 用 signer(MediaCrawler 版) 算 a_bogus
    → curl_cffi 直连 /aweme/v1/web/aweme/detail/
    → 关键三件：x-tt-argus 头 + uifid/verifyFp/fp 同源 cookie + 正确签名器

用法：
    python app/collect/detail.py --aweme-id 7706847817700068642
    python app/collect/detail.py --input out/viral_xxx.jsonl --limit 10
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

API = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
COMMON = {
    "device_platform": "webapp",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
}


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
    """从 live 浏览器取 cookie + uifid + s_v_web_id（必须同源）"""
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
        "count": len(cks),
    }


def fetch_detail(aweme_id, sess, timeout=30):
    """返回 (ok, data_or_error)"""
    params = dict(COMMON)
    params.update({
        "aweme_id": str(aweme_id),
        "uifid": sess["uifid"],
        "verifyFp": sess["s_v_web_id"],
        "fp": sess["s_v_web_id"],
    })
    qs = urlencode(params)
    sig = sign(qs, UA_DEFAULT, kind="detail")
    if not sig:
        return False, "签名失败"
    url = API + "?" + qs + "&a_bogus=" + sig

    import net
    j, err = net.get_json(url, sess["cookie"],
                          referer=f"https://www.douyin.com/video/{aweme_id}",
                          timeout=timeout)
    if not j:
        return False, err
    d = j.get("aweme_detail") or {}
    if not d:
        return False, f"无 aweme_detail（status_code={j.get('status_code')}）"
    return True, d


PROFILE_API = "https://www.douyin.com/aweme/v1/web/user/profile/other/"
POST_API = "https://www.douyin.com/aweme/v1/web/aweme/post/"


def fetch_profile(sec_uid, sess, timeout=30):
    """博主资料：昵称/抖音号/粉丝/获赞/作品数/收藏/简介"""
    from urllib.parse import urlencode
    import net
    params = dict(COMMON)
    params.update({
        "sec_user_id": sec_uid,
        "publish_video_strategy_type": "2",
        "uifid": sess["uifid"],
        "verifyFp": sess["s_v_web_id"],
        "fp": sess["s_v_web_id"],
    })
    qs = urlencode(params)
    sig = sign(qs, UA_DEFAULT, kind="detail")
    if not sig:
        return False, "签名失败"
    j, err = net.get_json(PROFILE_API + "?" + qs + "&a_bogus=" + sig, sess["cookie"],
                          referer="https://www.douyin.com/", timeout=timeout)
    if not j:
        return False, err
    u = j.get("user") or {}
    if not u:
        return False, f"无 user 字段（status_code={j.get('status_code')}）"
    return True, {
        "sec_uid": sec_uid,
        "nickname": u.get("nickname") or "",
        "unique_id": u.get("unique_id") or "",
        "signature": (u.get("signature") or "").strip(),
        "follower_count": num(u.get("follower_count")),
        "following_count": num(u.get("following_count")),
        "total_favorited": num(u.get("total_favorited")),
        "aweme_count": num(u.get("aweme_count")),
        "favoriting_count": num(u.get("favoriting_count")),
        "avatar": ((u.get("avatar_larger") or {}).get("url_list") or [""])[0],
        "source_url": f"https://www.douyin.com/user/{sec_uid}",
        "fetched_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def fetch_works(sec_uid, sess, count=18, cursor=0, timeout=30):
    """博主作品列表（一页），返回 [{aweme_id,title,like,comment,collect,share,duration_sec,url}]"""
    from urllib.parse import urlencode
    import net
    params = dict(COMMON)
    params.update({
        "sec_user_id": sec_uid, "max_cursor": str(cursor), "count": str(count),
        "locate_query": "false", "show_live_replay_strategy": "1",
        "uifid": sess["uifid"], "verifyFp": sess["s_v_web_id"], "fp": sess["s_v_web_id"],
    })
    qs = urlencode(params)
    sig = sign(qs, UA_DEFAULT, kind="detail")
    if not sig:
        return False, "签名失败"
    j, err = net.get_json(POST_API + "?" + qs + "&a_bogus=" + sig, sess["cookie"],
                          referer=f"https://www.douyin.com/user/{sec_uid}", timeout=timeout)
    if not j:
        return False, err
    out = []
    for a in (j.get("aweme_list") or []):
        st = a.get("statistics") or {}
        v = a.get("video") or {}
        cover = ((v.get("cover") or {}).get("url_list") or [""])[0]
        out.append({
            "aweme_id": str(a.get("aweme_id") or ""),
            "title": (a.get("desc") or "").strip(),
            "like": num(st.get("digg_count")),
            "comment": num(st.get("comment_count")),
            "collect": num(st.get("collect_count")),
            "share": num(st.get("share_count")),
            "play": num(st.get("play_count")) or None,
            "duration_sec": round((num(v.get("duration")) or 0) / 1000, 1),
            "create_time": num(a.get("create_time")),
            "publish_time": iso(a.get("create_time")),
            "cover": cover,
            "url": f"https://www.douyin.com/video/{a.get('aweme_id')}",
        })
    return True, {"items": out, "has_more": bool(j.get("has_more")),
                  "cursor": j.get("max_cursor") or 0}


def fetch_all_works(sec_uid, sess, limit=60, page=35, max_pages=200, min_delay=0.6):
    """翻页抓博主作品，直到 limit 或无更多。返回 {items, total, has_more}"""
    import random as _r
    import time as _t
    out, cursor, seen = [], 0, set()
    pages = 0
    has_more = True
    while has_more and len(out) < limit and pages < max_pages:
        ok, res = fetch_works(sec_uid, sess, count=page, cursor=cursor)
        pages += 1
        if not ok:
            break
        items = res.get("items") or []
        for it in items:
            aid = it.get("aweme_id")
            if aid and aid not in seen:
                seen.add(aid)
                out.append(it)
        has_more = bool(res.get("has_more"))
        nxt = res.get("cursor") or 0
        if not nxt or nxt == cursor:
            break
        cursor = nxt
        if len(out) < limit:
            _t.sleep(min_delay + _r.uniform(0, 0.4))
    return {"items": out[:limit], "total": len(out[:limit]),
            "pages": pages, "has_more": has_more}


def normalize(d):
    st = d.get("statistics") or {}
    au = d.get("author") or {}
    v = d.get("video") or {}
    mus = d.get("music") or {}
    play = (v.get("play_addr") or {}).get("url_list") or []
    cover = (v.get("cover") or {}).get("url_list") or []
    origin = (v.get("origin_cover") or {}).get("url_list") or []
    music_urls = (mus.get("play_url") or {}).get("url_list") or []
    tags = [t.get("hashtag_name") for t in (d.get("text_extra") or []) if t.get("hashtag_name")]
    return {
        "aweme_id": str(d.get("aweme_id") or ""),
        "desc": (d.get("desc") or "").strip(),
        "create_time": num(d.get("create_time")),
        "publish_time": iso(d.get("create_time")),
        "duration_ms": num(v.get("duration")),
        "duration_sec": round((num(v.get("duration")) or 0) / 1000, 1),
        "width": num(v.get("width")),
        "height": num(v.get("height")),
        "ratio": v.get("ratio"),
        "play": num(st.get("play_count")) or None,
        "like": num(st.get("digg_count")),
        "comment": num(st.get("comment_count")),
        "collect": num(st.get("collect_count")),
        "share": num(st.get("share_count")),
        "author_name": au.get("nickname"),
        "author_sec_uid": au.get("sec_uid"),
        "author_fans": num(au.get("follower_count")),
        "music_title": mus.get("title"),
        "music_url": music_urls[0] if music_urls else "",
        "hashtags": tags,
        "video_url": f"https://www.douyin.com/video/{d.get('aweme_id')}",
        "download_urls": play,
        "cover_urls": cover or origin,
        "fetched_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aweme-id", default="")
    ap.add_argument("--input", default="", help="jsonl，取其中的 aweme_id 字段")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-delay", type=float, default=2.0)
    ap.add_argument("--max-delay", type=float, default=4.0)
    a = ap.parse_args()

    if a.aweme_id:
        ids = [a.aweme_id]
    elif a.input:
        ids = []
        seen = set()
        for line in open(a.input, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            try:
                aid = str(json.loads(line).get("aweme_id") or "")
            except Exception:
                continue
            if aid and aid not in seen:
                seen.add(aid)
                ids.append(aid)
        if a.limit:
            ids = ids[:a.limit]
    else:
        print("需要 --aweme-id 或 --input")
        return 2

    print(f"待采集 {len(ids)} 个视频详情", flush=True)
    sess = get_session()
    print(f"会话: {sess['count']} cookie | uifid {len(sess['uifid'])} 字符 | "
          f"s_v_web_id {sess['s_v_web_id'][:18]}…", flush=True)

    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(a.out, f"detail_{ts}.jsonl")

    ok_n = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for i, aid in enumerate(ids, 1):
            ok, res = fetch_detail(aid, sess)
            if not ok:
                print(f"[{i}/{len(ids)}] {aid}  ❌ {res}", flush=True)
                time.sleep(random.uniform(a.min_delay, a.max_delay))
                continue
            row = normalize(res)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            ok_n += 1
            print(f"[{i}/{len(ids)}] {aid}  ✅ 赞{row['like']} 评{row['comment']} "
                  f"藏{row['collect']} 转{row['share']} | 下载地址 {len(row['download_urls'])} 个 "
                  f"| {row['duration_sec']}s", flush=True)
            time.sleep(random.uniform(a.min_delay, a.max_delay))

    print("\n" + "=" * 60)
    print(f"成功 {ok_n} / {len(ids)}")
    print(f"输出: {out_path}")
    print("=" * 60)
    return 0 if ok_n else 3


if __name__ == "__main__":
    sys.exit(main())
