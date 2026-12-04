# -*- coding: utf-8 -*-
"""视频拆解（纯 HTTP 采集 + 现有 core 分析链路）。

整合后的完整链路：
    detail API（拿下载地址）
      → curl_cffi 下载 mp4（带 cookie）
      → ffmpeg 抽音频 m4a
      → core.asr 转写
      → core.llm 结构化分析
      → core.vision 画面分析（可选）
      → 报告 JSON + Markdown

对比旧的 douyin.prepare_media：那条路用无头浏览器抓流 + urllib 下载（不带 cookie），
CDN 会拒，而且详情常缺。现在全程用 API + 会话 cookie，稳定得多。

用法：
    python app/collect/decompose.py --aweme-id 7215895851951050022
    python app/collect/decompose.py --input out/lujin_candidates.json --limit 3 --vision
"""
import os
import sys
import json
import time
import random
import argparse
import datetime
import subprocess

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, _APP)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import detail as D          # 我们的详情采集（纯 HTTP）
import ego                  # 浏览器接入（只为取 cookie）
import config as appconf    # 主项目配置（API Key）
from core import asr, llm   # 现有分析模块

MEDIA_DIR = os.path.join("out", "media")
AUDIO_DIR = os.path.join("out", "audio")
REPORT_DIR = os.path.join("out", "decompose")

# ASR 常见错字纠正（抖音口播场景）
# 示例品牌的同音错法很多：炉井/鹿锦/露今/芦锦/路景…，用正则一次覆盖
ASR_FIX = {
    "记柱声": "机杼声", "机柱声": "机杼声", "记住声": "机杼声",
}
ASR_FIX_RE = [
    (r"(炉|鹿|露|路|卢|芦|陆|鲁)(锦|井|景|金|今|斤|仅)", "示例品牌"),
    (r"(鄄|卷|隽|绢)(城|称|成)", "鄄城"),
]


def clean_transcript(text):
    """术语纠正 + 去多余符号"""
    import re
    t = text or ""
    for bad, good in ASR_FIX.items():
        t = t.replace(bad, good)
    for pat, good in ASR_FIX_RE:
        t = re.sub(pat, good, t)
    return t

# 纯音乐/卡点视频的特征词（出现多说明没人说话）
MUSIC_MARKS = ("🎼", "🎵", "🎶", "Yeah", "yeah", "Yeah.")


def speech_info(text):
    """判断有没有真实口播。返回 (has_speech, 说明)"""
    import re
    t = text or ""
    core = re.sub(r"[🎼🎵🎶😊🙏❤️\[\]（）()\s\.。，,、！!？?~～…]", "", t)
    # 去掉重复的 Yeah
    core2 = re.sub(r"(?i)yeah", "", core)
    n = len(core2)
    if n < 25:
        return False, f"有效文字仅 {n} 字（疑似纯音乐/卡点）"
    uniq_ratio = len(set(core2)) / max(len(core2), 1)
    if uniq_ratio < 0.12:
        return False, f"字符重复率过高（唯一字符占比 {uniq_ratio:.0%}）"
    return True, ""


def ensure_dirs():
    for d in (MEDIA_DIR, AUDIO_DIR, REPORT_DIR):
        os.makedirs(d, exist_ok=True)


def download_video(vid, urls, sess, timeout=300):
    """依次尝试下载地址，成功返回本地路径"""
    from curl_cffi import requests as creq
    path = os.path.join(MEDIA_DIR, f"{vid}.mp4")
    if os.path.exists(path) and os.path.getsize(path) > 100000:
        print(f"  [cache] 视频已存在 {os.path.getsize(path)/1024/1024:.1f} MB", flush=True)
        return path
    for i, u in enumerate(urls, 1):
        t0 = time.time()
        try:
            r = creq.get(u, headers={
                "User-Agent": D.UA_DEFAULT,
                "Referer": "https://www.douyin.com/",
                "Cookie": sess["cookie"],
            }, impersonate="chrome131", timeout=timeout)
            if r.status_code == 200 and len(r.content) > 100000:
                with open(path, "wb") as f:
                    f.write(r.content)
                print(f"  [dl] 地址{i} 成功 {len(r.content)/1024/1024:.1f} MB "
                      f"({time.time()-t0:.1f}s)", flush=True)
                return path
            print(f"  [dl] 地址{i} HTTP {r.status_code} 仅 {len(r.content)} 字节", flush=True)
        except Exception as e:
            print(f"  [dl] 地址{i} 异常: {str(e)[:70]}", flush=True)
    return None


