# -*- coding: utf-8 -*-
"""关键词采集 API 路由（挂到 main.py 的 FastAPI 上）。

契约见 docs/ui-contract.md：
    POST /api/kw/start        启动
    POST /api/kw/stop         停止
    GET  /api/kw/state        状态（含 stage / percent / stages[]）
    GET  /api/kw/videos       筛选后的视频
    GET  /api/kw/comments     评论（按视频 + 分页）
    GET  /api/kw/reports      拆解报告摘要列表
    GET  /api/kw/report/{id}  完整报告
    GET  /api/kw/logs         日志
    GET  /api/kw/leads        评论线索（潜在客户 + 需求）
    POST /api/kw/leads/run    后台跑一次线索筛选
    GET  /api/kw/leads/state  线索筛选进度
    POST /api/keyword         老接口兼容（内部转发到新逻辑）
"""
import os
import sys
import json

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Union, List, Optional

import tasks
from kw import clip, ensure_collect_path
from kw import state as kw_state
from kw import store as kw_store
from kw import leads as leads_mod
from kw.events import Emitter, read_logs

router = APIRouter()


class KwStartJob(BaseModel):
    keyword: str = ""
    # 契约是数组，老调用方传的是字符串；两种都接
    include: Optional[Union[List[str], str]] = None
    sort: str = "relevance"
    duration: str = "all"      # all | under1 | 1to5 | over5
    publish: str = "all"       # all | day | week | half_year
    limit: int = 100
    max: int = 10
    comments: bool = True
    decompose: bool = True
    vision: bool = False
    rewrite: bool = True
    analysis: bool = True
    force: bool = False
    author_works: bool = True
    author_works_limit: int = 50


def _normalize_include(value):
    """'示例商品 示例品类' / ['示例商品','示例品类'] → ['示例商品','示例品类']"""
    if not value:
        return []
    if isinstance(value, str):
        import re
        return [p for p in re.split(r"[,，\s]+", value) if p.strip()]
    return [str(x).strip() for x in value if str(x).strip()]


def _start(keyword, options):
    """启动关键词任务：校验 → 建 run_id → spawn worker"""
    import time
    kw = (keyword or "").strip()
    if not kw:
        return JSONResponse({"ok": False, "error": "关键词不能为空"}, status_code=400)
    if tasks.kw_alive():
        return JSONResponse({"ok": False, "error": "已有任务在运行"}, status_code=409)

    run_id = time.strftime("%Y%m%d_%H%M%S")
    opts = dict(options)
    # run_id 只用于传给 worker，不写进状态文件的 options（options 保持纯业务参数）
    worker_opts = dict(opts, run_id=run_id)
    try:
        kw_state.clear_cancel()
        # 运行前重置状态：前端刷新立刻能看到干净的 running
        st = kw_state.load()
        st.update({
            "state": "running", "run_id": run_id, "keyword": kw,
            "options": opts, "started_at": kw_state.now_iso(),
            "finished_at": None, "message": "启动中…", "stage": None,
            "percent": 0, "counters": {k: 0 for k in kw_state.COUNTER_KEYS},
            "stages": [{"name": n, "status": "pending", "percent": 0, "counters": {}}
                       for n in ("search", "filter", "comments", "decompose")],
        })
        kw_state.save(st)
        tasks.spawn(["keyword", kw, json.dumps(worker_opts, ensure_ascii=False)])
    except Exception as e:
        err = f"{type(e).__name__}: {clip(e)}"
        kw_state.save(dict(kw_state.load(), state="error", message=f"启动失败: {err}"))
        return JSONResponse({"ok": False, "error": f"启动失败: {err}"}, status_code=500)
    return {"ok": True, "run_id": run_id}


@router.post("/api/kw/start")
def kw_start(job: KwStartJob):
    opts = {
        "include": _normalize_include(job.include),
        "sort": job.sort or "relevance",
        "duration": job.duration or "all",
        "publish": job.publish or "all",
        "limit": int(job.limit or 100),
        "max": int(job.max or 10),
        "comments": bool(job.comments),
        "decompose": bool(job.decompose),
        "vision": bool(job.vision),
        "rewrite": bool(job.rewrite),
        "analysis": bool(job.analysis),
        "force": bool(job.force),
        "author_works": bool(job.author_works),
        "author_works_limit": int(job.author_works_limit or 50),
    }
    return _start(job.keyword, opts)


