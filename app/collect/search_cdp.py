# -*- coding: utf-8 -*-
"""抖音关键词搜索采集（CDP 版）：连 ego 真实浏览器 → 搜关键词 → 翻页 → 按播放量输出爆款链接。

实测依据（2026-12-02）：
  - ego lite + CDP 9333，已登录状态可直接打开搜索页，不弹验证码
  - 滚动容器是 BODY，window.scrollBy + mouse.wheel 均可
  - 接口 /aweme/v1/web/search/item/ 返回 aweme_list / has_more / cursor

用法：
  python app/collect/search_cdp.py --keyword "codex" --limit 60
"""
import os
import re
import sys
import csv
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

API_HINT = "/aweme/v1/web/search/item"
# 抖音会按会话/关键词切换搜索入口，两个都要接
API_HINTS = ("/aweme/v1/web/search/item", "/aweme/v1/web/general/search/single",
             "/aweme/v1/web/general/search")


# 排序：0=综合排序 1=最多点赞 2=最新发布（实测：sort_type=1 与手点"最多点赞"等效，
# 请求里会带 sort_type=1&publish_time=0）
SORT_MAP = {"relevance": 0, "likes": 1, "latest": 2}
# 发布时间：0=不限 1=一天内 7=一周内 180=半年内
PUBLISH_MAP = {"all": 0, "day": 1, "week": 7, "half_year": 180}


DURATION_MAP = {"all": 0, "under1": 1, "1to5": 2, "over5": 3}


def build_search_url(keyword, sort="relevance", publish_time=0, duration=0):
    """duration: 0=不限 1=1分钟内 2=1-5分钟 3=5分钟以上（抖音 filter_duration）"""
    from urllib.parse import quote
    st = SORT_MAP.get(sort, 0) if isinstance(sort, str) else int(sort)
    pt = PUBLISH_MAP.get(publish_time, 0) if isinstance(publish_time, str) else int(publish_time)
    du = DURATION_MAP.get(duration, 0) if isinstance(duration, str) else int(duration or 0)
    u = f"https://www.douyin.com/search/{quote(str(keyword))}?type=video"
    if st or pt or du:
        u += f"&sort_type={st}&publish_time={pt}"
        if du:
            u += f"&filter_duration={du}"
    return u


def find_awemes(node, out, depth=0):
    """递归挖出视频对象。实测 codex 这类关键词的响应结构是：
    {"aweme_list": null, "data": [{"type":1, "aweme_info": {...}}, ...]}
    所以不能只读 aweme_list，必须往下挖。"""
    if depth > 10:
        return
    if isinstance(node, dict):
        aid = node.get("aweme_id")
        if aid and ("statistics" in node or "desc" in node or "author" in node):
            out.setdefault(str(aid), node)
        for v in node.values():
            find_awemes(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            find_awemes(v, out, depth + 1)


def num(v):
    """'1.2万' / '12.3w' / 1234 → int；解析不了返回 None（绝不默认 0）"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace(",", "")
    if not s or s in ("-", "null", "None"):
        return None
    m = re.fullmatch(r"([\d.]+)\s*([万wWkK千亿]?)", s)
    if not m:
        return None
    mul = {"万": 1e4, "w": 1e4, "W": 1e4, "亿": 1e8, "千": 1e3,
           "k": 1e3, "K": 1e3, "": 1}.get(m.group(2), 1)
    return int(float(m.group(1)) * mul)


def iso(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def normalize(a, keyword):
    st = a.get("statistics") or {}
    au = a.get("author") or {}
    vid = str(a.get("aweme_id") or "")
    play = num(st.get("play_count"))
    if play == 0:
        play = None                      # web 端 0 常等于"未提供"
    dur = num((a.get("video") or {}).get("duration")) or num(a.get("duration"))
    return {
        "keyword": keyword,
        "aweme_id": vid,
        "title": (a.get("desc") or "").strip().replace("\n", " ")[:200],
        "author_name": (au.get("nickname") or "").strip(),
        "author_sec_uid": au.get("sec_uid") or "",
        "author_fans": num(au.get("follower_count")),
        "video_url": f"https://www.douyin.com/video/{vid}",
        "publish_time": iso(a.get("create_time")),
        "create_ts": num(a.get("create_time")),
        "duration_sec": round(dur / 1000, 1) if dur else None,
        "play": play,
        "like": num(st.get("digg_count")),
        "comment": num(st.get("comment_count")),
        "collect": num(st.get("collect_count")),
        "share": num(st.get("share_count")),
        "snapshot_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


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
    if "登录后即可搜索" in txt:
        return "login_wall", "需要登录"
    for w in ("操作过于频繁", "请完成下列验证", "拖动滑块", "访问频繁"):
        if w in txt:
            return "risk_control", w
    if "502 Bad Gateway" in txt or "504 Gateway" in txt or "500 Internal" in txt:
        return "gateway", txt.strip().split("\n")[0][:40]
    return "", ""


def extract_dom_plays(page, store):
    """接口不给播放量，但卡片 DOM 上有：'13:26\\n5.3万\\n标题…'
    时长后面那一行就是播放量。列表是虚拟滚动，所以每滚一次都要采一遍。"""
    try:
        got = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll("a[href*='/video/']").forEach(a => {
                const m = (a.getAttribute('href') || '').match(/\\/video\\/(\\d+)/);
                if (!m) return;
                const t = a.innerText || '';
                const pm = t.match(/(\\d{1,2}:\\d{2})\\s*\\n\\s*([\\d.]+\\s*[万wW亿]?)/);
                if (pm) out[m[1]] = pm[2].replace(/\\s+/g, '');
            });
            return out;
        }""")
        for k, v in (got or {}).items():
            if k not in store:
                store[k] = v
    except Exception:
        pass


