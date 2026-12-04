# -*- coding: utf-8 -*-
"""评论采集（本地签名版）：Node 算 a_bogus → curl_cffi 直连，不开浏览器、不点任何东西。

原理：
  1. Node 跑抖音官方 bdms（补环境），本地生成 a_bogus（200ms）
  2. 用浏览器导出的 cookie + Chrome 指纹 TLS 直连 /aweme/v1/web/comment/list/
  3. cursor 翻页，每页 20 条

反检测要点：
  - cookie 与签名同源（都来自同一个 live 会话）
  - 请求间隔 1.2–2.6s 随机，不并发
  - 单视频可配上限；命中异常立即熔断
  - 不修改任何指纹参数

用法：
  python app/collect/comment_api.py --targets out/top5_targets.json
  python app/collect/comment_api.py --aweme-id 7706847817700068642
"""
import os
import sys
import json
import time
import random
import tempfile
import subprocess
import argparse
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import net   # 统一网络层（请求头 + 重试）

SIGN_CLI = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "vendor", "mafqla-douyin-api-42987a1", "lib", "runtime", "sign_cli.js")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

COMMENT_API = ("https://www.douyin.com/aweme/v1/web/comment/list/?"
               "device_platform=webapp&aid=6383&channel=channel_pc_web")


# ------------------------------------------------------------------ 签名