@router.post("/api/keyword")
def api_keyword_compat(job: KwStartJob):
    """老接口：include 传字符串，返回里也保持 ok/run_id"""
    return kw_start(job)


@router.post("/api/kw/stop")
def kw_stop():
    """停止：只有真的在跑才动手；空闲时直接 noop，绝不把 done/error 覆盖成 idle"""
    import time
    st = kw_state.load()
    if st.get("state") != "running":
        return {"ok": True, "noop": True}

    if not tasks.kw_alive():
        # 状态还挂 running 但进程已没了：落盘成 error，不伪造 run_done
        st.update(state="error", message=st.get("message") or "任务进程已退出",
                  finished_at=kw_state.now_iso())
        kw_state.save(st)
        return {"ok": True, "noop": True, "error": "任务进程已退出"}

    kw_state.request_cancel()          # 先给 worker 优雅收尾的机会
    deadline = time.time() + 8
    while time.time() < deadline:
        if kw_state.load().get("state") != "running" or not tasks.kw_alive():
            break
        time.sleep(0.25)

    killed = False
    if tasks.kw_alive():
        tasks.kill_worker()            # 卡在浏览器/下载里无法中断，只能强杀
        killed = True
    cur = kw_state.load()
    if cur.get("state") == "running":  # worker 没来得及收尾 → 兜底写 idle
        _finish_stopped(cur)
    kw_state.clear_cancel()
    return {"ok": True, "killed": killed}


def _finish_stopped(st):
    """强杀后补状态 + 事件（只在确实中止了 running 任务时调用）"""
    st = dict(st)
    st.update({"state": "idle", "message": "已停止",
               "finished_at": kw_state.now_iso()})
    for s in st.get("stages") or []:
        if s.get("status") == "running":
            s["status"] = "error"
    kw_state.save(st)
    try:
        em = Emitter()
        em.log("warn", "任务已停止", "done")
        em.emit("run_done", searched=st["counters"].get("searched", 0),
                filtered=st["counters"].get("filtered", 0),
                comments=st["counters"].get("comments", 0),
                decomposed=st["counters"].get("decomposed", 0),
                elapsed=0, errors=["用户停止"], cancelled=True)
        em.close()
    except Exception:
        pass


@router.get("/api/kw/state")
def kw_get_state():
    st = kw_state.load()
    # worker 崩了但状态还挂 running → 落盘成 error，避免界面一直转
    if st.get("state") == "running" and not tasks.kw_alive():
        st["state"] = "error"
        st["message"] = st.get("message") or "任务进程已退出（详见 data/app.log）"
        st["finished_at"] = kw_state.now_iso()
        kw_state.save(st)
    st["ok"] = True
    return st


@router.get("/api/kw/videos")
def kw_videos():
    data = kw_store.read_videos()
    data["ok"] = True
    return data


@router.get("/api/kw/comments")
def kw_comments(aweme_id: str = "", offset: int = 0, limit: int = 200):
    limit = max(1, min(int(limit or 200), 2000))
    offset = max(0, int(offset or 0))
    total, items = kw_store.read_comments(aweme_id or None, offset, limit)
    return {"ok": True, "total": total, "items": items}


@router.get("/api/kw/authors")
def kw_authors(scope: str = "all"):
    """博主资料 + 作品列表（data/kw_authors.json）"""
    import json as _json
    import os as _os
    import paths as _paths
    f = _os.path.join(_paths.BASE, "data", "kw_authors.json")
    data = {}
    try:
        with open(f, encoding="utf-8") as fh:
            data = _json.load(fh) or {}
    except Exception:
        data = {}
    items = []
    for uid, v in data.items():
        prof = (v or {}).get("profile") or {}
        items.append({
            "sec_uid": uid,
            "nickname": prof.get("nickname") or "",
            "unique_id": prof.get("unique_id") or "",
            "signature": prof.get("signature") or "",
            "follower_count": prof.get("follower_count"),
            "total_favorited": prof.get("total_favorited"),
            "aweme_count": prof.get("aweme_count"),
            "favoriting_count": prof.get("favoriting_count"),
            "avatar": prof.get("avatar") or "",
            "source_url": prof.get("source_url") or f"https://www.douyin.com/user/{uid}",
            "works": (v or {}).get("works") or [],
            "works_agg": (v or {}).get("works_agg") or {},
            "category": (v or {}).get("category") or "",
            "category_reason": (v or {}).get("category_reason") or "",
            "works_skipped": bool((v or {}).get("works_skipped")),
            "run_id": (v or {}).get("run_id") or "",
            "keyword": (v or {}).get("keyword") or "",
            "error": (v or {}).get("error"),
        })
    # scope=run：只看最近一次运行抓到的博主
    if scope == "run":
        try:
            st = kw_state.load()
            cur = str(st.get("run_id") or "")
            if cur:
                kept = [x for x in items if str(x.get("run_id") or "") == cur]
                if kept:
                    items = kept
        except Exception:
            pass
    items.sort(key=lambda x: -(x.get("follower_count") or 0))
    return {"ok": True, "total": len(items), "items": items}


