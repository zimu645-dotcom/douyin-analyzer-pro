# -*- coding: utf-8 -*-
"""博主自动分类：名字 + 简介 + 近期作品标题 → 大模型判断赛道。

分类不写死：模型可以复用已有分类，也可以新建（如「示例品类」「测评」「AI 工具」）。
结果写回 data/kw_authors.json 的 category 字段。
"""
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths
from kw import clip

AUTHORS_FILE = os.path.join(paths.BASE, "data", "kw_authors.json")
BATCH = 8
LOCK_NAME = "classify"


def _load():
    try:
        with open(AUTHORS_FILE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save(data):
    try:
        tmp = AUTHORS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, AUTHORS_FILE)
    except Exception:
        pass


def _conf():
    """复用线索筛选的模型配置（DeepSeek），没有就退回改写主引擎"""
    from kw import leads
    return leads.lead_conf()


def _payload(uid, node):
    p = node.get("profile") or {}
    works = [str((w or {}).get("title") or "")[:40] for w in (node.get("works") or [])[:6]]
    return {
        "sec_uid": uid,
        "昵称": p.get("nickname") or "",
        "简介": (p.get("signature") or "")[:80],
        "作品标题": works,
    }


SYSTEM = "你是抖音内容运营专家，擅长根据账号名称、简介和作品标题判断博主所属赛道。"

PROMPT = """下面是 {n} 个抖音博主的信息。请为每个博主判断一个**内容分类**。

要求：
1. 分类用 2-6 个汉字，例如：示例品类、家具、AI、测评、生活、旅游、美食、母婴、数码、穿搭、剧情、三农、知识科普……
2. **优先复用已有分类**：{existing}
3. 如果没有合适的可以**新建分类**（同样 2-6 字），不要硬套。
4. 判断主要看：昵称关键词、简介里的自我定位、作品标题的内容主题。
5. 实在无法判断就用「其他」。

只输出 JSON 数组，不要解释，格式：
[{{"sec_uid":"...","category":"示例品类","reason":"简介写示例品类源头工厂，作品多为示例商品"}}]

博主列表：
{items}
"""


def _call(conf, system, user, timeout=120, max_tokens=2000):
    from kw import leads
    return leads._call_llm(conf, system, user, timeout=timeout, max_tokens=max_tokens)


def _parse(raw):
    if not raw:
        return []
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    for x in arr if isinstance(arr, list) else []:
        if not isinstance(x, dict):
            continue
        uid = str(x.get("sec_uid") or "").strip()
        cat = str(x.get("category") or "").strip()[:12]
        if uid and cat:
            out.append({"sec_uid": uid, "category": cat,
                        "reason": str(x.get("reason") or "")[:80]})
    return out


def classify(force=False, on_progress=None):
    """给未分类的博主打标签。返回 {ok, total, done, categories{}}"""
    data = _load()
    if not data:
        return {"ok": False, "error": "还没有博主数据"}

    todo = []
    for uid, node in data.items():
        if not (node.get("profile") or {}).get("nickname"):
            continue
        if not force and (node.get("category") or "").strip():
            continue
        todo.append(uid)

    if not todo:
        cats = {}
        for node in data.values():
            c = (node.get("category") or "").strip()
            if c:
                cats[c] = cats.get(c, 0) + 1
        return {"ok": True, "total": len(data), "done": 0, "cached": True, "categories": cats}

    conf = _conf()
    existing = sorted({(n.get("category") or "").strip() for n in data.values()
                       if (n.get("category") or "").strip()})
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    done = 0
    errors = []

    def run_batch(ids):
        items = [_payload(u, data[u]) for u in ids]
        user = PROMPT.format(n=len(items),
                             existing=("、".join(existing[:20]) or "（暂无）"),
                             items=json.dumps(items, ensure_ascii=False, indent=1))
        try:
            ok, raw = _call(conf, SYSTEM, user)
            if not ok:
                return [{"_error": f"模型调用失败: {str(raw)[:80]}"}]
            parsed = _parse(raw)
            if not parsed:
                return [{"_error": f"返回无法解析: {str(raw)[:80]}"}]
            return parsed
        except Exception as e:
            return [{"_error": f"{type(e).__name__}: {clip(e)}"}]

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(run_batch, b) for b in batches]
        for fut in as_completed(futs):
            res = fut.result()
            for r in res:
                if r.get("_error"):
                    errors.append(r["_error"])
                    continue
                uid = r["sec_uid"]
                if uid in data:
                    data[uid]["category"] = r["category"]
                    data[uid]["category_reason"] = r.get("reason") or ""
                    data[uid]["classified_at"] = time.strftime("%Y-%m-%d %H:%M")
                    done += 1
            if on_progress:
                try:
                    on_progress(done, len(todo))
                except Exception:
                    pass

    _save(data)
    cats = {}
    for node in data.values():
        c = (node.get("category") or "").strip()
        if c:
            cats[c] = cats.get(c, 0) + 1
    return {"ok": True, "total": len(data), "done": done,
            "categories": cats, "errors": errors[:5]}


if __name__ == "__main__":
    force = "--force" in sys.argv
    r = classify(force=force, on_progress=lambda d, t: print(f"  {d}/{t}", flush=True))
    print(json.dumps(r, ensure_ascii=False, indent=1))