def pick_page(ctx):
    """只用抖音标签页；没有就新开一个，绝不劫持用户正在看的页面。"""
    return ego.page_for(ctx)


def batch_fetch(page, base_url, limit=200, max_pages=30):
    """页内批量拉取：拿页面真实发过的搜索 URL，改 offset 连续请求。
    实测有效（签名不绑定 offset），比滚动等渲染快，且不依赖 DOM。
    在页面内就压成紧凑结构返回，避免把几 MB 原始 JSON 传出来。
    节奏带随机抖动，避免固定周期。"""
    js = """
    async ({baseUrl, limit, maxPages}) => {
        const out = new Map();
        const pages = [];
        const errs = [];
        const pick = (a) => ({
            aweme_id: String(a.aweme_id || ''),
            desc: a.desc || '',
            create_time: a.create_time || 0,
            duration: (a.video && a.video.duration) || 0,
            author: {
                nickname: (a.author && a.author.nickname) || '',
                sec_uid: (a.author && a.author.sec_uid) || '',
                follower_count: (a.author && a.author.follower_count) || 0
            },
            statistics: a.statistics || {}
        });
        const walk = (node, depth) => {
            if (!node || depth > 10 || out.size >= limit) return;
            if (Array.isArray(node)) { node.forEach(v => walk(v, depth + 1)); return; }
            if (typeof node !== 'object') return;
            const aid = node.aweme_id;
            if (aid && (node.statistics || node.desc || node.author) && !out.has(String(aid))) {
                out.set(String(aid), pick(node));
            }
            for (const k in node) walk(node[k], depth + 1);
        };
        const u0 = new URL(baseUrl);
        const start = Number(u0.searchParams.get('offset') || 0);
        let emptyStreak = 0;
        let stopReason = 'limit';
        for (let i = 0; i < maxPages && out.size < limit; i++) {
            const u = new URL(baseUrl);
            u.searchParams.set('offset', String(start + i * 20));
            u.searchParams.set('count', '20');
            try {
                const r = await fetch(u.toString(), { headers: { 'Referer': 'https://www.douyin.com/' } });
                const txt = await r.text();
                let j = null;
                try { j = JSON.parse(txt); } catch (e) { errs.push('parse'); }
                const before = out.size;
                if (j) walk(j, 0);
                const added = out.size - before;
                const hasMore = j ? (j.has_more === 1 || j.has_more === true) : true;
                pages.push({ offset: start + i * 20, http: r.status, bytes: txt.length,
                             added, total: out.size, has_more: hasMore });
                // 抖音明确说没有了 → 停；否则继续翻，重复页不算结束
                if (!hasMore) { stopReason = 'no_more'; break; }
                emptyStreak = added === 0 ? emptyStreak + 1 : 0;
                if (emptyStreak >= 6) { stopReason = 'empty_pages'; break; }
                if (r.status !== 200) { stopReason = 'http_' + r.status; break; }
            } catch (e) { errs.push(String(e).slice(0, 60)); }
            await new Promise(r => setTimeout(r, 350 + Math.random() * 550));
        }
        return { items: [...out.values()], pages, errs, total: out.size, stop: stopReason };
    }
    """
    return page.evaluate(js, {"baseUrl": base_url, "limit": limit, "maxPages": max_pages})


SORT_UI_TEXT = {"likes": "最多点赞", "latest": "最新发布", "relevance": "综合排序"}


