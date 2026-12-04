# -*- coding: utf-8 -*-
"""ego (lite) 浏览器接入层：Playwright/patchright 通过 CDP 接管真实 ego 浏览器。

为什么这么做（相对"启动 Chromium + 注入 cookie"）：
  1. 登录态天然存在 ego 的 User Data 里，不用导出/导入 cookie，不会出现配对错乱
  2. 指纹就是真实浏览器指纹（UA-CH / WebGL / 屏幕 / 时区全真实），不会自相矛盾
  3. CDP 连接不改变已运行浏览器的任何设置，不需要每次重启浏览器

用法：
  python app/collect/ego.py launch            # 启动 ego（带 CDP 端口，专用 profile）
  python app/collect/ego.py launch --open https://www.douyin.com/
  python app/collect/ego.py status            # 看 CDP 是否在线
  python app/collect/ego.py login             # 打开抖音并轮询登录状态
  python app/collect/ego.py probe             # 指纹自检
"""
import os
import sys
import json
import time
import argparse
import subprocess
import urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

EGO_EXE = r"C:\Program Files\Citro Labs\ego lite\Application\ego.exe"
DEFAULT_PORT = 9333
DEFAULT_PROFILE = r"D:\douyin-analyzer-pro\browser\ego-profile"


# ------------------------------------------------------------------ 基础

