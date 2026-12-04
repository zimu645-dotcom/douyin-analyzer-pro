# -*- coding: utf-8 -*-
"""数据删除：按模块删（视频/评论/报告/博主），支持按 id / 分类 / 时间。

对应「每个模块自己带删除」，而不是集中放在设置页。
"""
import glob
import json
import os
import time

import paths

DATA = os.path.join(paths.BASE, "data")
OUT = os.path.join(paths.BASE, "out")
VIDEOS = os.path.join(DATA, "kw_videos.json")
COMMENTS = os.path.join(DATA, "kw_comments.jsonl")
AUTHORS = os.path.join(DATA, "kw_authors.json")
LEADS = os.path.join(DATA, "kw_leads.json")
# 报告可能在新旧两个目录（历史 CLI 跑在 app/out/decompose）
REPORT_DIRS = [
    os.path.join(OUT, "decompose"),
    os.path.join(paths.BASE, "app", "out", "decompose"),
]
REPORT_DIR = REPORT_DIRS[0]
MEDIA_DIR = os.path.join(OUT, "media")
AUDIO_DIR = os.path.join(OUT, "audio")


def _load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(p, obj):
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:
        pass


def _drop_files(vids):
    """删掉这些视频的媒体 + 报告"""
    freed = 0
    for vid in vids:
        targets = [(MEDIA_DIR, ".mp4"), (AUDIO_DIR, ".m4a")]
        for rd in REPORT_DIRS:
            targets.append((rd, ".json"))
            targets.append((rd, ".md"))
        for d, ext in targets:
            p = os.path.join(d, f"{vid}{ext}")
            if os.path.exists(p):
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except Exception:
                    pass
    return freed


def _rewrite_jsonl(path, keep_fn):
    """按 keep_fn 过滤重写 jsonl，返回 (保留, 删除)"""
    keep, drop = [], 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if keep_fn(o):
                    keep.append(line)
                else:
                    drop += 1
    except FileNotFoundError:
        return 0, 0
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for line in keep:
            f.write(line + "\n")
    os.replace(tmp, path)
    return len(keep), drop


def clear_all():
    """清空所有业务数据（视频/评论/报告/博主/线索/媒体/索引）"""
    freed = 0
    n = {"videos": 0, "comments": 0, "reports": 0, "authors": 0, "index": 0}

    data = _load_json(VIDEOS, {})
    n["videos"] = len(data.get("items") or [])
    data["items"] = []
    data["filtered"] = 0
    _save_json(VIDEOS, data)

    try:
        cnt = 0
        with open(COMMENTS, encoding="utf-8") as f:
            for _ in f:
                cnt += 1
        n["comments"] = cnt
        freed += os.path.getsize(COMMENTS)
        os.remove(COMMENTS)
    except Exception:
        pass

    reps = []
    for rd in REPORT_DIRS:
        for ext in ("*.json", "*.md"):
            reps += glob.glob(os.path.join(rd, ext))
    for p in reps:
        try:
            freed += os.path.getsize(p)
            os.remove(p)
        except Exception:
            pass
    n["reports"] = len(reps)

    adata = _load_json(AUTHORS, {})
    n["authors"] = len(adata)
    _save_json(AUTHORS, {})

    for f in (LEADS, os.path.join(DATA, "kw_video_index.json")):
        try:
            if os.path.exists(f):
                freed += os.path.getsize(f)
                os.remove(f)
                if f.endswith("video_index.json"):
                    n["index"] = 1
        except Exception:
            pass

    for d, ext in ((MEDIA_DIR, "*.mp4"), (AUDIO_DIR, "*.m4a")):
        for p in glob.glob(os.path.join(d, ext)):
            try:
                freed += os.path.getsize(p)
                os.remove(p)
            except Exception:
                pass

    return {"ok": True, "cleared": n, "bytes": freed}


