# -*- coding: utf-8 -*-
"""阶段四：逐个视频拆解（下载 → ASR → LLM → 可选画面）。

只调 decompose 适配器。每个视频发 video_stage（开始/结束）+ video_done 或
video_error；不允许单条失败拖垮整批。
"""
import os
import time
import random

import paths
from kw import clip, ensure_collect_path
from kw.context import StageResult

STAGE = "decompose"


def _emit_stage(ctx, aweme_id, stage, msg):
    try:
        ctx.emit.emit("video_stage", aweme_id=aweme_id, stage=stage, msg=msg)
    except Exception:
        pass


def _vision_to_list(v):
    """把 "[0s] 文本\n[126s] 文本" 还原成 [{time, analysis}]，供飞书导出用"""
    import re
    if isinstance(v, list):
        return v
    out = []
    for part in re.split(r"(?=\[\d+(?:\.\d+)?s\])", str(v or "")):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"\[(\d+(?:\.\d+)?)s\]\s*(.*)", part, re.S)
        if m:
            out.append({"time": float(m.group(1)), "analysis": m.group(2).strip()})
    return out or [{"time": 0, "analysis": str(v or "")}]


def _to_legacy_report(rep):
    """新报告（meta/analysis/vision 字符串）→ 飞书导出期望的老结构"""
    m = rep.get("meta") or {}
    a = rep.get("analysis") or {}
    return {
        "video_id": rep.get("aweme_id") or "",
        "title": m.get("desc") or "",
        "url": m.get("video_url") or "",
        "duration": m.get("duration_sec") or 0,
        "stats": {
            "like": m.get("like"), "comment": m.get("comment"),
            "collect": m.get("collect"), "share": m.get("share"),
            "nickname": m.get("author_name"), "fans": m.get("author_fans"),
        },
        "analysis": {
            "summary": a.get("summary") or "",
            "scenes": a.get("scenes") or "",
            "structure": a.get("structure") or "",
            "highlights": a.get("highlights") or [],
            "improvements": a.get("improvements") or [],
        },
        "vision": _vision_to_list(rep.get("vision")),
    }


def _feishu_export(ctx, vid, rep, conf):
    """把拆解结果写入飞书多维表格。失败只记日志，不影响主流程。"""
    fs = (conf or {}).get("feishu") or {}
    if not fs.get("auto_export"):
        return
    if not (fs.get("app_id") and fs.get("app_secret") and fs.get("app_token") and fs.get("table_id")):
        ctx.log("warn", f"   {vid} 飞书自动导入已开，但凭证/表格 ID 不全，跳过", STAGE)
        return
    try:
        from core import feishu
        ctx.log("info", f"   {vid} 写入飞书…", STAGE)
        res = feishu.export_report(_to_legacy_report(rep), fs)
        ok = bool(res.get("ok")) if isinstance(res, dict) else bool(res)
        if ok:
            ctx.log("ok", f"   {vid} 已写入飞书", STAGE)
            ctx.emit.emit("video_exported", aweme_id=vid, target="feishu", ok=True)
        else:
            ctx.log("warn", f"   {vid} 飞书写入返回失败", STAGE)
            ctx.emit.emit("video_exported", aweme_id=vid, target="feishu", ok=False)
    except Exception as e:
        err = f"{type(e).__name__}: {clip(e)}"
        ctx.log("error", f"   {vid} 飞书写入失败: {err}", STAGE)
        ctx.emit.emit("video_exported", aweme_id=vid, target="feishu",
                      ok=False, error=err)


