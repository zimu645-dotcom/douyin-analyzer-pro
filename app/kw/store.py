# -*- coding: utf-8 -*-
"""数据落盘与查询：videos / comments / reports。

路径全部相对 paths.BASE 的绝对路径（worker 的 CWD 是 app/，不能用相对路径）。
"""
import os
import sys
import re
import json
import time
import glob

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths

BASE = paths.BASE
DATA_DIR = paths.DATA_DIR
VIDEOS_FILE = os.path.join(DATA_DIR, "kw_videos.json")
COMMENTS_FILE = os.path.join(DATA_DIR, "kw_comments.jsonl")
RUN_DIR = os.path.join(BASE, "out")

# 拆解报告目录：新流程写 BASE/out/decompose；历史 CLI 跑出来的可能在 app/out/decompose
REPORT_DIRS = [
    os.path.join(BASE, "out", "decompose"),
    os.path.join(BASE, "app", "out", "decompose"),
]

VIDEO_FIELDS = ("aweme_id", "title", "author", "author_sec_uid", "author_fans", "like", "comment",
                "collect", "share", "publish_time", "duration_sec", "url", "hashtags")

COMMENT_FIELDS = ("cid", "parent_cid", "level", "aweme_id", "text", "like",
                  "publish_time", "nickname", "uid", "sec_uid")


def _ensure(path):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def _write_json(path, obj):
    _ensure(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------- 视频列表 ----------------

def write_videos(items, terms=None, keyword="", run_id=None, filtered=None):
    """筛选后的视频列表 → data/kw_videos.json（前端画表格用）"""
    obj = {
        "ok": True, "keyword": keyword, "run_id": run_id,
        "items": list(items or []), "filtered": int(filtered if filtered is not None
                                                    else len(items or [])),
        "terms": list(terms or []),
        "updated": time.time(),
    }
    _write_json(VIDEOS_FILE, obj)
    return obj


VIDEO_INDEX_FILE = os.path.join(DATA_DIR, "kw_video_index.json")


def write_video_index(items):
    """把见过的视频（标题/作者/链接）并进长期索引，跨运行不丢"""
    if not items:
        return 0
    try:
        with open(VIDEO_INDEX_FILE, encoding="utf-8") as f:
            idx = json.load(f) or {}
    except Exception:
        idx = {}
    n = 0
    for v in items:
        aid = str(v.get("aweme_id") or "")
        if not aid:
            continue
        old = idx.get(aid) or {}
        title = (v.get("title") or "").strip() or old.get("title") or ""
        if not title:
            continue
        idx[aid] = {
            "title": title,
            "author": v.get("author") or old.get("author") or "",
            "url": v.get("url") or old.get("url") or f"https://www.douyin.com/video/{aid}",
        }
        n += 1
    try:
        tmp = VIDEO_INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False)
        os.replace(tmp, VIDEO_INDEX_FILE)
    except Exception:
        pass
    return n