def cdp_version(port=DEFAULT_PORT, timeout=3):
    """CDP 在线则返回 /json/version 内容，否则 None"""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/version",
                                     headers={"Host": f"127.0.0.1:{port}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def is_up(port=DEFAULT_PORT):
    return cdp_version(port) is not None


def launch(port=DEFAULT_PORT, profile=DEFAULT_PROFILE, open_url="", wait=25):
    """启动 ego（若已在跑则直接复用）。返回 (ok, detail)"""
    if is_up(port):
        return True, f"已有 ego 在 {port} 端口可用，直接复用"
    if not os.path.exists(EGO_EXE):
        return False, f"ego.exe 不存在: {EGO_EXE}"
    os.makedirs(profile, exist_ok=True)
    args = [EGO_EXE,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--restore-last-session=false"]
    if open_url:
        args.append(open_url)
    try:
        subprocess.Popen(args, close_fds=True)
    except Exception as e:
        return False, f"启动失败: {e}"

    # 等 CDP 起来（ego 首次启动较慢，最多 wait 秒）
    for _ in range(wait * 4):
        time.sleep(0.25)
        if is_up(port):
            return True, f"ego 已启动，CDP 端口 {port}，profile={profile}"
    return False, f"ego 已拉起但 {wait}s 内 CDP 未就绪（可能被安全软件拦截或端口占用）"


def ensure_target(port=DEFAULT_PORT):
    """浏览器里一个页面都没有时，Playwright 的 connect_over_cdp 会报
    'Browser.setDownloadBehavior: Browser context management is not supported'。
    所以连接前先确保至少有一个 target。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
            targets = json.loads(r.read().decode("utf-8"))
        pages = [t for t in targets if t.get("type") == "page"]
        if pages:
            return True
        # 新版本 Chrome 要求用 PUT 创建标签页
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank",
                                     method="PUT")
        with urllib.request.urlopen(req, timeout=5):
            pass
        return True
    except Exception:
        return False


def connect(pw, port=DEFAULT_PORT):
    """返回 (browser, context, page)；复用已有 context，不新建用户配置"""
    ensure_target(port)
    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    return browser, ctx, page


def new_page(ctx):
    return ctx.new_page()


def page_for(ctx, home="https://www.douyin.com/", prefer=None):
    """挑一个**抖音**页面给采集器用；没有就新开一个。

    绝不复用用户正在看的其他标签页（比如本机控制台 http://127.0.0.1:8321），
    否则采集会把用户的界面导航走，看起来像"页面被劫持"。

    prefer: 可选，要求 URL 里包含的片段（如 "/video/"）
    """
    pages = list(ctx.pages)
    for pg in pages:
        u = pg.url or ""
        if "douyin.com" not in u:
            continue
        if prefer and prefer not in u:
            continue
        return pg
    pg = ctx.new_page()
    try:
        pg.goto(home, wait_until="domcontentloaded", timeout=30000)
    except Exception:
        pass
    return pg


# ------------------------------------------------------------------ 登录状态

LOGIN_HINT = "登录后即可搜索"
LOGIN_MARKERS = ("登录", "扫码登录", "获取验证码")


def page_login_state(page):
    """返回 dict: {logged_in, reason}"""
    try:
        txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return {"logged_in": False, "reason": "无法读取页面"}
    if "退出登录" in txt or "我的主页" in txt:
        return {"logged_in": True, "reason": "页面出现用户菜单"}
    if LOGIN_HINT in txt or "扫码登录" in txt:
        return {"logged_in": False, "reason": "出现登录墙/扫码面板"}
    # 顶部有"登录"按钮且没有用户菜单 → 未登录
    try:
        has_login_btn = page.evaluate(
            """() => {
                const t = document.body ? document.body.innerText.slice(0, 300) : '';
                return t.includes('登录');
            }""")
    except Exception:
        has_login_btn = False
    if has_login_btn:
        return {"logged_in": False, "reason": "顶部存在登录入口"}
    return {"logged_in": True, "reason": "未发现登录入口（推断已登录）"}


def wait_login(page, timeout=300, interval=3):
    """轮询直到登录成功或超时"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = page_login_state(page)
        if st["logged_in"]:
            return True, st
        time.sleep(interval)
    return False, page_login_state(page)


# ------------------------------------------------------------------ 指纹自检

FP_JS = """() => ({
    ua: navigator.userAgent,
    webdriver: navigator.webdriver,
    platform: navigator.platform,
    langs: navigator.languages,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
    cores: navigator.hardwareConcurrency,
    mem: navigator.deviceMemory,
    screen: [screen.width, screen.height],
    dpr: window.devicePixelRatio,
    brands: (navigator.userAgentData && navigator.userAgentData.brands) || null,
    mobile: (navigator.userAgentData && navigator.userAgentData.mobile),
    webgl: (() => { try {
        const c = document.createElement('canvas').getContext('webgl');
        const d = c.getExtension('WEBGL_debug_renderer_info');
        return c.getParameter(d.UNMASKED_RENDERER_WEBGL);
    } catch (e) { return 'n/a'; } })(),
    plugins: navigator.plugins.length,
    cookieEnabled: navigator.cookieEnabled
})"""


def probe(port=DEFAULT_PORT):
    from patchright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser, ctx, page = connect(p, port)
        fp = page.evaluate(FP_JS)
        fp["contexts"] = len(browser.contexts)
        fp["pages"] = len(ctx.pages)
        return fp


# ------------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["launch", "status", "login", "probe", "open"])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--open", default="")
    ap.add_argument("--url", default="https://www.douyin.com/")
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    if a.cmd == "status":
        v = cdp_version(a.port)
        print(json.dumps({"port": a.port, "online": bool(v),
                          "browser": (v or {}).get("Browser"),
                          "ua": (v or {}).get("User-Agent")},
                         ensure_ascii=False, indent=1))
        return 0 if v else 2

    if a.cmd in ("launch", "open"):
        ok, detail = launch(a.port, a.profile, open_url=a.open or a.url)
        print(("[OK] " if ok else "[FAIL] ") + detail)
        return 0 if ok else 1

    if a.cmd == "probe":
        ok, detail = launch(a.port, a.profile)
        if not ok:
            print("[FAIL]", detail)
            return 1
        print(json.dumps(probe(a.port), ensure_ascii=False, indent=1))
        return 0

    if a.cmd == "login":
        ok, detail = launch(a.port, a.profile, open_url=a.url)
        if not ok:
            print("[FAIL]", detail)
            return 1
        from patchright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser, ctx, page = connect(p, a.port)
            st = page_login_state(page)
            print("当前状态:", json.dumps(st, ensure_ascii=False))
            if st["logged_in"]:
                print("[OK] 已是登录态，无需扫码")
                return 0
            print(f"请在 ego 窗口里完成登录（最长等 {a.timeout}s）…")
            ok2, st2 = wait_login(page, timeout=a.timeout)
            print(("登录成功: " if ok2 else "等待超时: ") + json.dumps(st2, ensure_ascii=False))
            return 0 if ok2 else 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