def apply_filter_via_ui(page, sort="relevance", publish_time="all", duration="all"):
    """真人路径：点「筛选」→ 依次点 发布时间 / 视频时长 / 排序。

    实测：坐标点击会被浮层挡住，必须用元素自身的 click()；
    每点一次面板会收起，所以每次都要重新打开。
    """
    PUB = {"day": "一天内", "week": "一周内", "half_year": "半年内"}
    DUR = {"under1": "1分钟以下", "1to5": "1-5分钟", "over5": "5分钟以上"}
    SORTS = {"relevance": "综合排序", "latest": "最新发布", "likes": "最多点赞"}

    def open_panel():
        r = page.evaluate("""() => {
            let el = null;
            document.querySelectorAll('div,span').forEach(e => {
                if ((e.innerText || '').trim() === '筛选' && e.children.length <= 1) el = e;
            });
            if (!el) return 'no-filter-btn';
            el.click();
            return 'ok';
        }""")
        page.wait_for_timeout(random.randint(600, 900))
        return r == "ok"

    def click_text(text):
        r = page.evaluate("""(t) => {
            let el = null;
            document.querySelectorAll('div,span,li').forEach(e => {
                if ((e.innerText || '').trim() === t && e.children.length <= 1) el = e;
            });
            if (!el) return 'not-found';
            el.click();
            return 'ok';
        }""", text)
        page.wait_for_timeout(random.randint(1400, 2000))
        return r == "ok"

    try:
        applied = []
        pt = PUB.get(publish_time if isinstance(publish_time, str) else "")
        if pt:
            if open_panel() and click_text(pt):
                applied.append("发布=" + pt)
            else:
                return False, "没点上 发布时间 " + pt

        du = DUR.get(duration if isinstance(duration, str) else "")
        if du:
            if open_panel() and click_text(du):
                applied.append("时长=" + du)
            else:
                return False, "没点上 视频时长 " + du

        st = SORTS.get(sort if isinstance(sort, str) else "")
        if st:
            if open_panel() and click_text(st):
                applied.append("排序=" + st)
            else:
                return False, "没点上 排序 " + st

        return True, "已应用：" + ("、".join(applied) if applied else "默认")
    except Exception as e:
        return False, f"UI 操作异常: {str(e)[:100]}"