def extract_audio(vid, mp4_path):
    """ffmpeg 抽音频 → m4a"""
    import ffmpeg_tool
    out = os.path.join(AUDIO_DIR, f"{vid}.m4a")
    if os.path.exists(out) and os.path.getsize(out) > 5000:
        print(f"  [cache] 音频已存在 {os.path.getsize(out)/1024:.0f} KB", flush=True)
        return out
    ff = ffmpeg_tool.find("ffmpeg")
    subprocess.run([ff, "-y", "-v", "error", "-i", mp4_path, "-vn",
                    "-c:a", "aac", "-b:a", "96k", out], check=True, timeout=600)
    size = os.path.getsize(out) if os.path.exists(out) else 0
    print(f"  [audio] {size/1024:.0f} KB", flush=True)
    return out if size > 5000 else None


def decompose_one(vid, sess, conf, use_vision=False, use_rewrite=True, keep_media=False):
    t0 = time.time()
    print(f"\n=== {vid} ===", flush=True)

    # 1) 详情
    ok, res = D.fetch_detail(vid, sess)
    if not ok:
        return {"ok": False, "aweme_id": vid, "stage": "detail", "error": res}
    meta = D.normalize(res)
    print(f"  标题: {meta['desc'][:44]}", flush=True)
    print(f"  指标: 赞{meta['like']} 评{meta['comment']} 藏{meta['collect']} 转{meta['share']}", flush=True)

    # 2) 下载
    urls = meta.get("download_urls") or []
    if not urls:
        return {"ok": False, "aweme_id": vid, "stage": "download", "error": "无下载地址"}
    mp4 = download_video(vid, urls, sess)
    if not mp4:
        return {"ok": False, "aweme_id": vid, "stage": "download", "error": "全部地址失败"}

    # 3) 抽音频
    try:
        audio = extract_audio(vid, mp4)
    except Exception as e:
        return {"ok": False, "aweme_id": vid, "stage": "ffmpeg", "error": str(e)[:120]}
    if not audio:
        return {"ok": False, "aweme_id": vid, "stage": "ffmpeg", "error": "音频为空"}

    # 4) ASR → LLM 与 画面分析 并行：画面只依赖 mp4，不该等转写
    from concurrent.futures import ThreadPoolExecutor

    vc = conf.get("vision", {})
    vision_on = bool(use_vision and (vc.get("key") or "").strip())

    def _do_asr():
        print("  [asr] 转写中…", flush=True)
        t = time.time()
        try:
            d = asr.transcribe(audio, vid, meta["desc"][:60], meta["video_url"],
                               conf.get("asr", {}))
            return {"ok": True, "data": d, "sec": round(time.time() - t, 1)}
        except Exception as e:
            return {"ok": False, "error": str(e)[:150]}

    def _do_vision():
        print("  [vision] 画面分析中（与转写并行）…", flush=True)
        t = time.time()
        try:
            from core import vision
            vbytes = None
            try:
                with open(mp4, "rb") as vf:
                    vbytes = vf.read()
            except Exception:
                vbytes = None
            r = vision.analyze_video(vid, (meta.get("duration_ms") or 0) / 1000.0, vc,
                                     conf.get("feishu", {}), emit=None, video_bytes=vbytes,
                                     rewrite_conf=conf.get("rewrite"))
            return {"ok": True, "data": r, "sec": round(time.time() - t, 1)}
        except Exception as e:
            return {"ok": False, "error": str(e)[:120]}

    pool = ThreadPoolExecutor(max_workers=2)
    f_vis = None
    try:
        f_asr = pool.submit(_do_asr)
        if vision_on:
            f_vis = pool.submit(_do_vision)

        asr_r = f_asr.result()
        if not asr_r.get("ok"):
            if f_vis:
                f_vis.cancel()
            return {"ok": False, "aweme_id": vid, "stage": "asr",
                    "error": asr_r.get("error", "转写失败")}
        tr = asr_r.get("data")
        print(f"  [asr] 完成 {asr_r.get('sec')}s", flush=True)
        full_text = clean_transcript((tr or {}).get("full_text") or "")
        print(f"  [asr] {len(full_text)} 字 / {len((tr or {}).get('segments') or [])} 段", flush=True)
        has_speech, why = speech_info(full_text)

        # 5) LLM 分析（ASR 之后执行，此时画面仍在并行跑）
        polished = []          # 无语音/跳过分析时也要已初始化
        if has_speech:
            # 分析与润色都依赖 ASR 文本，但互不依赖 → 并行提交
            f_polish = None
            if use_rewrite:
                segs_for_polish = list((tr or {}).get("segments") or [])
                if len(segs_for_polish) >= 2:
                    def _do_polish():
                        t = time.time()
                        try:
                            out = llm.polish_segments(segs_for_polish, conf.get("rewrite", {}),
                                                       batch_size=10, max_workers=4)
                            return {"ok": True, "data": out or [], "sec": round(time.time() - t, 1)}
                        except Exception as e:
                            return {"ok": False, "error": str(e)[:120]}
                    print("  [polish] 逐段润色中（与分析并行）…", flush=True)
                    f_polish = pool.submit(_do_polish)

            print("  [llm] 结构化分析中…", flush=True)
            try:
                analysis = llm.analyze(full_text, conf.get("rewrite", {}))
            except Exception as e:
                analysis = {"error": str(e)[:150]}
            print(f"  [llm] 关键词 {len((analysis or {}).get('highlights') or [])} 个", flush=True)

            polished = []
            if f_polish:
                pr = f_polish.result()
                if pr.get("ok"):
                    polished = pr.get("data") or []
                    print(f"  [polish] 完成 {pr.get('sec')}s，{len(polished)} 段", flush=True)
                else:
                    print(f"  [polish] 失败: {pr.get('error')}", flush=True)
        else:
            print(f"  [llm] 跳过 —— {why}", flush=True)
            analysis = {
                "summary": f"（未做文本分析：{why}）",
                "structure": "",
                "highlights": [],
                "improvements": [],
                "skipped": True,
                "skip_reason": why,
            }

        # 6) 收画面结果
        vision_res = ""
        if vision_on:
            vis_r = f_vis.result()
            if vis_r.get("ok"):
                vision_res = vis_r.get("data")
                if isinstance(vision_res, list):
                    # 跨段合并：全片时间轴 + 去重后的可复用要点，放最前面
                    merged = ""
                    try:
                        from core import vision_schema as _vs
                        mres = _vs.merge(vision_res)
                        merged = mres.get("summary_md") or ""
                        report_timeline = mres.get("timeline") or []
                    except Exception:
                        merged, report_timeline = "", []
                    body = "\n".join(
                        ("【总结】\n" + seg.get("analysis", "")) if seg.get("summary")
                        else f"[{int(seg.get('time', 0))}s] {seg.get('analysis', '')}"
                        for seg in vision_res)
                    vision_res = (("【全片】\n" + merged + "\n\n【分段】\n") if merged else "") + body
                print(f"  [vision] 完成 {vis_r.get('sec')}s，{len(str(vision_res))} 字", flush=True)
            else:
                vision_res = f"(画面分析失败: {str(vis_r.get('error', ''))[:100]})"
                print(f"  [vision] 失败: {vision_res}", flush=True)
        elif use_vision:
            print("  [vision] 未配置 key，跳过", flush=True)
    finally:
        pool.shutdown(wait=False)

    report = {
        "ok": True,
        "aweme_id": vid,
        "meta": {k: meta.get(k) for k in
                 ("desc", "publish_time", "duration_sec", "like", "comment",
                  "collect", "share", "play", "author_name", "author_fans",
                  "hashtags", "video_url")},
        "transcript": full_text,
        "has_speech": has_speech,
        "no_speech_reason": "" if has_speech else why,
        "segments": (tr or {}).get("segments") or [],
        "polished": polished,
        "analysis": analysis,
        "vision": vision_res,
        "vision_timeline": locals().get("report_timeline") or [],
        "elapsed": round(time.time() - t0, 1),
        "decomposed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    p = os.path.join(REPORT_DIR, f"{vid}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"  ✅ 报告: {p}  ({report['elapsed']}s)", flush=True)

    # 媒体不保留：分析完删掉 mp4 / m4a（配置 keep_media=true 才留）
    if not keep_media:
        try:
            import kw.storage as _st
            freed = _st.auto_clean_media(vid)
            if freed:
                print(f"  [clean] 已删除媒体 {freed / 1024 / 1024:.1f} MB", flush=True)
        except Exception:
            pass
    return report


