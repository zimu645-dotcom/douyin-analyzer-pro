# -*- coding: utf-8 -*-
"""智能体：一句话驱动整个采集/分析/线索流程。

设计：
- 工具注册表 TOOLS（名字、描述、JSON Schema、是否需确认、处理函数）
- run(text, history) → 走 DeepSeek function calling，最多 4 轮
- 危险/花钱的操作（开始采集、删除、清空）不直接执行，返回 need_confirm
"""
import json
import os
import sys

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths
from kw import clip

MAX_ROUNDS = 4


# ---------------- 工具实现 ----------------
def _start_collect(args):
    from kw.api import KwStartJob, kw_start
    job = KwStartJob(
        keyword=args.get("keyword") or "",
        include=args.get("include") or [],
        sort=args.get("sort") or "relevance",
        duration=args.get("duration") or "all",
        publish=args.get("publish") or "all",
        limit=int(args.get("limit") or 100),
        max=int(args.get("max") or 10),
        comments=bool(args.get("comments", True)),
        decompose=bool(args.get("decompose", True)),
        vision=bool(args.get("vision", False)),
        rewrite=bool(args.get("rewrite", True)),
        analysis=bool(args.get("analysis", True)),
        author_works=bool(args.get("author_works", True)),
        force=bool(args.get("force", False)),
    )
    r = kw_start(job)
    if hasattr(r, "body"):
        try:
            return json.loads(r.body.decode("utf-8"))
        except Exception:
            return {"ok": False, "error": "启动返回无法解析"}
    return r


def _get_state(_args):
    from kw import state as kw_state
    st = kw_state.load()
    return {
        "state": st.get("state"), "message": st.get("message"),
        "percent": st.get("percent"), "counters": st.get("counters"),
        "keyword": st.get("keyword"), "run_id": st.get("run_id"),
        "stages": [{"name": s.get("name"), "status": s.get("status"),
                    "percent": s.get("percent")} for s in (st.get("stages") or [])],
    }


def _get_videos(args):
    from kw import store as kw_store
    d = kw_store.read_videos()
    items = d.get("items") or []
    n = int(args.get("limit") or 20)
    return {"total": len(items),
            "items": [{"aweme_id": v.get("aweme_id"), "title": (v.get("title") or "")[:60],
                       "author": v.get("author"), "like": v.get("like")} for v in items[:n]]}


def _get_leads(args):
    from kw import leads as leads_mod
    total, items, meta = leads_mod.snapshot(float(args.get("min_score") or 0), None)
    n = int(args.get("limit") or 10)
    return {"total": total, "items": [
        {"nickname": it.get("nickname"), "text": (it.get("text") or "")[:60],
         "score": it.get("score"), "intent": it.get("intent"),
         "video_title": (it.get("video_title") or "")[:40]} for it in items[:n]]}


def _run_leads(args):
    from kw import leads as leads_mod
    leads_mod.start_async(refresh=True, aweme_ids=None)
    return {"ok": True, "message": "已开始重算线索，稍后用 get_leads 查看"}


def _classify_authors(_args):
    from kw import classify
    return classify.classify(force=False)


def _list_authors(args):
    import json as _json
    f = os.path.join(paths.BASE, "data", "kw_authors.json")
    try:
        data = _json.load(open(f, encoding="utf-8")) or {}
    except Exception:
        data = {}
    out = []
    for uid, v in data.items():
        p = (v or {}).get("profile") or {}
        out.append({"nickname": p.get("nickname"), "category": (v or {}).get("category"),
                    "follower_count": p.get("follower_count"),
                    "works": len((v or {}).get("works") or [])})
    out.sort(key=lambda x: -(x.get("follower_count") or 0))
    n = int(args.get("limit") or 10)
    return {"total": len(out), "items": out[:n]}


def _delete(args):
    from kw import deleter
    return deleter.delete(args.get("what") or "videos", ids=args.get("ids") or [],
                          category=args.get("category") or None,
                          days=float(args.get("days") or 0),
                          all_flag=bool(args.get("all")),
                          keyword=args.get("keyword") or "")


def _storage(_args):
    from kw import storage
    s = storage.stats()
    return {k: v for k, v in s.items() if isinstance(v, dict)}


# ---------------- 工具表 ----------------
TOOLS = [
    {"name": "start_collect", "confirm": True,
     "desc": "按关键词开始一次采集（搜索→筛选→评论→拆解→博主）。会消耗时间和 API 额度。",
     "params": {"keyword": "关键词（必填）", "include": "标题/话题筛选词数组",
                "sort": "relevance|likes|latest", "limit": "搜索上限条数", "max": "处理视频数",
                "comments": "是否采评论", "decompose": "是否拆解", "vision": "是否画面分析",
                "rewrite": "是否润色", "analysis": "是否 AI 分析", "author_works": "是否采博主作品"},
     "fn": _start_collect},
    {"name": "get_state", "confirm": False, "desc": "查看当前采集进度与计数",
     "params": {}, "fn": _get_state},
    {"name": "get_videos", "confirm": False, "desc": "查看已采集的视频列表",
     "params": {"limit": "返回条数"}, "fn": _get_videos},
    {"name": "get_leads", "confirm": False, "desc": "查看评论线索（潜在客户）",
     "params": {"min_score": "最低分", "limit": "返回条数"}, "fn": _get_leads},
    {"name": "run_leads", "confirm": True, "desc": "重新跑一遍线索筛选（调用大模型，花钱）",
     "params": {}, "fn": _run_leads},
    {"name": "classify_authors", "confirm": True, "desc": "让大模型给博主分类（花钱）",
     "params": {}, "fn": _classify_authors},
    {"name": "list_authors", "confirm": False, "desc": "查看博主列表及分类",
     "params": {"limit": "返回条数"}, "fn": _list_authors},
    {"name": "delete_data", "confirm": True,
     "desc": "删除数据（视频/评论/报告/博主/线索）",
     "params": {"what": "videos|comments|reports|authors|leads", "all": "是否全删",
                "category": "按分类", "keyword": "按关键词", "days": "只删 N 天前"},
     "fn": _delete},
    {"name": "storage_stats", "confirm": False, "desc": "查看各类数据占用",
     "params": {}, "fn": _storage},
]