def read_video_index():
    try:
        with open(VIDEO_INDEX_FILE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def read_videos():
    try:
        with open(VIDEOS_FILE, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return {"ok": True, "items": [], "filtered": 0, "terms": []}
    if not isinstance(obj, dict):
        return {"ok": True, "items": [], "filtered": 0, "terms": []}
    obj.setdefault("items", [])
    return obj


# ---------------- 评论 ----------------

def append_comments(items):
    """追加写 kw_comments.jsonl（一行一条，含楼中楼）"""
    if not items:
        return 0
    _ensure(COMMENTS_FILE)
    n = 0
    with open(COMMENTS_FILE, "a", encoding="utf-8") as f:
        for c in items:
            try:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
                n += 1
            except Exception:
                continue
        f.flush()
    return n


def comment_index():
    """{aweme_id: 已有评论条数}：用于跳过重复劳动 + 汇报已有数量"""
    idx = {}
    try:
        with open(COMMENTS_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    aid = json.loads(line).get("aweme_id")
                except Exception:
                    continue
                if aid:
                    aid = str(aid)
                    idx[aid] = idx.get(aid, 0) + 1
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return idx


def comment_aweme_ids():
    """已抓过评论的 aweme_id 集合（用于跳过重复劳动）"""
    return set(comment_index().keys())


def drop_comments(aweme_id):
    """force 重抓前先删掉该视频的旧评论，避免同一 cid 重复入库"""
    if not os.path.exists(COMMENTS_FILE):
        return 0
    aid = str(aweme_id)
    kept, dropped = [], 0
    try:
        with open(COMMENTS_FILE, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    if str(json.loads(s).get("aweme_id")) == aid:
                        dropped += 1
                        continue
                except Exception:
                    pass
                kept.append(s)
        if dropped:
            tmp = COMMENTS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(kept) + ("\n" if kept else ""))
            os.replace(tmp, COMMENTS_FILE)
    except Exception:
        return 0
    return dropped


def read_comments(aweme_id=None, offset=0, limit=200):
    """按视频过滤 + 分页；返回 (总数, 当前页条目)"""
    offset = max(0, int(offset or 0))
    limit = max(1, min(int(limit or 200), 2000))
    total, page = 0, []
    try:
        with open(COMMENTS_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    c = json.loads(line)
                except Exception:
                    continue
                if aweme_id and str(c.get("aweme_id")) != str(aweme_id):
                    continue
                if total >= offset and len(page) < limit:
                    page.append({k: c.get(k) for k in COMMENT_FIELDS})
                total += 1
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return total, page


# ---------------- 拆解报告 ----------------

def _report_dirs():
    return [d for d in REPORT_DIRS if os.path.isdir(d)]


def _report_summary(path):
    """把一个报告 JSON 压成列表项；文件坏了返回 None"""
    try:
        with open(path, encoding="utf-8") as f:
            r = json.load(f)
    except Exception:
        return None
    if not isinstance(r, dict):
        return None
    meta = r.get("meta") or {}
    analysis = r.get("analysis") or {}
    aid = str(r.get("aweme_id") or os.path.splitext(os.path.basename(path))[0])
    return {
        "aweme_id": aid,
        "title": (meta.get("desc") or "")[:200],
        "author": meta.get("author_name") or "",
        "like": meta.get("like"),
        "comment": meta.get("comment"),
        "duration_sec": meta.get("duration_sec"),
        "has_speech": bool(r.get("has_speech")),
        "summary": (analysis.get("summary") or "")[:300],
        "chars": len(r.get("transcript") or ""),
        "ok": bool(r.get("ok", True)),
        "finished_at": r.get("decomposed_at") or "",
        "_mtime": os.path.getmtime(path),
    }


def list_reports():
    """扫 out/decompose/*.json → 摘要列表（同 aweme_id 保留最新）"""
    newest = {}
    for d in _report_dirs():
        for path in glob.glob(os.path.join(d, "*.json")):
            item = _report_summary(path)
            if not item:
                continue
            aid = item["aweme_id"]
            if aid not in newest or item["_mtime"] > newest[aid]["_mtime"]:
                newest[aid] = item
    items = sorted(newest.values(), key=lambda x: x["_mtime"], reverse=True)
    for it in items:
        it.pop("_mtime", None)
    return items


def get_report(aweme_id):
    """取完整报告（新目录优先），找不到返回 None"""
    aid = re.sub(r"[^0-9A-Za-z_\-]", "", str(aweme_id or ""))
    if not aid:
        return None
    best, best_mtime = None, -1
    for d in REPORT_DIRS:
        path = os.path.join(d, f"{aid}.json")
        if not os.path.exists(path):
            continue
        try:
            mtime = os.path.getmtime(path)
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception:
            continue
        if mtime > best_mtime:
            best, best_mtime = obj, mtime
    return best


# ---------------- 运行结果（兼容老的 /api/keyword/last） ----------------

def write_run_file(result):
    """把整次运行结果写一份到 out/keyword_run_<ts>.json"""
    try:
        os.makedirs(RUN_DIR, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        path = os.path.join(RUN_DIR, f"keyword_run_{ts}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        return path
    except Exception:
        return None
