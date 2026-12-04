# -*- coding: utf-8 -*-
"""pytest 公共配置（仅 tests/ 使用）。

只做三件事：
1. 把 app/ 与 app/collect/ 加进 sys.path，单测才能 import kw / comment_api / exporters；
2. 暴露仓库根目录与常用运行目录常量，避免每个测试文件各写一份；
3. 提供「服务是否在跑」的探测函数，HTTP 契约测试据此决定 skip。

注意：本文件不 import 任何 app 业务模块，也不写项目数据目录，
保证「只是收集测试」不会产生副作用。
"""
import os
import socket
import sys
from pathlib import Path

# 仓库根 = tests/ 的上一级
ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
COLLECT_DIR = APP_DIR / "collect"
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"

# app/collect 里的模块（net / search_cdp / comment_api）是平铺 import，两个目录都要在 sys.path
for _p in (str(APP_DIR), str(COLLECT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 服务地址可用环境变量覆盖（例如临时起在别的端口）
BASE_URL = os.environ.get("KW_BASE_URL", "http://127.0.0.1:8321").rstrip("/")


def service_alive(url=None, timeout=0.5):
    """TCP 探测服务端口：连得上就算在跑。

    只建连接、不发 HTTP 请求，避免拖慢测试收集，也不打扰正在跑的任务。
    """
    from urllib.parse import urlparse

    u = urlparse(url or BASE_URL)
    host = u.hostname or "127.0.0.1"
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