_BY_NAME = {t["name"]: t for t in TOOLS}


def specs():
    """转成 OpenAI function calling 的 tools 结构"""
    out = []
    for t in TOOLS:
        props = {}
        for k, d in (t.get("params") or {}).items():
            typ = "boolean" if d.startswith("是否") else (
                "number" if ("条数" in d or d.startswith("最低") or "N 天" in d) else "string")
            if k in ("include", "ids"):
                typ = "array"
            if typ == "array":
                props[k] = {"type": "array", "items": {"type": "string"}, "description": d}
            else:
                props[k] = {"type": typ, "description": d}
        out.append({"type": "function", "function": {
            "name": t["name"], "description": t["desc"],
            "parameters": {"type": "object", "properties": props,
                           "required": [] if t["name"] != "start_collect" else ["keyword"]}}})
    return out


SYSTEM = """你是抖音采集分析系统的操作助手。用户用一句话描述需求，你调用工具去完成。

规则：
1. 只能通过工具操作，不要编造数据。
2. 涉及「开始采集 / 重算线索 / 分类 / 删除」这类耗时或花钱的操作，先调用工具（系统会要求用户确认），不要自己臆测结果。
3. 回答用简体中文，简短直接，附上关键数字。
4. 用户问进度就用 get_state；问数据就用 get_videos / get_leads / list_authors。
5. 如果参数不全（比如没说关键词），直接问一句，不要猜。"""


# ---------------- 调用大模型 ----------------
def _llm(conf, messages, tools):
    import urllib.request
    import urllib.error

    base = (conf.get("base_url") or "").rstrip("/")
    if not base or not conf.get("key"):
        return None, "未配置可用模型（rewrite.primary）"
    payload = {"model": conf.get("model"), "messages": messages,
               "tools": tools, "tool_choice": "auto", "temperature": 0.2}
    req = urllib.request.Request(base, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + conf["key"]},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        return None, f"HTTP {e.code}: {clip(body, 160)}"
    except Exception as e:
        return None, f"{type(e).__name__}: {clip(e, 160)}"


def _conf():
    from kw import leads
    return leads.lead_conf()


def run(text, history=None, auto_confirm=False):
    """返回 {ok, reply, actions[], need_confirm?}"""
    conf = _conf()
    msgs = [{"role": "system", "content": SYSTEM}]
    for h in (history or [])[-8:]:
        role = h.get("role")
        if role in ("user", "assistant") and h.get("content"):
            msgs.append({"role": role, "content": h["content"][:2000]})
    msgs.append({"role": "user", "content": text})

    actions = []
    for _ in range(MAX_ROUNDS):
        data, err = _llm(conf, msgs, specs())
        if err:
            return {"ok": False, "error": err, "actions": actions}
        try:
            msg = (data.get("choices") or [{}])[0].get("message") or {}
        except Exception:
            return {"ok": False, "error": "模型返回格式异常", "actions": actions}

        calls = msg.get("tool_calls") or []
        if not calls:
            return {"ok": True, "reply": (msg.get("content") or "").strip(), "actions": actions}

        msgs.append({"role": "assistant", "content": msg.get("content") or "",
                     "tool_calls": calls})

        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            spec = _BY_NAME.get(name)
            if not spec:
                result = {"ok": False, "error": f"未知工具 {name}"}
            elif spec.get("confirm") and not auto_confirm:
                # 需要用户确认：直接把待办返回给前端
                return {"ok": True, "need_confirm": {"tool": name, "args": args,
                                                    "desc": spec["desc"]},
                        "reply": f"要执行「{spec['desc']}」，参数：{json.dumps(args, ensure_ascii=False)}。确认吗？",
                        "actions": actions}
            else:
                try:
                    result = spec["fn"](args)
                except Exception as e:
                    result = {"ok": False, "error": f"{type(e).__name__}: {clip(e)}"}
            actions.append({"tool": name, "args": args, "result": result})
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or name,
                         "content": json.dumps(result, ensure_ascii=False)[:4000]})

    return {"ok": True, "reply": "已执行，但轮次用尽。", "actions": actions}


def confirm(tool, args):
    """用户点了确认 → 真正执行"""
    spec = _BY_NAME.get(tool or "")
    if not spec:
        return {"ok": False, "error": f"未知工具 {tool}"}
    try:
        return {"ok": True, "result": spec["fn"](args or {})}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {clip(e)}"}
