# -*- coding: utf-8 -*-
"""存储管理：媒体文件自动/手动清理。

- 拆解完成后默认删除 mp4 / m4a（keep_media=true 才留）
- 手动清理支持：按类型（视频/音频/报告/评论/博主）、按时间（N 天前）、按博主分类
"""
import json
import os
import shutil
import sys
import time

import paths

MEDIA_DIR = os.path.join(paths.BASE, "out", "media")
AUDIO_DIR = os.path.join(paths.BASE, "out", "audio")
# 历史 CLI 跑出来的媒体在 app/out 下，清理时也要覆盖，否则会一直堆积
MEDIA_DIRS = [MEDIA_DIR, os.path.join(paths.BASE, "app", "out", "media")]
AUDIO_DIRS = [AUDIO_DIR, os.path.join(paths.BASE, "app", "out", "audio")]
REPORT_DIR = os.path.join(paths.BASE, "out", "decompose")
REPORT_DIRS = [REPORT_DIR, os.path.join(paths.BASE, "app", "out", "decompose")]
AUTHORS_FILE = os.path.join(paths.BASE, "data", "kw_authors.json")


def _size(path):
    try:
        return os.path.getsize(path)
    except Exception:
        return 0


def _dirs():
    return {"media": MEDIA_DIR, "audio": AUDIO_DIR, "reports": REPORT_DIR}


def _report_files():
    """两个报告目录的全部文件"""
    out = []
    for rd in REPORT_DIRS:
        try:
            for fn in os.listdir(rd):
                p = os.path.join(rd, fn)
                if os.path.isfile(p):
                    out.append((rd, fn))
        except Exception:
            continue
    return out


def auto_clean_media(vid):
    """拆解完删掉这个视频的 mp4 / m4a（新旧两个目录都清），返回删掉的字节数"""
    freed = 0
    targets = [(d, ".mp4") for d in MEDIA_DIRS] + [(d, ".m4a") for d in AUDIO_DIRS]
    for d, ext in targets:
        p = os.path.join(d, f"{vid}{ext}")
        if os.path.exists(p):
            freed += _size(p)
            try:
                os.remove(p)
            except Exception:
                pass
    return freed


def stats():
    """各类数据的占用与条目数"""
    out = {}
    for key, d in _dirs().items():
        n, total = 0, 0
        if key == "reports":
            for rd, fn in _report_files():
                n += 1
                total += _size(os.path.join(rd, fn))
            out[key] = {"files": n, "bytes": total}
            continue
        try:
            for fn in os.listdir(d):
                p = os.path.join(d, fn)
                if os.path.isfile(p):
                    n += 1
                    total += _size(p)
        except Exception:
            pass
        out[key] = {"files": n, "bytes": total}

    for key, path in (("comments", os.path.join(paths.BASE, "data", "kw_comments.jsonl")),
                      ("authors", AUTHORS_FILE),
                      ("leads", os.path.join(paths.BASE, "data", "kw_leads.json")),
                      ("videos", os.path.join(paths.BASE, "data", "kw_videos.json"))):
        out[key] = {"files": 1 if os.path.exists(path) else 0, "bytes": _size(path)}

    out["total_bytes"] = sum(v["bytes"] for v in out.values() if isinstance(v, dict))
    return out


def list_files(kind, older_than_days=0, category=None):
    """列出可删文件。kind: media|audio|reports|all"""
    kinds = ["media", "audio", "reports"] if kind in (None, "", "all") else [kind]
    cutoff = 0
    try:
        d = float(older_than_days or 0)
        if d > 0:
            cutoff = time.time() - d * 86400
    except Exception:
        cutoff = 0

    cat_uids = None
    if category:
        try:
            data = json.load(open(AUTHORS_FILE, encoding="utf-8"))
            cat_uids = {uid for uid, n in data.items()
                        if str((n or {}).get("category") or "") == category}
        except Exception:
            cat_uids = set()

    out = []
    for k in kinds:
        d = _dirs().get(k)
        if not d:
            continue
        if k == "reports":
            for rd, fn in _report_files():
                p = os.path.join(rd, fn)
                st = os.stat(p)
                if cutoff and st.st_mtime > cutoff:
                    continue
                out.append({"kind": "reports", "name": fn,
                            "vid": os.path.splitext(fn)[0], "bytes": st.st_size,
                            "dir": rd,
                            "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
            continue
        try:
            for fn in os.listdir(d):
                p = os.path.join(d, fn)
                if not os.path.isfile(p):
                    continue
                st = os.stat(p)
                if cutoff and st.st_mtime > cutoff:
                    continue
                vid = os.path.splitext(fn)[0]
                if cat_uids is not None:
                    # 按分类删：只删属于该分类博主的视频（先查报告里的作者）
                    if not _vid_in_category(vid, cat_uids):
                        continue
                out.append({"kind": k, "name": fn, "vid": vid,
                            "bytes": st.st_size,
                            "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
        except Exception:
            continue
    out.sort(key=lambda x: -x["bytes"])
    return out


def _vid_in_category(vid, cat_uids):
    """判断某个视频是否属于给定博主集合（读报告里的 author_sec_uid）"""
    try:
        rp = os.path.join(REPORT_DIR, f"{vid}.json")
        if os.path.exists(rp):
            r = json.load(open(rp, encoding="utf-8"))
            return str(((r.get("meta") or {}).get("author_sec_uid") or "")) in cat_uids
    except Exception:
        pass
    return False


def clean(kind="all", older_than_days=0, category=None, dry_run=False):
    """删除匹配的文件，返回 {deleted, bytes, items}"""
    items = list_files(kind, older_than_days, category)
    total = sum(x["bytes"] for x in items)
    if dry_run:
        return {"ok": True, "dry_run": True, "count": len(items), "bytes": total,
                "items": items[:100]}
    n = 0
    for it in items:
        p = os.path.join(it.get("dir") or _dirs()[it["kind"]], it["name"])
        try:
            os.remove(p)
            n += 1
        except Exception:
            pass
    return {"ok": True, "count": n, "bytes": total, "items": items[:100]}


def categories():
    """已有博主分类 → [{category, authors}]"""
    try:
        data = json.load(open(AUTHORS_FILE, encoding="utf-8"))
    except Exception:
        return []
    c = {}
    for n in data.values():
        k = str((n or {}).get("category") or "").strip()
        if k:
            c[k] = c.get(k, 0) + 1
    return [{"category": k, "authors": v} for k, v in sorted(c.items(), key=lambda x: -x[1])]
