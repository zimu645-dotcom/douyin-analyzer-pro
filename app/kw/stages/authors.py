# -*- coding: utf-8 -*-
"""阶段：博主信息（资料 + 作品列表）。

只依赖筛选结果；与评论、拆解并行跑。
产出 data/kw_authors.json：{sec_uid: {profile..., works:[...]}}
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import paths
from kw import clip, ensure_collect_path
from kw.context import StageResult

STAGE = "authors"
OUT = os.path.join(paths.BASE, "data", "kw_authors.json")


def _load():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save(data):
    try:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        tmp = OUT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OUT)
    except Exception:
        pass


def run(ctx):
    ctx.stage_start(STAGE, "抓博主信息")
    picked = ctx.results.get("filter") or []
    if not picked:
        ctx.stage_done(STAGE, "没有视频，跳过")
        return StageResult(True, {"authors": 0}, data={})

    ensure_collect_path()
    try:
        import detail as D
    except Exception as e:
        err = f"detail 加载失败: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    # 去重：一个博主只抓一次
    uids = []
    for v in picked:
        u = str(v.get("author_sec_uid") or "")
        if u and u not in uids:
            uids.append(u)
    if not uids:
        ctx.stage_done(STAGE, "没有博主 ID", counters={"authors": 0})
        return StageResult(True, {"authors": 0}, data={})

    ctx.log("info", f"⑥ 博主信息：{len(uids)} 个博主（资料 + 作品）", STAGE)
    sess = ctx.session()
    cache = _load()
    works_n = 0
    ok_n = 0
    lock = __import__("threading").Lock()

    def _one(uid):
        if ctx.check_cancel():
            return None
        item = {"profile": None, "works": [], "error": None}
        try:
            ok, p = D.fetch_profile(uid, sess)
            if ok:
                item["profile"] = p
            else:
                item["error"] = str(p)[:120]
            time.sleep(0.3)
            # 是否采集作品列表（采集台开关）
            want_works = bool((ctx.options or {}).get("author_works", True))
            if not want_works:
                item["works"] = []
                item["works_total"] = 0
                item["works_has_more"] = False
                item["works_skipped"] = True
                return uid, item
            lim = 50
            try:
                lim = max(10, min(300, int((ctx.options or {}).get("author_works_limit") or 50)))
            except Exception:
                pass
            w = D.fetch_all_works(uid, sess, limit=lim)
            ws = w.get("items") or []
            item["works"] = ws
            item["works_total"] = w.get("total")
            item["works_has_more"] = w.get("has_more")
            # 作品合计：给博主排序/筛选用
            agg = {"like": 0, "comment": 0, "collect": 0, "share": 0}
            for x in ws:
                for k in agg:
                    try:
                        agg[k] += int(x.get(k) or 0)
                    except Exception:
                        pass
            item["works_agg"] = agg
        except Exception as e:
            item["error"] = f"{type(e).__name__}: {clip(e)}"
        return uid, item

    from concurrent.futures import ThreadPoolExecutor as _TP
    with _TP(max_workers=3) as ex:
        futs = [ex.submit(_one, u) for u in uids]
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            if not r:
                continue
            uid, item = r
            with lock:
                ok_n += 1 if item.get("profile") else 0
                works_n += len(item.get("works") or [])
                item["run_id"] = getattr(ctx, "run_id", "") or ""
                item["keyword"] = getattr(ctx, "keyword", "") or ""
                cache[uid] = item
            ctx.progress(STAGE, min(99.0, i / max(len(uids), 1) * 100.0),
                         message=f"博主 {i}/{len(uids)}：{(item.get('profile') or {}).get('nickname') or uid[:8]}")
            name = (item.get("profile") or {}).get("nickname") or uid[:8]
            ctx.log("ok" if item.get("profile") else "warn",
                    f"   {name} 资料{'✅' if item.get('profile') else '❌'} 作品 {len(item.get('works') or [])} 条", STAGE)

    _save(cache)

    # 自动分类（大模型判断赛道，可新建分类）
    if (ctx.options or {}).get("auto_classify", True):
        try:
            from kw import classify as cl
            ctx.log("info", "   正在让大模型分类博主…", STAGE)
            cr = cl.classify(force=False)
            cats = cr.get("categories") or {}
            if cats:
                top = "、".join(f"{k} {v}" for k, v in sorted(cats.items(), key=lambda x: -x[1])[:6])
                ctx.log("ok", f"   分类完成：{top}", STAGE)
                ctx.emit.emit("authors_classified", categories=cats, done=cr.get("done") or 0)
            if cr.get("errors"):
                ctx.log("warn", f"   分类有 {len(cr['errors'])} 个错误：{cr['errors'][0]}", STAGE)
        except Exception as e:
            ctx.log("warn", f"   自动分类失败: {clip(e)}", STAGE)

    ctx.emit.emit("authors_done", total=len(uids), ok=ok_n, works=works_n)
    ctx.stage_done(STAGE, f"博主信息完成：{ok_n}/{len(uids)}，作品 {works_n} 条",
                   counters={"authors": ok_n})
    return StageResult(True, {"authors": ok_n, "works": works_n}, data=cache)