def crawl(keyword, limit=60, max_scrolls=30, interval=1.8, mode="scroll",
          emit_retry=None,
          sort="relevance", publish_time=0, via_ui=False, headed_new_page=True,
          duration=0,
          on_page=None):
    """on_page(count) 可选回调：每命中一页接口就回调一次累计条数（给上层发进度事件）"""
    from patchright.sync_api import sync_playwright

    def _notify(count):
        # 回调异常绝不影响采集主流程
        if not on_page:
            return
        try:
            on_page(int(count))
        except Exception:
            pass

    awemes, dom_play = {}, {}
    pages = {"has_more": None, "cursor": None, "calls": 0}
    t0 = time.time()

    with sync_playwright() as p:
        ok, detail = ego.launch()
        if not ok:
            return {"ok": False, "error": detail}
        browser, ctx, _ = ego.connect(p)
        page = pick_page(ctx)

        def on_resp(resp):
            try:
                if not any(h in resp.url for h in API_HINTS) or resp.status != 200:
                    return
                j = resp.json()
                if not isinstance(j, dict):
                    return
                pages["calls"] += 1
                if not pages.get("base_url"):
                    pages["base_url"] = resp.url
                au = pages.setdefault("all_urls", [])
                au.append(resp.url)
                if len(au) > 30:
                    del au[:10]
                if len(pages.setdefault("urls", [])) < 5:
                    pages["urls"].append(resp.url[:160])
                if "has_more" in j:
                    pages["has_more"] = j.get("has_more")
                if "cursor" in j:
                    pages["cursor"] = j.get("cursor")
                before = len(awemes)
                find_awemes(j, awemes)
                if len(awemes) > before:
                    print(f"[crawl] 接口命中 +{len(awemes)-before}（累计 {len(awemes)}）", flush=True)
                    _notify(len(awemes))
            except Exception:
                pass

        page.on("response", on_resp)

        # 页面不认 URL 里的 filter_duration，有用时长/发布筛选时必须走界面点选
        if (duration and duration not in ("all", 0, "0")) or \
           (publish_time and publish_time not in ("all", 0, "0")):
            via_ui = True
        url = build_search_url(keyword, sort, publish_time, duration)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(random.randint(5000, 7000))

        kind, why = detect_block(page)
        # 502/504 是抖音网关偶发：抖一下重试几次，先回首页刷新会话
        _tries = 0
        while kind == "gateway" and _tries < 3:
            _tries += 1
            _wait = random.randint(6, 12) * _tries
            print(f"[retry] 搜索页 {why}，等 {_wait}s 后第 {_tries} 次重试", flush=True)
            if emit_retry:
                try:
                    emit_retry(f"抖音网关异常（{why}），{_wait}s 后重试 {_tries}/3")
                except Exception:
                    pass
            page.wait_for_timeout(_wait * 1000)
            try:
                page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(random.randint(1500, 2500))
            except Exception:
                pass
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(random.randint(4000, 6000))
            except Exception:
                pass
            kind, why = detect_block(page)
        if kind == "gateway":
            return {"ok": False,
                    "error": f"抖音搜索接口持续 502（网关错误，非本机问题），已重试 3 次。"
                             f"建议等 3-5 分钟再试，或换个关键词/账号",
                    "blocked": kind}
        if kind:
            return {"ok": False, "error": f"被拦截 {kind}: {why}", "blocked": kind}

        if via_ui:
            ok_ui, detail_ui = apply_filter_via_ui(
                page, sort,
                publish_time if isinstance(publish_time, str)
                else {0: "all", 1: "day", 7: "week", 180: "half_year"}.get(publish_time, "all"),
                duration if isinstance(duration, str)
                else {0: "all", 1: "under1", 2: "1to5", 3: "over5"}.get(duration, "all"))
            pages["ui_filter"] = f"{'OK' if ok_ui else 'FAIL'}: {detail_ui}"
            print(f"[ui] 筛选: {pages['ui_filter']}", flush=True)
            page.wait_for_timeout(random.randint(2500, 4000))
            if ok_ui:
                # 筛选会重新发请求；从已捕获的 URL 里挑出带 sort_type 的那条作为新 base，
                # 否则后续分页会拿回筛选前的数据
                filtered = [u for u in pages.get("all_urls", []) if "sort_type" in u]
                if filtered:
                    pages["base_url"] = filtered[-1]
                    awemes.clear()
                    print(f"[ui] 已锁定筛选后的接口 URL（含 sort_type）", flush=True)
                else:
                    print("[ui] 警告：没抓到带 sort_type 的请求，退回用原 URL", flush=True)

        if mode == "batch":
            # 等页面自己发出第一条搜索请求，拿到带签名的真实 URL
            for _ in range(24):
                if pages.get("base_url"):
                    break
                page.wait_for_timeout(500)
            base = pages.get("base_url")
            if not base:
                return {"ok": False, "error": "batch 模式未能捕获基础 URL"}
            t_batch = time.time()
            _need_pages = max(max_scrolls, int(limit / 20) * 2 + 10)
            bres = batch_fetch(page, base, limit=limit, max_pages=_need_pages)
            pages["batch_elapsed"] = round(time.time() - t_batch, 2)
            pages["batch_pages"] = bres.get("pages", [])[:40]
            pages["errs"] = bres.get("errs", [])
            awemes = {it["aweme_id"]: it for it in bres.get("items", []) if it.get("aweme_id")}
            print(f"[batch] 批量拉取 {len(awemes)} 条 / {len(bres.get('pages', []))} 页 / "
                  f"{pages['batch_elapsed']}s", flush=True)
            _notify(len(awemes))
        else:
            last, stable = len(awemes), 0
            for i in range(max_scrolls):
                if len(awemes) >= limit:
                    break
                extract_dom_plays(page, dom_play)

                # 大跨度滚动：真人刷列表常一次甩 2-4 屏，比"每次固定 1500px + 固定 1.8s"更像人。
                # 一次甩 2-3 屏会同时触发 2-3 个分页请求，等于不增加请求次数就多拿数据。
                step = random.choice([1500, 2200, 2800, 3400, 4000])
                page.evaluate("() => window.scrollBy(0, %d)" % step)
                try:
                    page.mouse.move(random.randint(500, 1200), random.randint(300, 800))
                    page.mouse.wheel(0, random.randint(300, 900))
                except Exception:
                    pass

                # 事件驱动等待：数据一长出来就走，不再死等固定秒数（节奏天然不规则）
                waited = 0
                cap = random.randint(700, 1600)
                while waited < cap:
                    page.wait_for_timeout(100)
                    waited += 100
                    if len(awemes) > last:
                        break

                # 每 4-6 次滚动，插入一次"看内容"的长停顿（真人会停下来看标题）
                if i and i % random.randint(4, 6) == 0:
                    page.wait_for_timeout(random.randint(1800, 3200))

                if len(awemes) == last:
                    stable += 1
                    if stable >= 3:
                        break
                else:
                    stable = 0
                last = len(awemes)
            extract_dom_plays(page, dom_play)

    rows = [normalize(a, keyword) for a in awemes.values()]
    # 重要实测结论：搜索卡片上时长后面那个数字是【点赞数】不是播放量
    # （TOP1 卡片 77.2万 与接口 digg_count=772218 完全对应）。
    # detail 接口的 statistics.play_count 也恒为 0 —— 抖音网页版不暴露播放量。
    # 所以这里把 DOM 数字只当"点赞交叉校验"，绝不冒充播放量。
    for r in rows:
        d = num(dom_play.get(r["aweme_id"]))
        r["like_dom"] = d
        r["like_verified"] = bool(d and r["like"] and abs(d - r["like"]) / max(r["like"], 1) < 0.02)
    has_play = any(r["play"] for r in rows)
    basis = "play" if has_play else "like"
    rows.sort(key=lambda r: (r.get(basis) or r.get("comment") or 0), reverse=True)
    for i, r in enumerate(rows, 1):
        r["hot_rank"] = i
        r["rank_basis"] = basis
    return {"ok": True, "keyword": keyword, "rows": rows, "basis": basis,
            "api": pages, "elapsed": round(time.time() - t0, 1)}


