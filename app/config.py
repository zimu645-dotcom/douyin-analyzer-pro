# -*- coding: utf-8 -*-
"""统一配置管理：app_config.json 持久化，前端设置面板可改。"""
import os
import json

from paths import BASE
OUTPUT_DIR = os.path.join(BASE, "data")
CONFIG_FILE = os.path.join(OUTPUT_DIR, "config.json")

DEFAULT_CONFIG = {
    "rewrite": {
        "primary": {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/chat/completions",
            "model": "deepseek-flash",
            "key": "",
            "reasoning": "off",     # off=关闭思考模式，流式输出立刻可见
        },
        "fallback": {
            "provider": "mimo",
            "base_url": "https://api.xiaomimimo.com/v1/chat/completions",
            "model": "mimo-v2.6-flash",
            "key": "",
        },
    },
    "vision": {
        "provider": "mimo",
        "base_url": "https://api.xiaomimimo.com/v1/chat/completions",
        "model": "mimo-v2.6-flash",
        "key": "",
        "fps": 1,
        "chunk_sec": 120,     # 分段长度（秒）：越长段数越少越快；实测 120 最优
        "parallel": 3,        # 分段并发：MiMo 并发上限约 3，再高会被排队反而变慢
        "enabled": True,
    },
    "asr": {
        "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
        "model": "FunAudioLLM/SenseVoiceSmall",
        "key": "",
    },
    # 评论线索筛选：规则预筛 + 大模型精判（见 app/kw/leads.py）
    "lead": {
        "base_url": "https://api.deepseek.com/chat/completions",
        "model": "deepseek-chat",
        "key": "",              # 留空自动借用 rewrite.primary.key（provider=deepseek 时）
        "enabled": True,        # False = 只跑规则预筛，不调模型
        "batch_size": 35,       # 每批评论数（30~40 之间最省 token）
        "concurrency": 3,       # 并发批数
        "min_score": 3,         # 规则预筛阈值（0~10 分，= 规则引擎 0~100 分 ÷ 10）
        "provider": "deepseek",  # 仅供前端展示/模型列表提示，调用只认 base_url
    },
    "feishu": {
        "app_id": "",
        "app_secret": "",
        "feishu_url": "",
        "app_token": "",
        "table_id": "",
        "auto_export": False,
    },
    "remember_key": True,
}

os.makedirs(OUTPUT_DIR, exist_ok=True)


def _merge_defaults(dst, src):
    """把用户配置 src 深度合并进默认配置 dst。

    - 只补充默认值里缺失的键，**绝不覆盖用户已经填过的内容**（包括空字符串、False、空列表）
    - 嵌套字典递归合并：老配置文件缺少 rewrite.primary.reasoning / lead.batch_size 这类
      新增字段时会自动补上，不用手动改文件
    """
    if not isinstance(src, dict):
        return dst
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_defaults(dst[k], v)          # 两边都是字典 → 递归补齐
        else:
            dst[k] = v                          # 其余情况以用户值为准（None 也照实保留）
    return dst


def load():
    try:
        if os.path.exists(CONFIG_FILE):
            cfg = json.load(open(CONFIG_FILE, encoding="utf-8"))
            merged = json.loads(json.dumps(DEFAULT_CONFIG))
            return _merge_defaults(merged, cfg)
    except Exception:
        pass
    return json.loads(json.dumps(DEFAULT_CONFIG))


def save(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def public():
    """返回完整配置（含密钥明文，方便用户查看和管理）"""
    import copy
    return copy.deepcopy(load())
