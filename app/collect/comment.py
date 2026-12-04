# -*- coding: utf-8 -*-
"""评论采集（页面驱动）：打开视频页 → 点「全部评论」→ 滚动翻页 → 收齐。

实测经验：
  - 打开视频页只给 5 条预览
  - 必须点「全部评论」展开
  - 每滚一次 +10 条，1 次请求
  - 目标评论数见作品数据里的 comment 字段

用法：
  python app/collect/comment.py --targets out/top5_targets.json --max-per-video 200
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

API_COMMENT = "/aweme/v1/web/comment/list"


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


def open_all_comments(page):
    """点开「全部评论」。返回是否点开"""
    try:
        r = page.evaluate("""() => {
            let el = null;
            document.querySelectorAll('div,span,button,a').forEach(e => {
                const t = (e.innerText || '').trim();
                if ((t === '全部评论' || t.includes('全部评论')) && e.children.length <= 2) el = e;
            });
            if (!el) return 'not-found';
            el.click();
            return 'ok';
        }""")
        return r == "ok"
    except Exception:
        return False


def crawl_comments(page, aweme_id, expect=0, max_comments=300, max_rounds=40):
    comments = {}
    calls = {"n": 0}

    def on_resp(resp):
        try:
            if API_COMMENT in resp.url and resp.status == 200:
                calls["n"] += 1
                j = resp.json()
                for c in (j.get("comments") or []):
                    cid = str(c.get("cid") or "")
                    if not cid or cid in comments:
                        continue
                    u = c.get("user") or {}
                    comments[cid] = {
                        "cid": cid,
                        "aweme_id": aweme_id,
                        "text": (c.get("text") or "").strip()[:500],
                        "like": c.get("digg_count"),
                        "reply_total": c.get("reply_comment_total"),
                        "create_time": c.get("create_time"),
                        "publish_time": (datetime.datetime.fromtimestamp(c["create_time"])
                                         .astimezone().isoformat(timespec="seconds")
                                         if c.get("create_time") else ""),
                        # 去标识化：只留哈希前缀
                        "author_key": (__import__("hashlib").sha256(
                            str(u.get("sec_uid") or u.get("uid") or "").encode()).hexdigest()[:16]),
                        "author_mask": ((u.get("nickname") or "")[:2] + "***"),
                    }
        except Exception:
            pass

    page.on("response", on_resp)
    t0 = time.time()
    page.goto(f"https://www.douyin.com/video/{aweme_id}",
              wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(random.randint(4000, 5500))

    opened = open_all_comments(page)
    page.wait_for_timeout(random.randint(2500, 3500))

    stable = 0
    for i in range(max_rounds):
        if len(comments) >= max_comments:
            break
        if expect and len(comments) >= expect:
            break
        before = len(comments)
        page.evaluate("""() => {
            let best = null, gap = 0;
            document.querySelectorAll('*').forEach(e => {
                const g = e.scrollHeight - e.clientHeight;
                if (g > 200 && e.clientHeight > 150 && g > gap) { gap = g; best = e; }
            });
            if (best) best.scrollTop = best.scrollHeight;
        }""")
        waited = 0
        while waited < 2500:
            page.wait_for_timeout(250)
            waited += 250
            if len(comments) > before:
                break
        if len(comments) == before:
            stable += 1
            if stable >= 3:
                break
        else:
            stable = 0
        page.wait_for_timeout(random.randint(400, 900))

    page.remove_listener("response", on_resp)
    return {"comments": list(comments.values()), "opened": opened,
            "calls": calls["n"], "elapsed": round(time.time() - t0, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", required=True, help="json 数组，元素含 aweme_id / comment")
    ap.add_argument("--max-per-video", type=int, default=300)
    ap.add_argument("--out", default="out")
    a = ap.parse_args()

    targets = json.load(open(a.targets, encoding="utf-8"))
    print(f"目标视频 {len(targets)} 个", flush=True)

    from patchright.sync_api import sync_playwright
    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(a.out, f"comments_{ts}.jsonl")

    total, all_rows = 0, []
    with sync_playwright() as p:
        egg = ego.ensure_target()
        browser, ctx, page = ego.connect(p)
        page = ego.page_for(ctx)

        with open(out_path, "w", encoding="utf-8") as f:
            for i, t in enumerate(targets, 1):
                vid = str(t["aweme_id"])
                expect = int(t.get("comment") or 0)
                print(f"\n[{i}/{len(targets)}] {vid}  官方评论数 {expect}", flush=True)
                try:
                    r = crawl_comments(page, vid, expect=expect, max_comments=a.max_per_video)
                except Exception as e:
                    print(f"  失败: {str(e)[:120]}", flush=True)
                    continue

                kind, why = detect_block(page)
                if kind:
                    print(f"  [STOP] 被拦截 {kind}: {why} —— 立即停止", flush=True)
                    break

                for c in r["comments"]:
                    f.write(json.dumps(c, ensure_ascii=False) + "\n")
                f.flush()
                all_rows.extend(r["comments"])
                total += len(r["comments"])
                print(f"  评论 {len(r['comments'])} 条（展开={r['opened']}，请求 {r['calls']}，"
                      f"{r['elapsed']}s）", flush=True)
                time.sleep(random.uniform(4.0, 8.0))

    print("\n" + "=" * 60)
    print(f"合计 {total} 条评论")
    print(f"输出: {out_path}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
