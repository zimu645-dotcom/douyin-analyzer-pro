# -*- coding: utf-8 -*-
"""签名器（MediaCrawler 版）：Node 跑 vendor/mc/douyin.js 生成 a_bogus。

替代原来的 bdms 补环境方案，原因：抖音 detail 接口只认这套 JS 生成的签名。

用法：
    from signer import sign, Signer
    sig = sign("device_platform=webapp&aid=6383&aweme_id=...", UA, kind="detail")
"""
import os
import sys
import json
import subprocess
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(_HERE, "sign_mc.js")

UA_DEFAULT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def sign(qs, ua=UA_DEFAULT, kind="detail", timeout=60):
    """返回 a_bogus 字符串；失败返回 None。

    qs   : 参数串，不带前导 '?'（urlencode 后的 query string）
    kind : detail（通用，含搜索/作品/详情）| reply（楼中楼）
    """
    payload = json.dumps({"qs": qs, "ua": ua, "kind": kind}, ensure_ascii=False)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            f.write(payload)
            tmp = f.name
        with open(tmp, "r", encoding="utf-8") as fin:
            r = subprocess.run(["node", CLI],
                               stdin=fin,
                               capture_output=True, text=True, encoding="utf-8",
                               timeout=timeout)
        for line in (r.stdout or "").splitlines():
            if line.startswith("__SIGN__"):
                j = json.loads(line[len("__SIGN__"):])
                return j.get("sig") if j.get("ok") else None
        return None
    except Exception:
        return None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass


def sign_url(url, ua=UA_DEFAULT, kind="detail"):
    """给完整 URL 追加 a_bogus，返回新 URL"""
    from urllib.parse import urlsplit, urlunsplit
    u = urlsplit(url)
    qs = u.query
    sig = sign(qs, ua, kind)
    if not sig:
        return None
    return urlunsplit((u.scheme, u.netloc, u.path, qs + "&a_bogus=" + sig, u.fragment))


if __name__ == "__main__":
    # 自检
    demo = "device_platform=webapp&aid=6383&channel=channel_pc_web&aweme_id=7706847817700068642"
    s = sign(demo, kind="detail")
    print("detail 签名:", (s[:40] + "...") if s else "失败", f"(长度 {len(s) if s else 0})")
    s2 = sign("item_id=1&comment_id=2&cursor=0&count=20", kind="reply")
    print("reply  签名:", (s2[:40] + "...") if s2 else "失败", f"(长度 {len(s2) if s2 else 0})")
