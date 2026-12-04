# -*- coding: utf-8 -*-
"""统一网络层：请求头 + 重试 + 错误分类。

所有抖音 /aweme/v1/web/* 请求都走这里，保证：
  ① 统一带 x-tt-argus 头（网关要求，缺了报 "Uifid Not Found"）
  ② 网络类错误自动重试，风控类错误立即停（不硬撞）
  ③ 返回统一的 (json, err) 二元组
"""
import time
import random

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

# 需要重试的错误关键词（网络层抖动）
RETRY_HINTS = ("timeout", "timed out", "connection", "reset", "eof", "temporarily",
               "curl", "ssl", "tls", "network", "proxy")

# 不该重试的信号（风控 / 签名 / 权限）
FATAL_HINTS = ("验证码", "captcha", "blocked", "sign", "forbidden", "unauthorized")


def headers(cookie, referer="https://www.douyin.com/", extra=None):
    """统一请求头"""
    h = {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cookie": cookie,
        "x-tt-argus": "1",          # 抖音边缘网关前置校验，值固定 "1"
    }
    if extra:
        h.update(extra)
    return h


def _is_retryable(msg):
    m = (msg or "").lower()
    if any(k in m for k in FATAL_HINTS):
        return False
    return any(k in m for k in RETRY_HINTS)


def get_json(url, cookie, referer="https://www.douyin.com/", timeout=30,
             retries=2, backoff=(3.0, 8.0), extra_headers=None):
    """GET 并解析 JSON。返回 (data, err)

    - 网络类错误：最多重试 retries 次，间隔 backoff
    - 风控/签名类错误：立即返回，不重试
    - HTTP 200 但空响应：视为签名被拒，不重试
    """
    from curl_cffi import requests as creq
    last = ""
    for attempt in range(retries + 1):
        try:
            r = creq.get(url, headers=headers(cookie, referer, extra_headers),
                         impersonate="chrome131", timeout=timeout)
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:80]}"
            if attempt < retries and _is_retryable(last):
                time.sleep(backoff[min(attempt, len(backoff) - 1)] * random.uniform(0.9, 1.2))
                continue
            return None, f"request_error:{last}"

        if r.status_code != 200:
            last = f"http_{r.status_code}:{(r.text or '')[:40]}"
            # 429/5xx 可重试；403 不重试（签名/风控问题，重试无用）
            if attempt < retries and r.status_code in (429, 500, 502, 503, 504):
                time.sleep(backoff[min(attempt, len(backoff) - 1)] * random.uniform(0.9, 1.2))
                continue
            return None, last

        body = r.text or ""
        if not body.strip():
            return None, "empty_body"      # 签名不被接受，重试无意义

        try:
            return r.json(), ""
        except Exception:
            return None, f"not_json:{body[:60]}"

    return None, last
