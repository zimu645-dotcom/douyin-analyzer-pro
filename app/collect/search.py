# -*- coding: utf-8 -*-
"""关键词搜索采集：抖音网页版搜索结果 → 结构化视频 → 按热度排序输出链接。

设计要点（与 docs/抖音网页版采集与爆款分析方案.md 一致）：
  1. 浏览器自动化为主：真实 Chrome 持久化登录态（复用 accounts/<name>/profile）
  2. 数据源优先「响应拦截」：监听 /aweme/v1/web/search/item/ 等接口返回的 JSON
  3. 兜底：DOM 提取 aweme_id；指标缺失时用页内 fetch 调 detail 接口补齐（借页面签名）
  4. 全程不造签名、不绕验证码：探测到验证码/登录失效即停止并报告

用法：
  python app/collect/search.py --keyword "减脂餐" --limit 40 --profile D:/douyin-analyzer-pro/accounts/default/profile
  python app/collect/search.py --keyword "减脂餐" --limit 40 --headed
"""
import os
import re
import sys
import csv
import json
import time
import random
import argparse
import datetime
from urllib.parse import quote

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SEARCH_URL = "https://www.douyin.com/search/{kw}?type=video"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
VIEWPORT = {"width": 1440, "height": 900}
LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled", "--mute-audio"]

# 搜索/详情接口特征（命中任一即解析）
API_HINTS = ("/aweme/v1/web/search/item", "/aweme/v1/web/general/search/single",
             "/aweme/v1/web/aweme/detail", "/aweme/v1/web/aweme/post")


# ---------------------------------------------------------------- 工具函数

def num(v):
    """'1.2万' / '12.3w' / 1234 / '1234' → int；无法解析返回 None（绝不臆造 0）"""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace(",", "")
    if not s or s in ("-", "null", "None"):
        return None
    m = re.fullmatch(r"([\d.]+)\s*([万wWkK千亿]?)", s)
    if not m:
        return None
    base = float(m.group(1))
    unit = m.group(2)
    mul = {"万": 1e4, "w": 1e4, "W": 1e4, "亿": 1e8, "千": 1e3,
           "k": 1e3, "K": 1e3, "": 1}.get(unit, 1)
    return int(base * mul)


def iso(ts):
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


# 只注入「身份凭证」类 cookie；风控/设备类（__ac_nonce、__ac_signature、ttwid、
# bd_ticket_guard_*、s_v_web_id…）必须让浏览器自己新生成，否则与签名不配对反而触发验证码。
AUTH_COOKIES = {
    "sessionid", "sessionid_ss", "sid_tt", "sid_guard", "sid_ucp_v1", "ssid_ucp_v1",
    "session_tlb_tag", "uid_tt", "uid_tt_ss", "passport_csrf_token",
    "passport_csrf_token_default", "passport_auth_mix_state", "passport_assist_user",
    "d_ticket", "n_mh", "odin_tt", "x_tt_token", "login_time",
}


def load_netscape_cookies(path, only_auth=True):
    """读 Netscape cookies.txt → Playwright add_cookies 格式。
    复用「自己账号已导出的登录态」，只取身份类，风控类留给浏览器生成。"""
    out = []
    if not path or not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            raw = f.read().splitlines()
    except Exception:
        return out
    for ln in raw:
        http_only = ln.startswith("#HttpOnly_")
        if ln.startswith("#") and not http_only:
            continue
        if http_only:
            ln = ln[len("#HttpOnly_"):]
        parts = ln.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, cpath, secure, exp, name, value = parts[:7]
        if not name:
            continue
        if only_auth and name not in AUTH_COOKIES:
            continue
        try:
            expires = float(exp)
        except Exception:
            expires = 0
        c = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": cpath or "/",
            "secure": str(secure).upper() == "TRUE",
            "httpOnly": http_only,
        }
        if expires > 0:
            c["expires"] = expires
        out.append(c)
    return out


