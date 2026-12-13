# -*- coding: utf-8 -*-
"""热点聚合服务。

把「今日人气榜 / 持仓交叉 / 最近一次操作建议」拼成一张只读视图。
取数复用 ``DataFetcherManager.get_hot_stocks``（东财人气榜、雪球关注榜等多源降级），
这里只做聚合与字段归一，不新增数据源、不落库。

口径说明：
- 热榜反映的是「关注度」，不是资金流，不能直接当买入信号；
- 板块归属需要额外映射（个股 → 板块），本期不提供，避免用推测数据填充；
- 任一数据源失败都 fail-soft：返回已拿到的部分，并在 ``warnings`` 中说明缺什么。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

HOT_TOPIC_CACHE_TTL_SECONDS = 300
HOT_TOPIC_DEFAULT_LIMIT = 20
HOT_TOPIC_ADVICE_LOOKBACK_DAYS = 30
HOT_TOPIC_ADVICE_SCAN_LIMIT = 500
HOT_TOPIC_SUMMARY_LIMIT = 160

_CACHE: Dict[int, Dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()


def reset_cache() -> None:
    """清空进程内缓存（测试与手动刷新用）。"""

    with _CACHE_LOCK:
        _CACHE.clear()


def _code_key(value: Any) -> str:
    """把 ``sz002922`` / ``002922`` / ``2922`` 归一到同一比较键。"""

    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits.lstrip("0") or digits


class HotTopicService:
    """热榜 + 持仓 + 最近建议的聚合视图。"""

    def __init__(self, data_manager=None, portfolio_service=None, db_manager=None):
        self._data_manager = data_manager
        self._portfolio_service = portfolio_service
        self._db_manager = db_manager

    @property
    def data_manager(self):
        if self._data_manager is None:
            from data_provider.base import DataFetcherManager

            self._data_manager = DataFetcherManager()
        return self._data_manager

    @property
    def portfolio_service(self):
        if self._portfolio_service is None:
            from src.services.portfolio_service import PortfolioService

            self._portfolio_service = PortfolioService()
        return self._portfolio_service

    @property
    def db_manager(self):
        if self._db_manager is None:
            from src.storage import DatabaseManager

            self._db_manager = DatabaseManager.get_instance()
        return self._db_manager

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def build_snapshot(self, limit: int = HOT_TOPIC_DEFAULT_LIMIT) -> Dict[str, Any]:
        """构建热点聚合快照；热榜整体不可用时返回 ``status=unavailable``。"""

        limit = max(1, min(int(limit), 50))
        warnings: List[str] = []

        rows = self._load_hot_rows(limit)
        if not rows:
            return {
                "status": "unavailable",
                "as_of": datetime.now().isoformat(timespec="seconds"),
                "source": None,
                "items": [],
                "warnings": ["人气榜数据暂不可用，稍后重试或检查数据源"],
            }

        holdings = self._load_holdings()
        if holdings is None:
            warnings.append("持仓读取失败，本期不标注持仓交叉")
            holdings = {}
        advices = self._load_latest_advices()
        if advices is None:
            warnings.append("最近分析记录读取失败，本期不展示操作建议")
            advices = {}

        items: List[Dict[str, Any]] = []
        for row in rows:
            code = str(row.get("code") or "").strip()
            key = _code_key(code)
            quantity = holdings.get(key)
            items.append(
                {
                    "rank": row.get("rank"),
                    "code": code,
                    "name": str(row.get("name") or ""),
                    "change_pct": self._coerce_float(row.get("change_pct")),
                    "held": quantity is not None,
                    "held_quantity": quantity,
                    "latest_advice": advices.get(key),
                }
            )

        warnings.append("板块归属需要个股 → 板块映射，本期未接入，仅提供热榜与持仓交叉")
        source = next((str(row.get("source")) for row in rows if row.get("source")), None)
        return {
            "status": "ok",
            "as_of": datetime.now().isoformat(timespec="seconds"),
            "source": source,
            "items": items,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # data loading
    # ------------------------------------------------------------------
    def _load_hot_rows(self, limit: int) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _CACHE.get(limit)
            if cached and (now - cached["ts"]) < HOT_TOPIC_CACHE_TTL_SECONDS:
                return cached["rows"]

        try:
            rows = self.data_manager.get_hot_stocks(limit) or []
        except Exception as exc:  # noqa: BLE001 - 外部数据源异常不应打断页面
            logger.warning("[热点聚合] 获取人气榜失败: %s", exc)
            return []

        valid = [row for row in rows if isinstance(row, dict) and row.get("code")]
        with _CACHE_LOCK:
            _CACHE[limit] = {"ts": time.monotonic(), "rows": valid}
        return valid

    def _load_holdings(self) -> Optional[Dict[str, float]]:
        """返回 ``{代码键: 持仓数量}``；读取失败返回 None。"""

        try:
            snapshot = self.portfolio_service.get_portfolio_snapshot(
                include_realtime=False,
                read_only=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[热点聚合] 读取持仓失败: %s", exc)
            return None

        holdings: Dict[str, float] = {}
        for account in snapshot.get("accounts", []) or []:
            for position in account.get("positions", []) or []:
                key = _code_key(position.get("symbol"))
                if not key:
                    continue
                quantity = self._coerce_float(position.get("quantity")) or 0.0
                holdings[key] = holdings.get(key, 0.0) + quantity
        return holdings

    def _load_latest_advices(self) -> Optional[Dict[str, Dict[str, Any]]]:
        """返回 ``{代码键: 最近一次建议}``；读取失败返回 None。"""

        try:
            records = self.db_manager.get_analysis_history(
                days=HOT_TOPIC_ADVICE_LOOKBACK_DAYS,
                limit=HOT_TOPIC_ADVICE_SCAN_LIMIT,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[热点聚合] 读取分析历史失败: %s", exc)
            return None

        latest: Dict[str, Any] = {}
        for record in records or []:
            key = _code_key(getattr(record, "code", None))
            if not key:
                continue
            created_at = getattr(record, "created_at", None)
            current = latest.get(key)
            if current is not None and created_at is not None and current[0] is not None:
                if created_at <= current[0]:
                    continue
            latest[key] = (created_at, record)

        advices: Dict[str, Dict[str, Any]] = {}
        for key, (created_at, record) in latest.items():
            summary = str(getattr(record, "analysis_summary", "") or "").strip()
            advices[key] = {
                "date": created_at.date().isoformat() if created_at is not None else None,
                "operation_advice": getattr(record, "operation_advice", None),
                "score": getattr(record, "sentiment_score", None),
                "summary": summary[:HOT_TOPIC_SUMMARY_LIMIT] or None,
            }
        return advices

    @staticmethod
    def _coerce_float(value: Any) -> Optional[float]:
        if value is None or value == "":
            return None
        try:
            return round(float(value), 4)
        except (TypeError, ValueError):
            return None