def delete(what, ids=None, category=None, days=0, all_flag=False, keyword="", also_comments=False):
    """what: videos|comments|reports|authors|leads|media
    ids: aweme_id 列表（videos/comments/reports/media）或 sec_uid 列表（authors）
    """
    ids = [str(x) for x in (ids or []) if str(x).strip()]
    cutoff = 0
    try:
        d = float(days or 0)
        if d > 0:
            cutoff = time.time() - d * 86400
    except Exception:
        cutoff = 0

    # 分类 → sec_uid 集合
    cat_uids = None
    if category:
        adata = _load_json(AUTHORS, {})
        cat_uids = {uid for uid, n in adata.items()
                    if str((n or {}).get("category") or "") == category}

    kw = (keyword or "").strip().lower()

    def _vid_ok(vid):
        if ids and vid not in ids:
            return False
        if kw:
            # 关键词匹配标题（读报告 meta.desc 或 videos 列表标题）
            hit = False
            for rd in REPORT_DIRS:
                rp = os.path.join(rd, f"{vid}.json")
                if not os.path.exists(rp):
                    continue
                try:
                    r = json.load(open(rp, encoding="utf-8"))
                    meta = r.get("meta") or {}
                    if kw in str(meta.get("desc") or "").lower():
                        hit = True
                except Exception:
                    pass
                break
            if not hit:
                vd = _load_json(VIDEOS, {})
                for v in (vd.get("items") or []):
                    if str(v.get("aweme_id")) == vid and kw in str(v.get("title") or "").lower():
                        hit = True
                        break
            if not hit:
                return False
        if cat_uids is not None:
            found = False
            for rd in REPORT_DIRS:
                rp = os.path.join(rd, f"{vid}.json")
                if not os.path.exists(rp):
                    continue
                try:
                    r = json.load(open(rp, encoding="utf-8"))
                    found = True
                    if str(((r.get("meta") or {}).get("author_sec_uid") or "")) not in cat_uids:
                        return False
                except Exception:
                    return False
                break
            if not found:
                return False
        if cutoff:
            stamps = []
            time_targets = [(MEDIA_DIR, ".mp4")] + [(rd, ".json") for rd in REPORT_DIRS]
            for d, ext in time_targets:
                p = os.path.join(d, f"{vid}{ext}")
                if os.path.exists(p):
                    stamps.append(os.path.getmtime(p))
            # cutoff = 现在 - N 天：早于 cutoff 才是「N 天前」的文件
            # 比 cutoff 新的文件不删（原来的判断写反了，会误删最近数据）
            if stamps and max(stamps) >= cutoff:
                return False
        return True

    result = {"ok": True, "what": what, "deleted": {}, "bytes": 0}

    if what in ("videos", "reports", "media"):
        # 计算目标视频集合
        if what == "videos":
            data = _load_json(VIDEOS, {})
            items = data.get("items") or []
            keep = [v for v in items if not (all_flag or _vid_ok(str(v.get("aweme_id"))))]
            data["items"] = keep
            data["filtered"] = len(keep)
            _save_json(VIDEOS, data)
            result["deleted"]["videos"] = len(items) - len(keep)

            # 级联：这些视频的评论也删掉，否则线索还会把它们算回来
            removed_ids = {str(v.get("aweme_id")) for v in items} - \
                          {str(v.get("aweme_id")) for v in keep}

            def keep_comment(o):
                return str(o.get("aweme_id") or "") not in removed_ids
            kept_c, dropped_c = _rewrite_jsonl(COMMENTS, keep_comment)
            if dropped_c:
                result["deleted"]["comments"] = dropped_c
            # 线索缓存必然失效
            try:
                if os.path.exists(LEADS):
                    os.remove(LEADS)
                    result["deleted"]["leads_cache"] = 1
            except Exception:
                pass

        # 报告/媒体文件
        vids = []
        for rd in REPORT_DIRS:
            for p in glob.glob(os.path.join(rd, "*.json")):
                vid = os.path.splitext(os.path.basename(p))[0]
                if all_flag or (what != "videos" and _vid_ok(vid)):
                    vids.append(vid)
        if what == "media":
            for d, ext in ((MEDIA_DIR, ".mp4"), (AUDIO_DIR, ".m4a")):
                for p in glob.glob(os.path.join(d, "*" + ext)):
                    vid = os.path.splitext(os.path.basename(p))[0]
                    if all_flag or _vid_ok(vid):
                        vids.append(vid)
        if vids:
            result["bytes"] += _drop_files(sorted(set(vids)))
            result["deleted"][what + "_files"] = len(set(vids))

    elif what == "comments":
        def keep_fn(o):
            vid = str(o.get("aweme_id") or "")
            if all_flag:
                return False
            if kw and kw not in str(o.get("text") or "").lower():
                return True
            return not _vid_ok(vid)
        kept, dropped = _rewrite_jsonl(COMMENTS, keep_fn)
        result["deleted"]["comments"] = dropped
        result["kept"] = kept
        # 评论变了 → 线索缓存失效
        try:
            if os.path.exists(LEADS):
                os.remove(LEADS)
                result["deleted"]["leads_cache"] = 1
        except Exception:
            pass

    elif what == "authors":
        data = _load_json(AUTHORS, {})
        before = len(data)
        if all_flag:
            data = {}
        else:
            for uid in list(data.keys()):
                if ids and uid not in ids:
                    continue
                if kw:
                    prof = (data.get(uid) or {}).get("profile") or {}
                    hay = (str(prof.get("nickname") or "") + " " +
                           str(prof.get("signature") or "")).lower()
                    if kw not in hay:
                        continue
                if cat_uids is not None and uid not in cat_uids:
                    continue
                data.pop(uid, None)
        _save_json(AUTHORS, data)
        result["deleted"]["authors"] = before - len(data)

    elif what == "leads":
        try:
            os.remove(LEADS)
        except Exception:
            pass
        result["deleted"]["leads_cache"] = 1
        # 线索是从评论推出来的：要彻底消失必须删评论
        if also_comments:
            def keep_fn(o):
                vid = str(o.get("aweme_id") or "")
                if all_flag:
                    return False
                if kw and kw not in str(o.get("text") or "").lower():
                    return True
                return not _vid_ok(vid)
            kept, dropped = _rewrite_jsonl(COMMENTS, keep_fn)
            result["deleted"]["comments"] = dropped
            result["kept"] = kept

    else:
        return {"ok": False, "error": f"未知类型 {what}"}

    return result