def node_sign(url, uifid=""):
    """调 Node 算 a_bogus。返回 (ok, a_bogus, err)"""
    payload = json.dumps({"url": url, "uifid": uifid, "method": "GET", "body": ""},
                         ensure_ascii=False)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            f.write(payload)
            tmp = f.name
        with open(tmp, "r", encoding="utf-8") as fin:
            r = subprocess.run(["node", SIGN_CLI], stdin=fin,
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
        for line in (r.stdout or "").splitlines():
            if line.startswith("__SIGN_RESULT__"):
                j = json.loads(line[len("__SIGN_RESULT__"):])
                return bool(j.get("ok")), j.get("a_bogus", ""), j.get("error", "")
        return False, "", ((r.stdout or "") + (r.stderr or ""))[-200:]
    except Exception as e:
        return False, "", str(e)[:200]
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass


# ------------------------------------------------------------------ 会话

def get_session_from_browser():
    """从已登录的 Ego 浏览器拿 cookie（与签名同源）"""
    import ego
    from patchright.sync_api import sync_playwright
    with sync_playwright() as p:
        b, ctx, page = ego.connect(p)
        cookies = ctx.cookies("https://www.douyin.com")
        ck = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        uifid = next((c["value"] for c in cookies if c["name"] == "UIFID"), "")
        return ck, uifid, len(cookies)


# ------------------------------------------------------------------ 采集

def _num(v):
    """安全转 int：接口偶尔把数字返回成字符串"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except Exception:
        return None


def _ts(v):
    """unix 秒 → ISO；类型不对返回空串，绝不抛异常"""
    n = _num(v)
    if not n:
        return ""
    try:
        return datetime.datetime.fromtimestamp(n).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def crawl_comments(aweme_id, ck, uifid, max_comments=300, count=50,   # 抖音单页上限 50，再多会跳数据
                   min_delay=1.2, max_delay=2.6, with_replies=False, on_page=None):
    """返回 dict: comments / pages / elapsed / stop_reason
    注意：抖音的「评论数」= 主评论 + 楼中楼回复。with_replies=True 才能收齐。
    on_page(pages, got) 可选回调：每翻完一页回调一次（给上层发进度事件）"""
    import net
    comments, seen = [], set()
    cursor, page = 0, 0
    t0 = time.time()
    stop = "reached_max"

    while len(comments) < max_comments:
        base = f"{COMMENT_API}&aweme_id={aweme_id}&cursor={cursor}&count={count}&item_type=0"
        ok, sig, err = node_sign(base, uifid)
        if not ok:
            stop = f"sign_failed:{err[:60]}"
            break
        url = base + "&a_bogus=" + sig
        j, err2 = net.get_json(
            url, ck, referer=f"https://www.douyin.com/video/{aweme_id}", timeout=30)
        page += 1
        if not j:
            stop = f"request_failed:{err2}"
            break
        if j.get("status_code") not in (0, None):
            stop = f"status_code={j.get('status_code')}"
            break

        batch = j.get("comments") or []
        if not batch:
            stop = "empty"
            break

        added = 0
        for c in batch:
            cid = str(c.get("cid") or "")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            u = c.get("user") or {}
            comments.append({
                "cid": cid,
                "parent_cid": "",
                "level": 1,
                "aweme_id": aweme_id,
                "text": (c.get("text") or "").strip()[:500],
                "like": _num(c.get("digg_count")),
                "reply_total": _num(c.get("reply_comment_total")),
                "create_time": _num(c.get("create_time")),
                "publish_time": _ts(c.get("create_time")),
                "nickname": (u.get("nickname") or ""),
                "uid": (u.get("uid") or ""),
                "sec_uid": (u.get("sec_uid") or ""),
                "author_key": __import__("hashlib").sha256(
                    str(u.get("sec_uid") or u.get("uid") or "").encode()).hexdigest()[:16],
            })
            added += 1

        # 每翻完一页回调一次（上层据此发 comment_progress）
        if on_page:
            try:
                on_page(page, len(comments))
            except Exception:
                pass

        if not j.get("has_more"):
            stop = "no_more"
            break
        # cursor 可能是合法的 0，不能用 or 判断
        cursor = j["cursor"] if "cursor" in j else cursor + count
        if added == 0 and page > 2:
            stop = "no_growth"
            break

        time.sleep(random.uniform(min_delay, max_delay))

    return {"comments": comments, "pages": page, "total": len(comments),
            "elapsed": round(time.time() - t0, 1), "stop": stop}


def fetch_replies(aweme_id, cid, ck, uifid, expect=0, max_pages=5,
                  min_delay=1.0, max_delay=2.0):
    """抓某条主评论下的楼中楼回复"""
    out, cursor, page = [], 0, 0
    while page < max_pages:
        base = (f"https://www.douyin.com/aweme/v1/web/comment/list/reply/?"
                f"device_platform=webapp&aid=6383&channel=channel_pc_web"
                f"&item_id={aweme_id}&comment_id={cid}&cursor={cursor}&count=20&item_type=0")
        ok, sig, _ = node_sign(base, uifid)
        if not ok:
            break
        j, err2 = net.get_json(base + "&a_bogus=" + sig, ck,
                               referer=f"https://www.douyin.com/video/{aweme_id}", timeout=30)
        if not j:
            break
        page += 1
        rs = j.get("comments") or []
        for c in rs:
            u = c.get("user") or {}
            out.append({
                "cid": str(c.get("cid") or ""),
                "parent_cid": cid,
                "level": 2,
                "aweme_id": aweme_id,
                "text": (c.get("text") or "").strip()[:500],
                "like": _num(c.get("digg_count")),
                "reply_total": _num(c.get("reply_comment_total")),
                "publish_time": _ts(c.get("create_time")),
                "nickname": (u.get("nickname") or ""),
                "uid": (u.get("uid") or ""),
                "sec_uid": (u.get("sec_uid") or ""),
                "author_key": __import__("hashlib").sha256(
                    str(u.get("sec_uid") or u.get("uid") or "").encode()).hexdigest()[:16],
            })
        if not j.get("has_more") or not rs or (expect and len(out) >= expect):
            break
        cursor = j["cursor"] if "cursor" in j else cursor + 20
        time.sleep(random.uniform(min_delay, max_delay))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", default="", help="json 数组，元素含 aweme_id / comment")
    ap.add_argument("--aweme-id", default="")
    ap.add_argument("--max-per-video", type=int, default=300)
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-delay", type=float, default=1.2)
    ap.add_argument("--max-delay", type=float, default=2.6)
    ap.add_argument("--with-replies", action="store_true",
                    help="同时抓楼中楼回复（抖音的评论数含回复）")
    a = ap.parse_args()

    if a.aweme_id:
        targets = [{"aweme_id": a.aweme_id, "comment": 0}]
    elif a.targets:
        targets = json.load(open(a.targets, encoding="utf-8"))
    else:
        print("需要 --targets 或 --aweme-id")
        return 2

    print(f"目标 {len(targets)} 个视频，签名器: {os.path.basename(SIGN_CLI)}", flush=True)
    ck, uifid, n = get_session_from_browser()
    print(f"会话: {n} 个 cookie, uifid={'有' if uifid else '无'}", flush=True)

    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(a.out, f"comments_api_{ts}.jsonl")

    grand = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for i, t in enumerate(targets, 1):
            vid = str(t["aweme_id"])
            expect = t.get("comment") or 0
            print(f"\n[{i}/{len(targets)}] {vid}（官方 {expect} 条）", flush=True)
            r = crawl_comments(vid, ck, uifid, max_comments=a.max_per_video,
                               min_delay=a.min_delay, max_delay=a.max_delay)
            for c in r["comments"]:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")

            rep_n = 0
            if a.with_replies:
                need = [c for c in r["comments"] if (c.get("reply_total") or 0) > 0]
                for c in need:
                    rs = fetch_replies(vid, c["cid"], ck, uifid,
                                       expect=c.get("reply_total") or 0)
                    for x in rs:
                        f.write(json.dumps(x, ensure_ascii=False) + "\n")
                    rep_n += len(rs)
                    time.sleep(random.uniform(a.min_delay, a.max_delay))

            f.flush()
            grand += r["total"] + rep_n
            print(f"  {r['total']} 主评论 + {rep_n} 回复 / {r['pages']} 页 / "
                  f"{r['elapsed']}s  停止: {r['stop']}", flush=True)
            if r["stop"].startswith(("sign_failed", "status_code", "http_")):
                print("  [STOP] 异常，终止整批", flush=True)
                break
            time.sleep(random.uniform(3.0, 6.0))

    print("\n" + "=" * 60)
    print(f"合计 {grand} 条评论 → {out_path}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