def find_awemes(node, out, depth=0):
    """递归挖出所有「像视频对象」的 dict：有 aweme_id 且(有 statistics 或有 desc)。
    不依赖具体外层结构，接口改包裹层也能吃到。"""
    if depth > 12:
        return
    if isinstance(node, dict):
        aid = node.get("aweme_id") or node.get("awemeId")
        if aid and (isinstance(aid, (str, int))) and \
                ("statistics" in node or "desc" in node or "author" in node):
            out[str(aid)] = node
        for v in node.values():
            find_awemes(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            find_awemes(v, out, depth + 1)


def normalize(a, keyword, rank):
    st = a.get("statistics") or {}
    au = a.get("author") or {}
    vid = str(a.get("aweme_id") or "")
    like = num(st.get("digg_count", st.get("like_count")))
    comment = num(st.get("comment_count"))
    collect = num(st.get("collect_count"))
    share = num(st.get("share_count", st.get("forward_count")))
    play = num(st.get("play_count"))
    if play == 0:
        play = None            # web 端 0 通常等于「未提供」，不当真值用
    fans = num(au.get("follower_count"))
    dur = num((a.get("video") or {}).get("duration"))
    return {
        "keyword": keyword,
        "aweme_id": vid,
        "title": (a.get("desc") or "").strip().replace("\n", " ")[:200],
        "author_name": (au.get("nickname") or "").strip(),
        "author_sec_uid": (au.get("sec_uid") or ""),
        "author_fans": fans,
        "video_url": f"https://www.douyin.com/video/{vid}",
        "publish_time": iso(a.get("create_time")),
        "create_ts": num(a.get("create_time")),
        "duration_sec": round(dur / 1000, 1) if dur else None,
        "play": play,
        "like": like,
        "comment": comment,
        "collect": collect,
        "share": share,
        "search_rank": rank,
        "snapshot_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------- 爬虫主体

class SearchCrawler:
    def __init__(self, profile, headed=False, limit=40, max_scrolls=40,
                 verbose=True, cookies_path=None):
        self.profile = profile
        self.headed = headed
        self.limit = limit
        self.max_scrolls = max_scrolls
        self.verbose = verbose
        self.cookies_path = cookies_path
        self.raw_payloads = []       # 原始接口响应（用于字段探测/排错）
        self.awemes = {}
        self.dom_ids = []
        self.blocked = ""

    def log(self, msg):
        if self.verbose:
            print(f"[search] {msg}", flush=True)

    def _launch(self, p):
        os.makedirs(self.profile, exist_ok=True)
        last = None
        # Chrome 同一 user_data_dir 不能双开：被占用时等待重试（与 app/browser.py 同策略）
        for attempt in range(10):
            lock_hit = False
            for channel in ("chrome", "msedge"):
                try:
                    ctx = p.chromium.launch_persistent_context(
                        user_data_dir=self.profile,
                        headless=not self.headed,
                        channel=channel,
                        args=LAUNCH_ARGS,
                        viewport=VIEWPORT,
                        user_agent=UA,
                        locale="zh-CN",
                        timezone_id="Asia/Shanghai",
                    )
                    self.log(f"浏览器已启动 channel={channel} headless={not self.headed}")
                    return ctx
                except Exception as e:
                    last = e
                    m = str(e).lower()
                    if any(k in m for k in ("process singleton", "already in use",
                                            "lock", "target closed", "failed to launch")):
                        lock_hit = True
                    self.log(f"启动失败 channel={channel}: {str(e)[:120]}")
            if lock_hit and attempt < 9:
                self.log("profile 被占用，1.5s 后重试")
                time.sleep(1.5)
                continue
            break
        raise last

    def _on_response(self, resp):
        try:
            url = resp.url
            if not any(h in url for h in API_HINTS):
                return
            if resp.status not in (200, 206):
                return
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct.lower() and "text/plain" not in ct.lower():
                return
            data = resp.json()
            if not data:
                return
            if len(self.raw_payloads) < 40:
                self.raw_payloads.append({"url": url[:300], "data": data})
            before = len(self.awemes)
            find_awemes(data, self.awemes)
            gained = len(self.awemes) - before
            if gained:
                self.log(f"接口命中 +{gained} 条（累计 {len(self.awemes)}）")
        except Exception:
            pass

    def _inject_cookies(self, ctx):
        """把 cookies.txt 里的登录态灌进当前浏览器上下文（profile 丢登录时救命）"""
        if not self.cookies_path:
            return 0
        cks = load_netscape_cookies(self.cookies_path, only_auth=True)
        if not cks:
            self.log(f"cookies 文件为空或不存在: {self.cookies_path}")
            return 0
        ok = 0
        for c in cks:
            try:
                ctx.add_cookies([c])
                ok += 1
            except Exception:
                pass
        self.log(f"已注入 cookies {ok}/{len(cks)} 条（来源 {os.path.basename(self.cookies_path)}）")
        return ok

    def detect_block(self, page):
        """区分「验证码」「登录墙」「风控文案」。返回 (kind, detail)。"""
        try:
            title = page.title() or ""
        except Exception:
            title = ""
        if "验证码" in title or "verify" in (page.url or "").lower():
            return "captcha", f"title={title[:40]}"
        try:
            txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        except Exception:
            txt = ""
        if "登录后即可搜索" in txt or "登录后查看" in txt:
            return "login_wall", "页面要求登录后才能搜索"
        for sig in ("请完成下列验证", "拖动滑块", "操作过于频繁", "访问频繁"):
            if sig in txt:
                return "risk_control", sig
        return "", ""

    def run(self, keyword):
        from playwright.sync_api import sync_playwright
        url = SEARCH_URL.format(kw=quote(keyword))
        self.log(f"打开搜索页 {url}")

        with sync_playwright() as p:
            ctx = self._launch(p)
            self._inject_cookies(ctx)
            page = ctx.new_page()
            page.on("response", self._on_response)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                self.log(f"页面加载超时（继续等懒加载）: {str(e)[:80]}")

            page.wait_for_timeout(random.randint(4000, 6000))

            kind, detail = self.detect_block(page)
            if kind:
                self.log(f"[WARN] 被拦截 kind={kind} detail={detail}")
                self.blocked = f"{kind}:{detail}"
                self._dump_page(page, keyword)
                # 登录墙：注入 cookies 后刷新一次再判定（sessionid 有效时可直接通过）
                if kind == "login_wall" and self.cookies_path:
                    self.log("登录墙 → 重新加载页面再判定")
                    try:
                        page.reload(wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(random.randint(4000, 6000))
                        kind2, detail2 = self.detect_block(page)
                        if not kind2:
                            self.blocked = ""
                            self.log("重新加载后通过登录墙")
                    except Exception as e:
                        self.log(f"reload 失败: {str(e)[:80]}")
            else:
                self.blocked = ""

            if not self.blocked:
                self._scroll_loop(page, keyword)

            # 指标缺失 → 页内 fetch 补采（借页面签名，不自己造）
            self._enrich_missing(page)

            try:
                titles = page.title()
            except Exception:
                titles = ""
            self.log(f"页面标题: {titles[:80]}")
            ctx.close()
        return self._build(keyword)

    def _dump_page(self, page, keyword):
        """把当前页面文本/URL 存档，便于判断是登录墙、验证码还是空结果"""
        try:
            os.makedirs(os.path.join("out", "debug"), exist_ok=True)
            txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            info = {"url": page.url, "title": page.title(), "text": txt[:6000]}
            fn = os.path.join("out", "debug",
                              f"page_{re.sub(r'[^0-9A-Za-z]', '_', keyword)}_{int(time.time())}.json")
            with open(fn, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=1)
            self.log(f"页面快照已存: {fn}  (url={page.url[:90]})")
        except Exception:
            pass

    def _scroll_loop(self, page, keyword):
        last, stable = 0, 0
        for i in range(self.max_scrolls):
            page.mouse.wheel(0, random.randint(900, 1500))
            page.wait_for_timeout(random.randint(1200, 2000))

            # DOM 兜底：拿 aweme_id
            try:
                hrefs = page.eval_on_selector_all(
                    "a[href*='/video/']",
                    "els => els.map(e => e.getAttribute('href'))")
                for h in hrefs:
                    m = re.search(r"/video/(\d{8,})", h or "")
                    if m:
                        v = m.group(1)
                        if v not in self.dom_ids:
                            self.dom_ids.append(v)
            except Exception:
                pass

            total = len(set(self.awemes) | set(self.dom_ids))
            if total >= self.limit:
                self.log(f"达到目标条数 {self.limit}（滚动 {i + 1} 次）")
                break
            if total == last:
                stable += 1
                if stable >= 3:
                    self.log(f"连续 3 次无新增，停止滚动（共 {total} 条）")
                    break
            else:
                stable = 0
            last = total
        self.log(f"滚动结束：接口 {len(self.awemes)} 条 / DOM {len(self.dom_ids)} 条")

    def _enrich_missing(self, page, max_fetch=25):
        """对缺指标的视频，用页内 fetch 调 detail 接口补齐（一次 evaluate 批量）"""
        need = []
        for vid in list(self.awemes.keys()):
            a = self.awemes[vid]
            st = a.get("statistics") or {}
            if not num(st.get("digg_count")):
                need.append(vid)
        if not need:
            for vid in self.dom_ids:
                if vid not in self.awemes:
                    need.append(vid)
        need = need[:max_fetch]
        if not need:
            return
        self.log(f"补采指标：{len(need)} 条（页内 fetch）")
        js = """
        async (ids) => {
            const out = [];
            for (const id of ids) {
                try {
                    const r = await fetch('/aweme/v1/web/aweme/detail/?aweme_id=' + id +
                        '&device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=1',
                        {headers: {'Referer': 'https://www.douyin.com/'}});
                    const j = await r.json();
                    if (j && j.aweme_detail) out.push({id: id, ok: true, d: j.aweme_detail});
                    else out.push({id: id, ok: false});
                } catch (e) { out.push({id: id, ok: false, err: String(e).slice(0,80)}); }
                await new Promise(r => setTimeout(r, 700 + Math.random() * 500));
            }
            return out;
        }
        """
        try:
            res = page.evaluate(js, need)
        except Exception as e:
            self.log(f"补采失败: {str(e)[:100]}")
            return
        ok = 0
        for item in res or []:
            if item.get("ok") and item.get("d"):
                self.awemes[item["id"]] = item["d"]
                ok += 1
        self.log(f"补采完成：成功 {ok}/{len(need)}")

    def _build(self, keyword):
        rows = []
        for rank, (vid, a) in enumerate(self.awemes.items(), start=1):
            if not vid:
                continue
            rows.append(normalize(a, keyword, rank))
        # DOM 里认出但没拿到详情的，保留占位（标 no_metrics，诚实呈现）
        have = {r["aweme_id"] for r in rows}
        for vid in self.dom_ids:
            if vid not in have:
                rows.append({
                    "keyword": keyword, "aweme_id": vid, "title": "(仅有链接，未取到指标)",
                    "author_name": "", "author_sec_uid": "", "author_fans": None,
                    "video_url": f"https://www.douyin.com/video/{vid}",
                    "publish_time": "", "create_ts": None, "duration_sec": None,
                    "play": None, "like": None, "comment": None, "collect": None,
                    "share": None, "search_rank": None,
                    "snapshot_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                })

        # 热度排序：有播放按播放，否则按点赞，再否则按评论
        has_play = any(r["play"] for r in rows)
        key = "play" if has_play else "like"
        rows.sort(key=lambda r: (r.get(key) or r.get("comment") or 0), reverse=True)
        for i, r in enumerate(rows, 1):
            r["hot_rank"] = i
            r["rank_basis"] = key if r.get(key) is not None else "no_metrics"
            r["metric_available"] = bool(r.get(key) or r.get("like"))
        return {"keyword": keyword, "rank_basis": key, "count": len(rows), "rows": rows}


# ---------------------------------------------------------------- 输出

def export(result, outdir):
    os.makedirs(outdir, exist_ok=True)
    kw = re.sub(r"[\\/:*?\"<>|]", "_", result["keyword"])
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(outdir, f"search_{kw}_{ts}")

    with open(base + ".jsonl", "w", encoding="utf-8") as f:
        for r in result["rows"]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    cols = ["hot_rank", "rank_basis", "search_rank", "title", "author_name", "author_fans",
            "play", "like", "comment", "collect", "share", "publish_time", "video_url", "aweme_id"]
    with open(base + ".csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in result["rows"]:
            w.writerow(r)

    lines = [f"# 关键词「{result['keyword']}」热度榜", "",
             f"- 采集时间：{datetime.datetime.now().astimezone().isoformat(timespec='seconds')}",
             f"- 排序依据：**{result['rank_basis']}**（{'播放量可得' if result['rank_basis'] == 'play' else '播放量不可得，降级为点赞'}）",
             f"- 条数：{result['count']}", "",
             "| # | 播放 | 点赞 | 评论 | 收藏 | 转发 | 标题 | 作者 | 链接 |",
             "|---|------|------|------|------|------|------|------|------|"]
    for r in result["rows"][:30]:
        def g(k):
            v = r.get(k)
            return "-" if v is None else (f"{v/10000:.1f}万" if v >= 10000 else str(v))
        lines.append(f"| {r['hot_rank']} | {g('play')} | {g('like')} | {g('comment')} | "
                     f"{g('collect')} | {g('share')} | {r['title'][:40]} | {r['author_name'][:12]} | "
                     f"[打开]({r['video_url']}) |")
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return base


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keyword", required=True)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--max-scrolls", type=int, default=40)
    ap.add_argument("--account", default="default", help="accounts/<name>/ 下的账号目录名")
    ap.add_argument("--root", default=r"D:\douyin-analyzer-pro", help="项目数据根目录")
    ap.add_argument("--profile", default="", help="显式指定 Chrome profile 目录（优先级高于 --account）")
    ap.add_argument("--cookies", default="", help="显式指定 cookies.txt（Netscape 格式）")
    ap.add_argument("--out", default="out")
    ap.add_argument("--headed", action="store_true", help="有头模式（无头被拦时用）")
    ap.add_argument("--auto-headed", action="store_true", help="无头采不到时自动重试有头")
    args = ap.parse_args()

    profile = args.profile or os.path.join(args.root, "accounts", args.account, "profile")
    cookies = args.cookies or os.path.join(args.root, "accounts", args.account, "cookies.txt")

    t0 = time.time()
    cr = SearchCrawler(profile, headed=args.headed, limit=args.limit,
                       max_scrolls=args.max_scrolls, cookies_path=cookies)
    result = cr.run(args.keyword)

    if (result["count"] == 0 or not result["rows"]) and args.auto_headed and not args.headed:
        cr.log("首轮 0 条，自动切有头重试")
        cr = SearchCrawler(profile, headed=True, limit=args.limit,
                           max_scrolls=args.max_scrolls, cookies_path=cookies)
        result = cr.run(args.keyword)

    base = export(result, args.out)

    # 原始响应留样（字段探测用）
    if cr.raw_payloads:
        probe = os.path.join(args.out, "probe")
        os.makedirs(probe, exist_ok=True)
        pf = os.path.join(probe, f"raw_{re.sub(r'[^0-9A-Za-z]', '_', args.keyword)}_{int(time.time())}.json")
        with open(pf, "w", encoding="utf-8") as f:
            json.dump(cr.raw_payloads, f, ensure_ascii=False)

    print("\n" + "=" * 70)
    print(f"关键词: {args.keyword}   条数: {result['count']}   排序依据: {result['rank_basis']}")
    print(f"耗时: {time.time() - t0:.1f}s   输出: {base}.jsonl/.csv/.md")
    if getattr(cr, "blocked", ""):
        print(f"[WARN] 风控: {cr.blocked}")
    print("=" * 70)
    for r in result["rows"][:20]:
        m = r.get("play") if r.get("play") else r.get("like")
        print(f"{r['hot_rank']:>2}. [{str(m or '-'):>8}] {r['title'][:38]:<40} {r['video_url']}")
    print("=" * 70)
    return 0 if result["count"] else 2


if __name__ == "__main__":
    sys.exit(main())