def export(res, outdir):
    os.makedirs(outdir, exist_ok=True)
    kw = re.sub(r'[\\/:*?"<>|]', "_", res["keyword"])
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(outdir, f"viral_{kw}_{ts}")

    with open(base + ".jsonl", "w", encoding="utf-8") as f:
        for r in res["rows"]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    cols = ["hot_rank", "rank_basis", "play", "like", "comment", "collect", "share",
            "title", "author_name", "author_fans", "publish_time", "video_url"]
    with open(base + ".csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in res["rows"]:
            w.writerow(r)

    def g(v):
        if v is None:
            return "-"
        return f"{v/10000:.1f}万" if v >= 10000 else str(v)

    lines = [f"# 抖音关键词「{res['keyword']}」爆款榜", "",
             f"- 采集时间：{datetime.datetime.now().astimezone().isoformat(timespec='seconds')}",
             f"- 排序依据：**{'播放量' if res['basis'] == 'play' else '点赞（播放量不可得）'}**",
             f"- 条数：{len(res['rows'])}", "",
             "| # | 播放 | 点赞 | 评论 | 收藏 | 转发 | 标题 | 作者 | 链接 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in res["rows"][:50]:
        lines.append(f"| {r['hot_rank']} | {g(r['play'])} | {g(r['like'])} | {g(r['comment'])} | "
                     f"{g(r['collect'])} | {g(r['share'])} | {r['title'][:38]} | "
                     f"{r['author_name'][:12]} | [打开]({r['video_url']}) |")
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return base


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keyword", required=True)
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--max-scrolls", type=int, default=30)
    ap.add_argument("--out", default="out")
    ap.add_argument("--mode", choices=["scroll", "batch"], default="batch",
                    help="batch=页内批量拉分页（快，不依赖 DOM）；scroll=滚动触发（最像人）")
    ap.add_argument("--sort", choices=["relevance", "likes", "latest"], default="relevance",
                    help="排序：likes=最多点赞（实测等效于手点筛选）")
    ap.add_argument("--publish-time", choices=["all", "day", "week", "half_year"], default="all")
    ap.add_argument("--via-ui", action="store_true",
                    help="用真实点击选筛选（更像人，但慢一点）")
    a = ap.parse_args()

    res = crawl(a.keyword, a.limit, a.max_scrolls, mode=a.mode,
                sort=a.sort, publish_time=a.publish_time, via_ui=a.via_ui)
    if not res.get("ok"):
        print(f"[FAIL] {res.get('error')}")
        return 3
    base = export(res, a.out)

    print("=" * 78)
    print(f"关键词: {a.keyword}   条数: {len(res['rows'])}   排序: {res['basis']}   "
          f"耗时: {res['elapsed']}s   接口调用: {res['api']['calls']}   "
          f"has_more: {res['api']['has_more']}")
    print(f"输出: {base}.jsonl / .csv / .md")
    print("=" * 78)
    for r in res["rows"][:20]:
        m = r.get(res["basis"]) or r.get("like")
        print(f"{r['hot_rank']:>2}. [{str(m or '-'):>9}] {r['title'][:40]:<42} {r['video_url']}")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
