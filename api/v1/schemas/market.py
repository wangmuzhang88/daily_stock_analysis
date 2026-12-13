# -*- coding: utf-8 -*-
"""Market heat API schemas."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class MarketHeatAdvice(BaseModel):
    """某只股票最近一次分析的操作建议摘要。"""

    date: Optional[str] = None
    operation_advice: Optional[str] = None
    score: Optional[float] = None
    summary: Optional[str] = None


class MarketHeatItem(BaseModel):
    """热榜条目，附带持仓交叉与最近建议。"""

    rank: Optional[int] = None
    code: str
    name: str = ""
    change_pct: Optional[float] = None
    held: bool = False
    held_quantity: Optional[float] = None
    latest_advice: Optional[MarketHeatAdvice] = None


class MarketHeatResponse(BaseModel):
    """热榜聚合快照。"""

    status: str
    as_of: str
    source: Optional[str] = None
    items: List[MarketHeatItem] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
