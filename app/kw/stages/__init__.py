# -*- coding: utf-8 -*-
"""四个阶段：search / filter / comments / decompose。

每个阶段只实现 `run(ctx) -> StageResult`，互不调用，由 runner 编排。
"""
from kw.context import StageResult

STAGE_NAMES = ("search", "filter", "comments", "decompose")

__all__ = ["StageResult", "STAGE_NAMES"]
