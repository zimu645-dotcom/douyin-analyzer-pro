# -*- coding: utf-8 -*-
"""模型列表：直接读取服务商官方 /models 接口，保证模型名与官方一致。

对外两个入口：
    list_models(base_url, key, timeout, chat_only)      旧接口，失败抛 RuntimeError（行为保持不变）
    probe_models(base_url, key, timeout, chat_only)     新接口，返回结构化结果（含 HTTP 状态码和服务商原文），
                                                         给 /api/models 用，错误绝不吞掉
"""
import os
import json
import urllib.request
import urllib.error

# 各家的「非 models 端点」后缀：把它们剥掉才能拼出 /models
ENDPOINT_SUFFIXES = (
    "/chat/completions",
    "/audio/transcriptions",
    "/audio/speech",
    "/audio/translations",
    "/images/generations",
    "/embeddings",
    "/rerank",
    "/completions",
)


def _models_url(base_url):
    """把各业务端点地址推导为 models 地址"""
    u = (base_url or "").strip().rstrip("/")
    if not u:
        return ""
    for suf in ENDPOINT_SUFFIXES:
        if u.endswith(suf):
            return u[: -len(suf)] + "/models"
    if u.endswith("/models"):
        return u
    return u + "/models"


# 兼容老名字（外部可能直接引用私有函数）
models_url = _models_url

# 非对话类模型后缀（ASR/TTS/向量等，不能用于改写或画面理解）
NON_CHAT_HINTS = ("-asr", "-tts", "whisper", "sensevoice", "embedding", "rerank",
                  "voiceclone", "voicedesign", "-ocr")


def _extract(d):
    """从服务商返回里抠出模型名列表"""
    items = []
    if isinstance(d, dict):
        items = d.get("data") or d.get("models") or d.get("result") or []
    elif isinstance(d, list):
        items = d
    out = []
    for it in items:
        if isinstance(it, dict):
            mid = it.get("id") or it.get("model") or it.get("name")
        else:
            mid = str(it)
        if mid:
            out.append(str(mid))
    return out


def _filter_chat(names):
    """chat_only 过滤：剔掉 ASR/TTS/向量类；全被滤掉时保留原列表（否则前端一片空白）"""
    filtered = [m for m in names if not any(h in m.lower() for h in NON_CHAT_HINTS)]
    return filtered if filtered else list(names)


def probe_models(base_url, key, timeout=20, chat_only=False):
    """GET {base}/models → 结构化结果。

    返回：
        {"ok":True,  "models":[...], "url":"...", "status":200, "detail":"", "error":""}
        {"ok":False, "models":[],    "url":"...", "status":401,
         "detail":"服务商原文（前 200 字）", "error":"HTTP 401: ..."}
    status=0 表示请求还没发出去（没配 URL / Key 或网络异常）。
    """
    url = _models_url(base_url)
    res = {"ok": False, "models": [], "url": url, "status": 0, "detail": "", "error": ""}
    if not url:
        res["error"] = "未配置 Base URL"
        return res
    if not (key or "").strip():
        res["error"] = "未配置 API Key"
        return res

    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(k, None)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {key.strip()}",
        "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            res["status"] = getattr(r, "status", 200) or 200
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            detail = str(e)
        res["status"] = int(e.code or 0)
        res["detail"] = detail[:200]
        res["error"] = f"HTTP {e.code}: {detail[:200]}"
        return res
    except Exception as e:
        res["error"] = f"请求失败: {type(e).__name__}: {str(e)[:120]}"
        return res

    try:
        d = json.loads(body)
    except Exception as e:
        res["detail"] = body[:200]
        res["error"] = f"返回不是 JSON: {type(e).__name__}: {body[:160]}"
        return res

    names = _extract(d)
    if not names:
        res["detail"] = body[:200]
        res["error"] = "接口返回中未找到模型列表"
        return res
    if chat_only:
        names = _filter_chat(names)
    res.update({"ok": True, "models": sorted(set(names)), "error": "", "detail": ""})
    return res


def list_models(base_url, key, timeout=20, chat_only=False):
    """GET {base}/models → [模型名]；chat_only=True 时过滤掉 ASR/TTS/向量等非对话模型。

    失败抛 RuntimeError（错误文案保持原样：HTTP 状态码 + 服务商原文前 200 字）。
    """
    r = probe_models(base_url, key, timeout=timeout, chat_only=chat_only)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "获取模型列表失败")
    return r["models"]