class AuthorWorksJob(BaseModel):
    sec_uid: str
    limit: int = 120


@router.post("/api/kw/authors/works")
def kw_author_works(job: AuthorWorksJob):
    """按需抓某个博主的更多作品（最多 500 条）"""
    import json as _json
    import os as _os
    import paths as _paths
    if not (job.sec_uid or "").strip():
        return {"ok": False, "error": "缺少 sec_uid"}
    try:
        ensure_collect_path()
        import detail as D
        sess = D.get_session()
        lim = max(10, min(500, int(job.limit or 120)))
        r = D.fetch_all_works(job.sec_uid.strip(), sess, limit=lim)
        # 顺手更新缓存
        f = _os.path.join(_paths.BASE, "data", "kw_authors.json")
        data = {}
        try:
            with open(f, encoding="utf-8") as fh:
                data = _json.load(fh) or {}
        except Exception:
            data = {}
        node = data.setdefault(job.sec_uid.strip(), {})
        node["works"] = r.get("items") or []
        node["works_total"] = r.get("total")
        node["works_has_more"] = r.get("has_more")
        try:
            with open(f, "w", encoding="utf-8") as fh:
                _json.dump(data, fh, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return {"ok": True, **r}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:140]}"}


class ClassifyJob(BaseModel):
    force: bool = False


@router.post("/api/kw/authors/classify")
def kw_authors_classify(job: Optional[ClassifyJob] = None):
    """让大模型给博主分类（可新建分类）"""
    job = job or ClassifyJob()
    try:
        from kw import classify as cl
        r = cl.classify(force=bool(job.force))
        return r
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:140]}"}


class CleanJob(BaseModel):
    kind: str = "all"          # media | audio | reports | all
    days: float = 0            # 只删 N 天前的（0=不限）
    category: str = ""         # 只删该分类博主的视频
    dry_run: bool = False


@router.get("/api/kw/storage/stats")
def kw_storage_stats():
    """各类数据占用（媒体/音频/报告/评论/博主/线索）"""
    from kw import storage
    return {"ok": True, "stats": storage.stats()}


@router.get("/api/kw/storage/files")
def kw_storage_files(kind: str = "all", days: float = 0, category: str = ""):
    """列出可删文件（支持按类型/时间/分类过滤）"""
    from kw import storage
    items = storage.list_files(kind, days, category or None)
    return {"ok": True, "count": len(items),
            "bytes": sum(x["bytes"] for x in items), "items": items[:300]}


@router.get("/api/kw/storage/categories")
def kw_storage_categories():
    from kw import storage
    return {"ok": True, "items": storage.categories()}


@router.post("/api/kw/storage/clean")
def kw_storage_clean(job: CleanJob):
    """删除文件。dry_run=true 只算不删"""
    from kw import storage
    return storage.clean(kind=job.kind, older_than_days=job.days,
                         category=job.category or None, dry_run=bool(job.dry_run))


class DeleteJob(BaseModel):
    what: str                      # videos | comments | reports | authors | leads | media
    ids: Optional[List[str]] = None
    category: str = ""
    days: float = 0
    all: bool = False
    keyword: str = ""
    also_comments: bool = False


@router.post("/api/kw/delete")
def kw_delete(job: DeleteJob):
    """按模块删数据（视频/评论/报告/博主），支持按 id、分类、时间"""
    try:
        from kw import deleter
        return deleter.delete(job.what, ids=job.ids or [], category=job.category or None,
                              days=job.days or 0, all_flag=bool(job.all),
                              keyword=job.keyword or "")
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:140]}"}