def run(ctx):
    ctx.stage_start(STAGE, "拆解视频")
    picked = ctx.results.get("filter") or []
    if not picked:
        ctx.stage_done(STAGE, "没有视频，跳过拆解")
        return StageResult(True, {"decomposed": 0}, data=[])

    ensure_collect_path()
    try:
        import decompose as DEC
        import config as appconf
    except Exception as e:
        err = f"decompose 加载失败: {type(e).__name__}: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.emit.error_event(STAGE, "拆解模块加载失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    try:
        # worker 的 CWD 是 app/，报告目录统一钉到 <BASE>/out/decompose
        if not os.path.isabs(DEC.REPORT_DIR):
            DEC.REPORT_DIR = os.path.join(paths.BASE, "out", "decompose")
        DEC.ensure_dirs()
        conf = appconf.load()
        sess = ctx.session()
    except Exception as e:
        err = f"拆解初始化失败: {type(e).__name__}: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.emit.error_event(STAGE, "拆解初始化失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    total = len(picked)
    done_n = 0

    # 视频级并发：默认 3 路（可被 options.concurrency 覆盖）
    try:
        conc = max(1, min(6, int((ctx.options or {}).get("concurrency") or 3)))
    except Exception:
        conc = 3

    ctx.log("info", f"④ 拆解 {total} 个视频（画面分析={'开' if ctx.options.get('vision') else '关'}，"
                    f"视频并发 {conc}）", STAGE)

    import threading
    lock = threading.Lock()
    state = {"done": 0, "failed": 0}

    def _finish_progress():
        with lock:
            d, f = state["done"], state["failed"]
        pct = (d + f) / max(total, 1) * 100.0
        ctx.progress(STAGE, pct, message=f"拆解进度 {d + f}/{total}（成功 {d} 失败 {f}）",
                     counters={"decomposed": d})

    def _one(idx, v):
        vid = str(v.get("aweme_id") or "")
        if not vid:
            return
        if ctx.check_cancel():
            return
        _emit_stage(ctx, vid, "download", f"[{idx}/{total}] 开始拆解")
        t0 = time.time()
        try:
            rep = DEC.decompose_one(vid, sess, conf,
                                    use_vision=bool(ctx.options.get("vision")),
                                    use_rewrite=bool(ctx.options.get("rewrite", True)),
                                    keep_media=bool(ctx.options.get("keep_media", False)))
        except Exception as e:
            err = f"{type(e).__name__}: {clip(e)}"
            _emit_stage(ctx, vid, "download", f"异常：{err}")
            ctx.emit.emit("video_error", aweme_id=vid, stage="exception", error=err)
            with lock:
                state["failed"] += 1
                fn = state["failed"]
            ctx.bump(failed=fn)
            ctx.log("error", f"   {vid} 拆解异常: {err}", STAGE)
            _finish_progress()
            return

        if not (rep or {}).get("ok"):
            stage = str((rep or {}).get("stage") or "unknown")
            err = clip((rep or {}).get("error") or "拆解失败")
            _emit_stage(ctx, vid, stage if stage in ("download", "asr", "llm", "vision") else "download",
                        f"失败：{err}")
            ctx.emit.emit("video_error", aweme_id=vid, stage=stage, error=err)
            with lock:
                state["failed"] += 1
                fn = state["failed"]
            ctx.bump(failed=fn)
            ctx.log("error", f"   {vid} 失败 @{stage}: {err}", STAGE)
            _finish_progress()
            return

        # 成功：写 markdown + 发 video_done
        report_path = os.path.join(DEC.REPORT_DIR, f"{vid}.json")
        summary = str(((rep.get("analysis") or {}).get("summary")) or "")
        chars = len(rep.get("transcript") or "")
        try:
            md_path = os.path.join(DEC.REPORT_DIR, f"{vid}.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(DEC.to_markdown(rep))
        except Exception as e:
            ctx.log("warn", f"   {vid} markdown 写入失败: {clip(e)}", STAGE)
        _emit_stage(ctx, vid, "llm", f"完成（{chars} 字）")
        ctx.emit.emit("video_done", aweme_id=vid, ok=True, summary=summary[:200],
                      chars=chars, report=report_path)
        with lock:
            state["done"] += 1
            dn = state["done"]
        ctx.bump(decomposed=dn)

        # 飞书自动导入（配置 feishu.auto_export=true 时才写）
        _feishu_export(ctx, vid, rep, conf)

        ctx.log("ok", f"   [{idx}/{total}] {vid} ✅ {round(time.time() - t0, 1)}s {summary[:36]}", STAGE)
        _finish_progress()

    from concurrent.futures import ThreadPoolExecutor
    workers = min(conc, max(total, 1))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_one, i, v) for i, v in enumerate(picked, 1)]
        for f in futs:
            try:
                f.result()
            except Exception as e:
                ctx.log("error", f"   拆解线程异常: {clip(e)}", STAGE)

    with lock:
        done_n = state["done"]
        failed_n = state["failed"]

    ctx.stage_done(STAGE, f"拆解完成：{done_n}/{total}（失败 {failed_n}）",
                   counters={"decomposed": done_n})
    ctx.log("ok", f"   拆解成功 {done_n}/{total}", STAGE)
    return StageResult(True, {"decomposed": done_n}, data={"decomposed": done_n})
