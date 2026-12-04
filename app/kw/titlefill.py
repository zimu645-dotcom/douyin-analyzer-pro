# -*- coding: utf-8 -*-
"""补标题：对索引里缺标题的视频，用详情接口回填一次。"""
import os
import sys
import json
from concurrent.futures import ThreadPoolExecutor, as_completed

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (_APP, os.path.join(_APP, "collect")):
    if p not in sys.path:
        sys.path.insert(0, p)

from kw import store


def fill_missing(limit=200, workers=3):
    idx = store.read_video_index()
    comments = store.read_comments(None, 0, 10 ** 9)
    items = comments[1] if isinstance(comments, tuple) else (comments or [])
    need = []
    seen = set()
    for c in items:
        aid = str(c.get("aweme_id") or "")
        if not aid or aid in seen:
            continue
        seen.add(aid)
        if (idx.get(aid) or {}).get("title"):
            continue
        need.append(aid)
    need = need[:limit]
    if not need:
        return {"ok": True, "filled": 0, "missing": 0}

    import detail as D
    sess = D.get_session()
    filled = 0
    fails = []

    def one(aid):
        try:
            ok, res = D.fetch_detail(aid, sess)
            if not ok:
                return aid, None
            meta = D.normalize(res)
            return aid, meta
        except Exception as e:
            return aid, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, a) for a in need]
        for fut in as_completed(futs):
            aid, meta = fut.result()
            if meta and meta.get("desc"):
                idx[aid] = {"title": (meta.get("desc") or "").strip(),
                            "author": meta.get("author_name") or "",
                            "url": meta.get("video_url") or f"https://www.douyin.com/video/{aid}"}
                filled += 1
            else:
                fails.append(aid)

    try:
        import paths
        f2 = os.path.join(paths.BASE, "data", "kw_video_index.json")
        tmp = f2 + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False)
        os.replace(tmp, f2)
    except Exception:
        pass
    return {"ok": True, "filled": filled, "failed": len(fails), "missing": len(need) - filled}


if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    r = fill_missing(limit=lim)
    print(json.dumps(r, ensure_ascii=False))
