# -*- coding: utf-8 -*-
"""Market heat API endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.market import MarketHeatResponse
from src.services.hot_topic_service import HotTopicService
from src.services.run_diagnostics import sanitize_diagnostic_text

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get(
    "/heat",
    response_model=MarketHeatResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Get hot topic snapshot",
)
def get_market_heat(limit: int = Query(20, ge=1, le=50)) -> MarketHeatResponse:
    """返回人气榜 Top N，并标注是否持仓与最近一次操作建议。"""

    try:
        return MarketHeatResponse(**HotTopicService().build_snapshot(limit=limit))
    except Exception as exc:  # noqa: BLE001 - 统一 500 文案，避免泄漏内部信息
        sanitized = sanitize_diagnostic_text(str(exc), max_length=300) or "hot topic error"
        logger.error("构建热点聚合失败: %s", sanitized)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": "hot topic service unavailable"},
        )