def to_markdown(r):
    m = r["meta"]
    a = r.get("analysis") or {}
    lines = [
        f"# {m['desc'][:60]}",
        "",
        f"- 链接：{m['video_url']}",
        f"- 作者：{m['author_name']}（粉丝 {m['author_fans']}）",
        f"- 发布：{m['publish_time']}　时长 {m['duration_sec']}s",
        f"- 数据：赞 {m['like']}　评 {m['comment']}　藏 {m['collect']}　转 {m['share']}",
        f"- 话题：{'、'.join(m.get('hashtags') or [])}",
        f"- 口播：{'有' if r.get('has_speech') else '无（' + str(r.get('no_speech_reason')) + '）'}",
        "",
        "## 摘要",
        a.get("summary") or "（无）",
        "",
        "## 结构",
        a.get("structure") or "（无）",
        "",
        "## 亮点",
    ]
    for h in (a.get("highlights") or []):
        lines.append(f"- {h}")
    lines += ["", "## 可改进"]
    for h in (a.get("improvements") or []):
        lines.append(f"- {h}")
    if r.get("vision"):
        lines += ["", "## 画面", str(r["vision"])[:2000]]
    pol = r.get("polished") or []
    if pol:
        lines += ["", "## 逐段改写"]
        for seg in pol[:60]:
            st = seg.get("start")
            en = seg.get("end")
            lines.append(f"- **[{st}-{en}s]** {seg.get('rewritten') or ''}")
            lines.append(f"  <sub>原文：{seg.get('original') or ''}</sub>")
    lines += ["", "## 完整文稿", r.get("transcript", "")[:4000]]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aweme-id", default="")
    ap.add_argument("--input", default="", help="jsonl/json，取 aweme_id")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--vision", action="store_true", help="同时做画面分析（慢）")
    a = ap.parse_args()

    ids = []
    if a.aweme_id:
        ids = [a.aweme_id]
    elif a.input:
        raw = json.load(open(a.input, encoding="utf-8-sig"))
        rows = raw if isinstance(raw, list) else [raw]
        seen = set()
        for r in rows:
            aid = str(r.get("aweme_id") or "")
            if aid and aid not in seen:
                seen.add(aid)
                ids.append(aid)
        if a.limit:
            ids = ids[:a.limit]
    else:
        print("需要 --aweme-id 或 --input")
        return 2

    ensure_dirs()
    conf = appconf.load()
    sess = D.get_session()
    print(f"会话 {sess['count']} cookie | 目标 {len(ids)} 个视频", flush=True)

    ok_n, fail = 0, []
    for i, vid in enumerate(ids, 1):
        try:
            r = decompose_one(vid, sess, conf, use_vision=a.vision)
        except Exception as e:
            r = {"ok": False, "aweme_id": vid, "stage": "exception", "error": str(e)[:150]}
        if r.get("ok"):
            ok_n += 1
            md = os.path.join(REPORT_DIR, f"{vid}.md")
            with open(md, "w", encoding="utf-8") as f:
                f.write(to_markdown(r))
        else:
            fail.append(r)
            print(f"  ❌ {r.get('stage')}: {r.get('error')}", flush=True)
        if i < len(ids):
            time.sleep(random.uniform(2, 4))

    print("\n" + "=" * 60)
    print(f"成功 {ok_n} / {len(ids)}")
    for r in fail:
        print(f"  失败 {r['aweme_id']} @ {r.get('stage')}: {r.get('error')}")
    print(f"报告目录: {REPORT_DIR}")
    print("=" * 60)
    return 0 if ok_n else 3


if __name__ == "__main__":
    sys.exit(main())