@router.get("/api/kw/cats")
def kw_cats():
    """分类映射：博主 → 分类，视频 → 分类（供各模块筛选条用）"""
    import json as _json
    import os as _os
    import paths as _paths
    af = _os.path.join(_paths.BASE, "data", "kw_authors.json")
    vf = _os.path.join(_paths.BASE, "data", "kw_videos.json")
    authors = {}
    try:
        with open(af, encoding="utf-8") as f:
            authors = _json.load(f) or {}
    except Exception:
        authors = {}
    author_cat = {}
    counts = {}
    for uid, node in authors.items():
        c = str((node or {}).get("category") or "").strip()
        if c:
            author_cat[uid] = c
            counts[c] = counts.get(c, 0) + 1
    video_cat = {}
    try:
        with open(vf, encoding="utf-8") as f:
            vd = _json.load(f) or {}
        # 昵称兜底：老记录没有 sec_uid 时按作者名对
        name_cat = {}
        for uid, node in authors.items():
            c = str((node or {}).get("category") or "").strip()
            nm = str(((node or {}).get("profile") or {}).get("nickname") or "").strip()
            if c and nm:
                name_cat[nm] = c
        for v in (vd.get("items") or []):
            uid = str(v.get("author_sec_uid") or "")
            aid = str(v.get("aweme_id") or "")
            if uid in author_cat:
                video_cat[aid] = author_cat[uid]
            else:
                nm = str(v.get("author") or "").strip()
                if nm in name_cat:
                    video_cat[aid] = name_cat[nm]
    except Exception:
        pass
    return {"ok": True,
            "categories": [{"category": k, "count": n}
                           for k, n in sorted(counts.items(), key=lambda x: -x[1])],
            "author_cat": author_cat, "video_cat": video_cat}


@router.post("/api/kw/clear")
def kw_clear():
    """一键清空全部数据（视频/评论/报告/博主/线索/媒体）"""
    try:
        from kw import deleter
        r = deleter.clear_all()
        return r
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:140]}"}


class AgentChat(BaseModel):
    text: str
    history: Optional[List[dict]] = None


class AgentConfirm(BaseModel):
    tool: str
    args: Optional[dict] = None


@router.post("/api/kw/agent")
def kw_agent(job: AgentChat):
    """一句话驱动：自然语言 → 工具调用"""
    from kw import agent as ag
    try:
        return ag.run(job.text or "", job.history or [])
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}


@router.post("/api/kw/agent/confirm")
def kw_agent_confirm(job: AgentConfirm):
    from kw import agent as ag
    try:
        return ag.confirm(job.tool, job.args or {})
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}


@router.get("/api/kw/agent/tools")
def kw_agent_tools():
    """工具清单（给前端/文档用）"""
    from kw import agent as ag
    return {"ok": True, "tools": [{"name": t["name"], "desc": t["desc"],
                                    "confirm": t["confirm"], "params": t["params"]}
                                   for t in ag.TOOLS]}


@router.get("/api/kw/reports")
def kw_reports():
    return {"ok": True, "items": kw_store.list_reports()}


@router.get("/api/kw/report/{aweme_id}")
def kw_report(aweme_id: str):
    rep = kw_store.get_report(aweme_id)
    if not rep:
        raise HTTPException(404, "报告不存在")
    return rep


@router.get("/api/kw/logs")
def kw_logs(limit: int = 500):
    limit = max(1, min(int(limit or 500), 5000))
    return {"ok": True, "items": read_logs(limit)}


# ---------------- 评论线索筛选（潜在客户 + 需求） ----------------
# 两段式：规则预筛（零成本）→ 大模型精判（只对候选按批调用），见 kw/leads.py

