# -*- coding: utf-8 -*-
"""博主主页采集：进主页 → 等首屏 → 滚到底一次 → 收工。

设计依据（实测）：
  - 首屏自动加载 55 条，滚到底一次再涨 35 条，合计约 90 条
  - 作品列表接口 aweme_list[] 每条自带 statistics（赞/评/藏/转），不用进视频详情页
  - 作品总数来自 user/profile/other 的 aweme_count

用法：
  python app/collect/author.py --input out/viral_复仇者联盟_xxx.jsonl --limit 10
  python app/collect/author.py --sec-uid MS4wLjABAAAA...
"""
import os
import re
import sys
import json
import time
import random
import datetime
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import ego

API_PROFILE = "/aweme/v1/web/user/profile/other"
API_POST = "/aweme/v1/web/aweme/post"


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


def detect_block(page):
    try:
        title = page.title() or ""
    except Exception:
        title = ""
    if "验证码" in title or "verify" in (page.url or "").lower():
        return "captcha", title[:40]
    try:
        txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        txt = ""
    for w in ("操作过于频繁", "请完成下列验证", "拖动滑块", "访问频繁"):
        if w in txt:
            return "risk_control", w
    return "", ""


def crawl_author(page, sec_uid, scroll_rounds=1, max_rounds=60):
    """返回 dict: profile + works + meta
    scroll_rounds=1   只滚一次（快速模式）
    scroll_rounds=-1  一直翻到 has_more=false（全量模式）"""
    prof, works = {}, {}
    state = {"profile": 0, "post": 0, "has_more": None}

    def on_resp(resp):
        try:
            if resp.status != 200:
                return
            u = resp.url
            if API_PROFILE in u:
                state["profile"] += 1
                j = resp.json()
                usr = j.get("user") or {}
                if usr:
                    prof.update({
                        "nickname": usr.get("nickname"),
                        "signature": usr.get("signature"),
                        "follower_count": num(usr.get("follower_count")),
                        "following_count": num(usr.get("following_count")),
                        "total_favorited": num(usr.get("total_favorited")),
                        "aweme_count": num(usr.get("aweme_count")),
                        "unique_id": usr.get("unique_id"),
                        "sec_uid": sec_uid,
                    })
            elif API_POST in u:
                state["post"] += 1
                j = resp.json()
                if "has_more" in j:
                    state["has_more"] = j.get("has_more")
                for it in (j.get("aweme_list") or []):
                    aid = str(it.get("aweme_id") or "")
                    if not aid or aid in works:
                        continue
                    st = it.get("statistics") or {}
                    works[aid] = {
                        "aweme_id": aid,
                        "author_sec_uid": sec_uid,
                        "desc": (it.get("desc") or "").strip().replace("\n", " ")[:200],
                        "create_time": num(it.get("create_time")),
                        "publish_time": iso(it.get("create_time")),
                        "duration_ms": num((it.get("video") or {}).get("duration")),
                        "like": num(st.get("digg_count")),
                        "comment": num(st.get("comment_count")),
                        "collect": num(st.get("collect_count")),
                        "share": num(st.get("share_count")),
                        "play": num(st.get("play_count")) or None,
                        "video_url": f"https://www.douyin.com/video/{aid}",
                    }
        except Exception:
            pass

    page.on("response", on_resp)
    t0 = time.time()
    page.goto(f"https://www.douyin.com/user/{sec_uid}",
              wait_until="domcontentloaded", timeout=60000)

    # 等首屏把 profile 和第一批作品拉回来
    for _ in range(24):
        if prof and works:
            break
        page.wait_for_timeout(500)
    page.wait_for_timeout(random.randint(1500, 2500))

    def scroll_bottom():
        page.evaluate("""() => {
            const el = document.querySelector('.parent-route-container') ||
                       [...document.querySelectorAll('*')]
                         .filter(e => e.scrollHeight - e.clientHeight > 300 && e.clientHeight > 200)
                         .sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight))[0];
            if (el) el.scrollTop = el.scrollHeight;
            window.scrollTo(0, document.body.scrollHeight);
        }""")

    rounds = 1 if scroll_rounds >= 0 else max_rounds
    stable = 0
    for i in range(rounds):
        before = len(works)
        scroll_bottom()
        # 等新作品进来：数据一到就走，最多等 4 秒
        waited = 0
        while waited < 4000:
            page.wait_for_timeout(250)
            waited += 250
            if len(works) > before:
                break
        gained = len(works) - before
        if scroll_rounds < 0 and state["has_more"] == 0:
            break
        if gained == 0:
            stable += 1
            if scroll_rounds < 0 and stable >= 3:
                break
        else:
            stable = 0
        page.wait_for_timeout(random.randint(600, 1400))

    page.remove_listener("response", on_resp)
    return {
        "profile": prof,
        "works": list(works.values()),
        "meta": {"requests": {"profile": state["profile"], "post": state["post"]},
                 "has_more": state["has_more"],
                 "elapsed": round(time.time() - t0, 1)},
        "blocked": "",
    }


