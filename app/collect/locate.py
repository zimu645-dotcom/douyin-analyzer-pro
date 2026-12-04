# -*- coding: utf-8 -*-
"""在 ego 浏览器里把某条评论滚到眼前并高亮。

用途：线索页点「定位评论」→ 打开抖音视频页 → 展开评论区 → 找到这条评论 →
滚动到可视区 → 描边高亮。用户自己就能看到上下文。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


JS_FIND = r"""
(needle) => {
  const norm = (s) => (s || '')
      .replace(/\[[^\]]{1,10}\]/g, '')   // 去掉 [热化了] 这类表情标记
      .replace(/\s+/g, '').trim();
  const n = norm(needle);
  if (!n) return null;
  let best = null, bestLen = 1e9;
  const all = document.querySelectorAll('div,span,p');
  for (const el of all) {
    const t = norm(el.innerText);
    if (!t || t.length > 600) continue;
    if (t.indexOf(n) < 0) continue;
    // 越小越接近"这条评论本身"
    if (t.length < bestLen) { best = el; bestLen = t.length; }
  }
  if (!best) return null;
  best.scrollIntoView({block: 'center'});
  // 向上找一个像"评论卡片"的容器再高亮，视觉更明显
  let box = best;
  for (let i = 0; i < 5 && box.parentElement; i++) {
    const p = box.parentElement;
    if (p.offsetHeight > 60 && p.offsetHeight < 420) box = p; else break;
  }
  box.style.outline = '2px solid #34d399';
  box.style.outlineOffset = '2px';
  box.style.borderRadius = '10px';
  box.style.background = 'rgba(52,211,153,.10)';
  box.style.transition = 'background .3s';
  setTimeout(() => { box.style.background = 'transparent'; }, 4000);
  const r = box.getBoundingClientRect();
  return {ok: true, x: Math.round(r.x), y: Math.round(r.y),
          h: Math.round(r.height), text: norm(box.innerText).slice(0, 80)};
}
"""


JS_EXPAND = r"""
(needle) => {
  const norm = (s) => (s || '')
      .replace(/\[[^\]]{1,10}\]/g, '')
      .replace(/\s+/g, '').trim();
  const n = norm(needle);
  if (!n) return false;
  let best = null, bestLen = 1e9;
  for (const el of document.querySelectorAll('div,span,p')) {
    const t = norm(el.innerText);
    if (!t || t.length > 600 || t.indexOf(n) < 0) continue;
    if (t.length < bestLen) { best = el; bestLen = t.length; }
  }
  if (!best) return false;
  let box = best;
  for (let i = 0; i < 6 && box.parentElement; i++) box = box.parentElement;
  const cands = box.querySelectorAll('span,div,button,a');
  for (const b of cands) {
    const tx = (b.innerText || '').trim();
    if (/展开\d*条?回复/.test(tx)) { b.click(); return true; }
  }
  return false;
}
"""


def _wait_comments(page, timeout=18):
    """等评论区真正渲染出来（懒加载，可能要十几秒）"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            ok = page.evaluate(
                "() => { const t = document.body.innerText || ''; "
                "return t.indexOf('回复') >= 0 || t.indexOf('全部评论') >= 0; }")
        except Exception:
            ok = False
        if ok:
            return True
        page.wait_for_timeout(500)
    return False


def _wheel(page, dy=800):
    """在评论区位置用滚轮滚（虚拟列表只认滚轮/触摸）"""
    try:
        vp = page.viewport_size or {"width": 1440, "height": 900}
        page.mouse.move(vp["width"] * 0.42, vp["height"] * 0.55)
        page.mouse.wheel(0, dy)
    except Exception:
        try:
            page.evaluate("() => window.scrollBy(0, 700)")
        except Exception:
            pass


def _expand_visible(page):
    """把当前可见的「展开N条回复」都点开"""
    try:
        return page.evaluate(r"""() => {
            let n = 0;
            document.querySelectorAll('span,div,button,a').forEach(e => {
                const t = (e.innerText || '').trim();
                if (/^展开\d*条?回复$/.test(t) && e.children.length <= 1) { e.click(); n++; }
            });
            return n;
        }""")
    except Exception:
        return 0


def locate(aweme_id, text, cid="", nickname="", parent_text="", timeout=45):
    """返回 {ok, found, url, detail, needle}"""
    import ego
    from patchright.sync_api import sync_playwright
    from comment import open_all_comments

    import re as _re

    def _clean(t):
        t = _re.sub(r"\[[^\]]{1,10}\]", "", t or "")
        return _re.sub(r"\s+", "", t).strip()

    base = _clean(text)
    needles = []
    for n in (16, 10, 6):
        if len(base) >= n:
            needles.append(base[:n])
    if base and base not in needles:
        needles.append(base)
    if not needles and (nickname or "").strip():
        needles = [nickname.strip()[:8]]
    if not needles:
        return {"ok": False, "found": False, "detail": "没有评论文本可供定位"}

    url = f"https://www.douyin.com/video/{aweme_id}"
    t0 = time.time()

    def _find(page, kw):
        try:
            return page.evaluate(JS_FIND, kw)
        except Exception:
            return None

    try:
        with sync_playwright() as p:
            b, ctx, _pg = ego.connect(p)
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)

            ready = _wait_comments(page, timeout=18)
            open_all_comments(page)
            page.wait_for_timeout(1000)

            # 楼中楼：先把父评论的回复展开
            if (parent_text or "").strip():
                pneedle = _clean(parent_text)[:12]
                for _ in range(8):
                    if not pneedle:
                        break
                    try:
                        done = page.evaluate(JS_EXPAND, pneedle)
                    except Exception:
                        done = False
                    if done:
                        page.wait_for_timeout(1200)
                        break
                    _wheel(page, 600)
                    page.wait_for_timeout(500)

            hit = None
            rounds = 0
            while time.time() - t0 < timeout:
                rounds += 1
                for kw in needles:
                    hit = _find(page, kw)
                    if hit:
                        break
                if hit:
                    break
                if rounds % 3 == 0:
                    _expand_visible(page)
                _wheel(page, 850)
                page.wait_for_timeout(600)

            try:
                page.bring_to_front()
            except Exception:
                pass

            if hit:
                return {"ok": True, "found": True, "url": url,
                        "detail": f"已定位到评论（滚了 {rounds} 屏）",
                        "hit": hit, "needle": needles[0],
                        "elapsed": round(time.time() - t0, 1)}
            return {"ok": True, "found": False, "url": url,
                    "needle": needles[0],
                    "detail": ("评论区已打开，但这条评论在很靠后的位置没滚到"
                               if ready else "评论区没加载出来（可能需要重新登录或页面被限流）"),
                    "elapsed": round(time.time() - t0, 1)}
    except Exception as e:
        return {"ok": False, "found": False, "url": url,
                "needle": needles[0], "detail": f"{type(e).__name__}: {str(e)[:140]}"}


if __name__ == "__main__":
    import json
    if len(sys.argv) < 3:
        print("用法: python locate.py <aweme_id> <评论文本>")
        sys.exit(2)
    print(json.dumps(locate(sys.argv[1], sys.argv[2]), ensure_ascii=False, indent=1))