def _parse_ids(raw):
    """'a,b,c' 或 ['a','b'] → ['a','b']"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [x.strip() for x in str(raw).split(",") if x.strip()]


@router.get("/api/kw/leads/videos")
def kw_leads_videos():
    """可筛选的视频清单（含每个视频的评论数 + 分类），供前端多选"""
    items = leads_mod.videos_with_counts()
    # 挂分类：优先视频→分类映射，其次按作者分类兜底
    try:
        cm = kw_cats()
        vmap = cm.get("video_cat") or {}
        for it in items:
            it["category"] = vmap.get(str(it.get("aweme_id"))) or ""
    except Exception:
        pass
    return {"ok": True, "total": len(items), "items": items}


@router.get("/api/kw/leads")
def kw_leads(refresh: int = 0, min_score: float = 0, aweme_ids: str = ""):
    """读筛选结果。

    refresh=1 → 后台重算（不阻塞请求，前端轮询 /state 看进度）
    refresh=0 → 缓存对应当前评论集合就直接返回；集合变了会自动起一个后台任务
    min_score → 按最终分数（0~100）过滤
    aweme_ids → 只看这些视频的线索（逗号分隔，空=全部）
    """
    ids = _parse_ids(aweme_ids)
    if refresh:
        leads_mod.start_async(refresh=True, aweme_ids=ids or None)
    elif not ids:
        leads_mod.ensure_fresh()
    total, items, meta = leads_mod.snapshot(min_score, aweme_ids=ids or None)
    # 补视频标题（老缓存没有 video_title，这里统一按索引回填）
    try:
        from kw import store as _ks
        _idx = _ks.read_video_index() or {}
        for it in items:
            if it.get("video_title"):
                continue
            aid = str(it.get("aweme_id") or "")
            t = ((_idx.get(aid) or {}).get("title") or "")
            if t:
                it["video_title"] = t
    except Exception:
        pass
    st = leads_mod.state()
    meta["state"] = st.get("state")
    meta["refreshing"] = st.get("state") == "running"
    meta["progress"] = st.get("progress") or 0
    meta["scope"] = ids
    return {"ok": True, "total": total, "items": items, "meta": meta}


class LeadsRunJob(BaseModel):
    refresh: bool = True
    min_score: Optional[float] = None
    aweme_ids: Optional[List[str]] = None   # None/空 = 全部视频


@router.post("/api/kw/leads/run")
def kw_leads_run(job: Optional[LeadsRunJob] = None):
    """后台线程跑一次筛选（daemon 线程 + 全局锁，重复点不会并发跑）。

    传 aweme_ids 就只筛这些视频的评论；不传 = 全部。
    """
    job = job or LeadsRunJob()
    ids = _parse_ids(job.aweme_ids)
    started = leads_mod.start_async(refresh=bool(job.refresh), min_score=job.min_score,
                                    aweme_ids=ids or None)
    st = leads_mod.state()
    return {"ok": True, "started": started, "state": st.get("state"),
            "scope": ids, "min_score": job.min_score,
            "message": ("已开始筛选（%d 个视频）" % len(ids)) if started and ids
                       else ("已开始筛选（全部视频）" if started else "已在运行中，未重复启动")}


class LocateJob(BaseModel):
    aweme_id: str
    text: str = ""
    cid: str = ""
    nickname: str = ""


@router.post("/api/kw/comment/locate")
def kw_comment_locate(job: LocateJob):
    """在 ego 浏览器里打开视频页 → 展开评论 → 滚到这条评论并高亮"""
    if not (job.aweme_id or "").strip():
        return {"ok": False, "found": False, "detail": "缺少 aweme_id"}
    try:
        ensure_collect_path()
        import locate as locate_mod
        # 楼中楼：从评论库里查父评论原文，才能先展开它
        parent_text = ""
        try:
            import json as _json
            import paths as _paths
            f = _paths.path("data", "kw_comments.jsonl") if hasattr(_paths, "path") else None
            if not f:
                import os as _os
                f = _os.path.join(_paths.BASE, "data", "kw_comments.jsonl")
            target, by_cid = None, {}
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        c = _json.loads(line)
                    except Exception:
                        continue
                    if str(c.get("cid")) == str(job.cid):
                        target = c
                    by_cid[str(c.get("cid"))] = c.get("text") or ""
            if target and target.get("parent_cid"):
                parent_text = by_cid.get(str(target["parent_cid"]), "")
        except Exception:
            parent_text = ""
        return locate_mod.locate(job.aweme_id.strip(), job.text or "", job.cid or "",
                                 job.nickname or "", parent_text)
    except Exception as e:
        return {"ok": False, "found": False,
                "detail": f"{type(e).__name__}: {str(e)[:140]}"}


@router.get("/api/kw/leads/state")
def kw_leads_state():
    return leads_mod.state()
