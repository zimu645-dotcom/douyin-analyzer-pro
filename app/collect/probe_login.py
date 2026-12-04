# -*- coding: utf-8 -*-
"""登录态探针：打开抖音首页/搜索页，判断当前 profile 是否已登录、搜索是否被登录墙拦截。

用法：
  python app/collect/probe_login.py --account default
  python app/collect/probe_login.py --account testacc
"""
import os
import sys
import json
import time
import argparse

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ARGS = ["--disable-blink-features=AutomationControlled", "--mute-audio"]

SIGNALS = {
    "login_modal": "登录后即可搜索更多精彩视频",
    "scan_login": "扫码登录",
    "captcha": "拖动滑块",
}


def probe(profile, headed=True, keyword="减脂餐"):
    from playwright.sync_api import sync_playwright
    from urllib.parse import quote
    out = {"profile": profile, "steps": []}
    with sync_playwright() as p:
        ctx = None
        for ch in ("chrome", "msedge"):
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=profile, headless=not headed, channel=ch,
                    args=ARGS, viewport={"width": 1440, "height": 900},
                    user_agent=UA, locale="zh-CN", timezone_id="Asia/Shanghai")
                out["channel"] = ch
                break
            except Exception as e:
                out["launch_error"] = str(e)[:200]
        if ctx is None:
            return out

        # cookie 概览
        try:
            cks = ctx.cookies("https://www.douyin.com")
            names = sorted({c["name"] for c in cks})
            out["cookie_count"] = len(cks)
            out["cookie_names"] = names
            sid = next((c for c in cks if c["name"] == "sessionid"), None)
            if sid:
                exp = sid.get("expires")
                out["sessionid_expires"] = (
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exp)) if exp and exp > 0 else "session")
        except Exception as e:
            out["cookie_error"] = str(e)[:120]

        page = ctx.new_page()

        # 1) 首页
        try:
            page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(4000)
            txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            out["steps"].append({
                "step": "home", "url": page.url, "title": page.title()[:60],
                "has_login_btn": "登录" in txt,
                "has_user_menu": ("我的" in txt and "登录" not in txt[:400]),
                "text_head": txt[:300].replace("\n", " | "),
            })
        except Exception as e:
            out["steps"].append({"step": "home", "error": str(e)[:150]})

        # 2) 搜索页
        try:
            page.goto(f"https://www.douyin.com/search/{quote(keyword)}?type=video",
                      wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)
            txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            links = page.eval_on_selector_all(
                "a[href*='/video/']", "els => els.length")
            out["steps"].append({
                "step": "search", "url": page.url, "title": page.title()[:60],
                "video_links": links,
                "text_len": len(txt),
                "hits": {k: (v in txt) for k, v in SIGNALS.items()},
                "text_tail": txt[-400:].replace("\n", " | "),
            })
        except Exception as e:
            out["steps"].append({"step": "search", "error": str(e)[:150]})

        try:
            out["page_title_final"] = page.title()
        except Exception:
            pass
        ctx.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="default")
    ap.add_argument("--root", default=r"D:\douyin-analyzer-pro")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--keyword", default="减脂餐")
    a = ap.parse_args()
    profile = os.path.join(a.root, "accounts", a.account, "profile")
    if not os.path.isdir(profile):
        print(f"profile 不存在: {profile}")
        return 1
    res = probe(profile, headed=not a.headless, keyword=a.keyword)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    os.makedirs("out", exist_ok=True)
    fn = os.path.join("out", f"probe_login_{a.account}.json")
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