def load_authors_from_jsonl(path, limit=None):
    """从搜索结果里提取去重后的博主，按最高赞排序"""
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    best = {}
    for r in rows:
        sid = r.get("author_sec_uid")
        if not sid:
            continue
        cur = best.get(sid)
        if not cur or (r.get("like") or 0) > (cur.get("like") or 0):
            best[sid] = {"sec_uid": sid, "name": r.get("author_name"),
                         "like": r.get("like"), "fans": r.get("author_fans")}
    out = sorted(best.values(), key=lambda a: a.get("like") or 0, reverse=True)
    return out[:limit] if limit else out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="", help="搜索结果 jsonl，自动提取博主")
    ap.add_argument("--sec-uid", default="", help="直接指定单个博主")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-fans", type=int, default=0, help="粉丝低于此值跳过")
    ap.add_argument("--all", action="store_true", help="翻到 has_more=false，抓完整作品列表")
    a = ap.parse_args()

    if a.sec_uid:
        authors = [{"sec_uid": a.sec_uid, "name": a.sec_uid[:12], "like": 0, "fans": None}]
    elif a.input:
        authors = load_authors_from_jsonl(a.input, a.limit or None)
    else:
        print("需要 --input 或 --sec-uid")
        return 2

    if a.min_fans:
        authors = [x for x in authors if (x.get("fans") or 0) >= a.min_fans]
    print(f"待采集博主: {len(authors)} 个", flush=True)

    from patchright.sync_api import sync_playwright
    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    prof_path = os.path.join(a.out, f"authors_profile_{ts}.jsonl")
    work_path = os.path.join(a.out, f"authors_works_{ts}.jsonl")

    ok, fail = 0, 0
    t_start = time.time()
    with sync_playwright() as p:
        ego.ensure_target()
        browser, ctx, page = ego.connect(p)
        page = ego.page_for(ctx)

        with open(prof_path, "w", encoding="utf-8") as fp, \
                open(work_path, "w", encoding="utf-8") as fw:
            for i, au in enumerate(authors, 1):
                sid = au["sec_uid"]
                print(f"\n[{i}/{len(authors)}] {au.get('name')} ({sid[:24]}…)", flush=True)
                try:
                    r = crawl_author(page, sid, scroll_rounds=-1 if a.all else 1)
                except Exception as e:
                    print(f"  失败: {str(e)[:100]}", flush=True)
                    fail += 1
                    continue

                kind, why = detect_block(page)
                if kind:
                    print(f"  [STOP] 被拦截 {kind}: {why} —— 立即停止，不重试", flush=True)
                    break

                prof = r["profile"] or {"sec_uid": sid}
                prof["collected_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                prof["works_collected"] = len(r["works"])
                fp.write(json.dumps(prof, ensure_ascii=False) + "\n")
                for w in r["works"]:
                    fw.write(json.dumps(w, ensure_ascii=False) + "\n")
                fp.flush()
                fw.flush()

                print(f"  作品 {len(r['works'])} 条 | 粉丝 {prof.get('follower_count')} | "
                      f"总作品 {prof.get('aweme_count')} | 请求 {r['meta']['requests']} | "
                      f"{r['meta']['elapsed']}s", flush=True)
                ok += 1

                # 博主间隔：像人一样，不是固定值
                gap = random.uniform(4.0, 9.0)
                print(f"  等待 {gap:.1f}s …", flush=True)
                time.sleep(gap)

    print("\n" + "=" * 60)
    print(f"完成 {ok} 个，失败 {fail} 个，总耗时 {(time.time()-t_start)/60:.1f} 分钟")
    print(f"主页资料: {prof_path}")
    print(f"作品数据: {work_path}")
    print("=" * 60)
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
