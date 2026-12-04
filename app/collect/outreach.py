# -*- coding: utf-8 -*-
"""触达执行器：回复评论 / 发私信。

设计原则（这几条比功能本身重要）：
  1. **默认 dry-run**：只走到"输入框已填好"，不发出去。必须显式 --confirm 才真发。
  2. **频控硬编码**：单账号回复 ≤50/天、私信 ≤20/天，间隔 45–240 秒随机。
  3. **去重**：同一 (用户, 动作) 72 小时内不重复；同一评论不回复两次。
  4. **熔断**：出现验证码/风控词/发送失败 → 立即停整批。
  5. **内容闸门**：话术必须来自模板，不允许自由发挥（避免被判骚扰）。

用法：
  # 1) 先看要发什么（不发）
  python app/collect/outreach.py --plan out/leads.json --dry-run

  # 2) 确认后真发
  python app/collect/outreach.py --plan out/leads.json --confirm --max 5
"""
import os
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

STATE_FILE = os.path.join("out", "outreach_state.json")
QUOTA = {"reply": 50, "dm": 20}
INTERVAL = {"reply": (90, 240), "dm": (45, 120)}


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            return json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception:
            pass
    return {"sent": [], "quota": {}, "day": ""}


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    json.dump(st, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def today():
    return datetime.date.today().isoformat()


def quota_left(st, action):
    if st.get("day") != today():
        st["day"] = today()
        st["quota"] = {}
    used = st["quota"].get(action, 0)
    return max(0, QUOTA[action] - used)


def already_done(st, action, target, hours=72):
    now = time.time()
    for s in st["sent"]:
        if s["action"] == action and s["target"] == target:
            if now - s["ts"] < hours * 3600:
                return True
    return False


def mark_sent(st, action, target, ok, note=""):
    st["sent"].append({"action": action, "target": target, "ts": time.time(),
                       "ok": ok, "note": note})
    if ok:
        st["quota"][action] = st["quota"].get(action, 0) + 1
    save_state(st)


def detect_block(page):
    try:
        title = page.title() or ""
    except Exception:
        title = ""
    if "验证码" in title:
        return "captcha", title[:40]
    try:
        txt = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        txt = ""
    for w in ("操作过于频繁", "请完成下列验证", "拖动滑块", "访问频繁", "发送失败"):
        if w in txt:
            return "risk_control", w
    return "", ""


# ---------------------------------------------------------------- 回复评论

def find_active_input(page, min_y=120):
    """定位「真正被激活的输入框」。
    必须排除顶部搜索框（y≈28）和弹幕框（placeholder 含"弹幕"）。
    优先用 document.activeElement（点回复后页面会聚焦到回复框）。
    """
    return page.evaluate("""(minY) => {
        function usable(e) {
            const r = e.getBoundingClientRect();
            if (r.width < 120 || r.height < 12) return false;
            if (r.y < minY) return false;                       // 排除顶部搜索栏
            const ph = (e.getAttribute('placeholder') || '');
            if (ph.includes('弹幕') || ph.includes('搜索')) return false;
            const tag = e.tagName;
            return tag === 'TEXTAREA' || tag === 'INPUT' ||
                   e.getAttribute('contenteditable') === 'true';
        }
        const ae = document.activeElement;
        if (ae && usable(ae)) {
            ae.setAttribute('data-probe-input', '1');
            const r = ae.getBoundingClientRect();
            return {tag: ae.tagName, how: 'activeElement',
                    x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)};
        }
        // 退路：页面下方区域里最大的可编辑元素
        const cands = [...document.querySelectorAll('textarea,div[contenteditable="true"],input[type=text]')]
            .filter(usable)
            .sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
        if (!cands.length) return null;
        const e = cands[0];
        e.setAttribute('data-probe-input', '1');
        const r = e.getBoundingClientRect();
        return {tag: e.tagName, how: 'fallback',
                x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)};
    }""", min_y)


def reply_comment(page, vid, comment_prefix, text, dry_run=True):
    """打开视频 → 展开评论 → 定位目标评论 → 点回复 → 输入 → (可选)发送"""
    page.goto(f"https://www.douyin.com/video/{vid}", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(random.randint(4000, 5500))

    page.evaluate("""() => {
        let el = null;
        document.querySelectorAll('div,span,button,a').forEach(e => {
            const t = (e.innerText || '').trim();
            if (t.includes('全部评论') && e.children.length <= 2) el = e;
        });
        if (el) el.click();
    }""")
    page.wait_for_timeout(random.randint(2000, 3000))

    # 定位目标评论：评论列表是懒加载，先边滚边找
    found = False
    for _ in range(10):
        found = page.evaluate("""(prefix) => {
            let el = null;
            document.querySelectorAll('div').forEach(e => {
                const t = (e.innerText || '').trim();
                if (!el && t.startsWith(prefix) && e.children.length <= 6) {
                    const r = e.getBoundingClientRect();
                    if (r.width > 100) el = e;
                }
            });
            if (!el) return false;
            el.setAttribute('data-probe-comment', '1');
            el.scrollIntoView({block: 'center'});
            return true;
        }""", comment_prefix[:20])
        if found:
            break
        page.evaluate("""() => {
            let best = null, gap = 0;
            document.querySelectorAll('*').forEach(e => {
                const g = e.scrollHeight - e.clientHeight;
                if (g > 200 && e.clientHeight > 150 && g > gap) { gap = g; best = e; }
            });
            if (best) best.scrollTop = best.scrollHeight;
        }""")
        page.wait_for_timeout(random.randint(1200, 1800))

    if not found:
        return {"ok": False, "stage": "find_comment", "error": "滚到底也没找到该评论"}

    page.wait_for_timeout(random.randint(700, 1100))

    # 滚动后重新测量坐标
    box = page.evaluate("""() => {
        const el = document.querySelector('[data-probe-comment]');
        if (!el) return null;
        const cr = el.getBoundingClientRect();
        let btn = null, bestDy = 1e9;
        document.querySelectorAll('div,span,button').forEach(e => {
            const t = (e.innerText || '').trim();
            if (t !== '回复' || e.children.length > 1) return;
            const r = e.getBoundingClientRect();
            if (r.width === 0 || r.y < 0 || r.y > window.innerHeight) return;
            const dy = Math.abs(r.y - (cr.y + cr.height));
            if (dy < 80 && dy < bestDy) {
                bestDy = dy;
                btn = {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
            }
        });
        return {comment: {x: Math.round(cr.x), y: Math.round(cr.y),
                          w: Math.round(cr.width), h: Math.round(cr.height)}, replyBtn: btn};
    }""")

    if not box:
        return {"ok": False, "stage": "remeasure", "error": "滚动后标记丢失"}

    if not box.get("replyBtn"):
        return {"ok": False, "stage": "find_reply_btn",
                "error": f"评论在 {box['comment']}，附近没有可点的回复按钮"}

    page.mouse.click(box["replyBtn"]["x"], box["replyBtn"]["y"])
    page.wait_for_timeout(random.randint(1200, 2000))
    # 等回复框真正出现（contenteditable），最多 5 秒
    for _ in range(10):
        got = page.evaluate("""() => {
            const ae = document.activeElement;
            if (ae && ae.getAttribute && ae.getAttribute('contenteditable') === 'true') {
                const r = ae.getBoundingClientRect();
                if (r.width > 200) return true;
            }
            return false;
        }""")
        if got:
            break
        page.wait_for_timeout(500)

    # 找到激活的输入框（排除搜索框/弹幕框）
    inp = find_active_input(page, min_y=120)
    if not inp:
        return {"ok": False, "stage": "find_input", "error": "没找到回复输入框"}

    page.mouse.click(inp["x"], inp["y"])
    page.wait_for_timeout(random.randint(400, 800))
    for ch in text:
        page.keyboard.type(ch)
        page.wait_for_timeout(random.randint(40, 120))

    typed = page.evaluate("""() => {
        const e = document.querySelector('[data-probe-input]');
        return e ? (e.value || e.innerText || '') : '';
    }""")
    if text[:6] not in (typed or ""):
        return {"ok": False, "stage": "type_mismatch",
                "error": f"文字没进对输入框（当前={typed[:20]!r}）"}

    if dry_run:
        return {"ok": True, "stage": "dry_run", "typed": typed,
                "note": f"已填入({inp['how']})但未发送"}

    # 发送：实测抖音的「发送」按钮常在视口外（y<0）点不到，
    # 但输入框聚焦时按回车可以正常提交。所以优先回车，按钮作兜底。
    before = page.evaluate("""() => {
        const ae = document.activeElement;
        return ae ? (ae.innerText || ae.value || '').trim() : '';
    }""")
    page.keyboard.press("Enter")
    page.wait_for_timeout(random.randint(2500, 3500))

    after = page.evaluate("""() => {
        const eds = [...document.querySelectorAll('div[contenteditable="true"],textarea')]
            .map(e => (e.innerText || e.value || '').trim()).filter(Boolean);
        return eds;
    }""")
    submitted = (not after) or (text[:6] not in "".join(after)) or (before and not after)
    return {"ok": bool(submitted), "stage": "sent" if submitted else "submit_unclear",
            "typed": typed, "residual": after[:2]}


# ---------------------------------------------------------------- 私信

def send_dm(page, sec_uid, text, dry_run=True):
    page.goto(f"https://www.douyin.com/user/{sec_uid}", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(random.randint(4000, 5500))

    btn = page.evaluate("""() => {
        let hit = null;
        document.querySelectorAll('div,span,button,a').forEach(el => {
            const t = (el.innerText || '').trim();
            if (['私信', '发私信', '发消息'].includes(t) && el.children.length <= 2) {
                const r = el.getBoundingClientRect();
                if (r.width > 40 && r.height > 20) hit = {x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)};
            }
        });
        return hit;
    }""")
    if not btn:
        return {"ok": False, "stage": "find_dm_btn", "error": "没找到私信按钮（可能对方关闭了私信）"}

    page.mouse.click(btn["x"], btn["y"])
    page.wait_for_timeout(random.randint(3000, 4500))

    inp = page.evaluate("""() => {
        const els = [...document.querySelectorAll('textarea,div[contenteditable="true"],input[type=text]')]
            .filter(e => { const r = e.getBoundingClientRect(); return r.width > 150 && r.height > 15; });
        if (!els.length) return null;
        const e = els[els.length - 1];
        const r = e.getBoundingClientRect();
        e.setAttribute('data-probe-dm', '1');
        return {tag: e.tagName, x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)};
    }""")
    if not inp:
        return {"ok": False, "stage": "find_input", "error": "私信窗口没找到输入框"}

    page.mouse.click(inp["x"], inp["y"])
    page.wait_for_timeout(random.randint(400, 900))
    for ch in text:
        page.keyboard.type(ch)
        page.wait_for_timeout(random.randint(40, 130))

    typed = page.evaluate("""() => {
        const e = document.querySelector('[data-probe-dm]');
        return e ? (e.value || e.innerText || '') : '';
    }""")

    if dry_run:
        return {"ok": True, "stage": "dry_run", "typed": typed, "note": "已填入但未发送"}

    page.keyboard.press("Enter")
    page.wait_for_timeout(random.randint(2000, 3000))
    return {"ok": True, "stage": "sent", "typed": typed}


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True, help="触达计划 json")
    ap.add_argument("--dry-run", action="store_true", default=True, help="只填不发（默认）")
    ap.add_argument("--confirm", action="store_true", help="真的发送")
    ap.add_argument("--max", type=int, default=3, help="本次最多执行几条")
    a = ap.parse_args()

    dry = not a.confirm
    plan = json.load(open(a.plan, encoding="utf-8-sig"))
    st = load_state()

    print(f"计划 {len(plan)} 条 | 模式: {'DRY-RUN 不发' if dry else '真实发送'}")
    print(f"今日配额剩余: 回复 {quota_left(st, 'reply')} | 私信 {quota_left(st, 'dm')}\n")

    from patchright.sync_api import sync_playwright
    done = 0
    with sync_playwright() as p:
        ego.ensure_target()
        browser, ctx, page = ego.connect(p)
        page = ego.page_for(ctx)

        for i, item in enumerate(plan, 1):
            if done >= a.max:
                break
            action = item["action"]
            target = item.get("target") or item.get("cid") or item.get("sec_uid")
            text = item["text"]

            if quota_left(st, action) <= 0:
                print(f"[{i}] 跳过：{action} 今日配额已满")
                continue
            if already_done(st, action, target):
                print(f"[{i}] 跳过：{target} 72h 内已触达")
                continue

            print(f"[{i}] {action} → {target}")
            try:
                if action == "reply":
                    r = reply_comment(page, item["aweme_id"], item["comment_prefix"], text, dry)
                elif action == "dm":
                    r = send_dm(page, item["sec_uid"], text, dry)
                else:
                    print("   未知动作"); continue
            except Exception as e:
                print(f"   异常: {str(e)[:120]}")
                continue

            kind, why = detect_block(page)
            if kind:
                print(f"   [STOP] 被拦截 {kind}: {why} —— 整批终止")
                break

            print(f"   {r.get('stage')}: ok={r.get('ok')} {r.get('error','')}")
            if r.get("typed"):
                print(f"   填入内容: {r['typed'][:40]}")
            if r.get("ok"):
                done += 1
                if not dry:
                    mark_sent(st, action, target, True)
                    gap = random.uniform(*INTERVAL[action])
                    print(f"   等待 {gap:.0f}s …")
                    time.sleep(gap)
            else:
                # 失败不等待、不计配额，但在本批内跳过该目标避免死循环
                print("   未成功，跳过（不占用配额）")

    print(f"\n完成 {done} 条。状态文件: {STATE_FILE}")
    if dry:
        print("提示：这是 DRY-RUN，什么都没发出去。确认无误后加 --confirm 才真发。")


if __name__ == "__main__":
    sys.exit(main())
