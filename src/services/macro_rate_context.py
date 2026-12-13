# -*- coding: utf-8 -*-
"""A股大盘复盘的「外部环境」事实行：美联储政策利率。

只展示可从公开数据源核实的事实（当前政策利率、截至日期、较上次变动），
不做路径预测，也不据此推断 A 股方向。数据源不可达或字段无法解析时返回
``None``，由调用方渲染「数据暂不可用」，不阻断复盘主流程。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

_FETCH_TIMEOUT_SECONDS = 8.0
_OBSERVATION_LIMIT = 8
_DATE_KEYS = ("date", "observed_at", "observation_date", "period", "release_date")
_VALUE_KEYS = ("value", "policy_rate", "rate")

_CACHE_LOCK = threading.Lock()
_CACHE: Dict[str, Optional["PolicyRateSnapshot"]] = {}


@dataclass(frozen=True)
class PolicyRateSnapshot:
    """Latest Fed policy-rate fact parsed from a public data source."""

    rate_pct: float
    as_of: str
    change_bp: Optional[float]
    previous_rate_pct: Optional[float]
    source: str
    fetched_at: str


def _coerce_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("/", "-")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return ""


def _coerce_rate(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if -20.0 <= rate <= 30.0 else None


def _extract_observations(records: Iterable[Any]) -> List[Tuple[str, float]]:
    """Parse (date, rate) pairs without depending on a single response layout."""
    observations: List[Tuple[str, float]] = []
    for row in records:
        if not isinstance(row, dict):
            continue
        nested = row.get("record")
        if isinstance(nested, dict):
            row = nested
        as_of = ""
        for key in _DATE_KEYS:
            as_of = _coerce_date(row.get(key))
            if as_of:
                break
        rate: Optional[float] = None
        for key in _VALUE_KEYS:
            rate = _coerce_rate(row.get(key))
            if rate is not None:
                break
        if as_of and rate is not None:
            observations.append((as_of, rate))
    observations.sort(key=lambda item: item[0], reverse=True)
    return observations


def _fetch_policy_rate() -> Optional[PolicyRateSnapshot]:
    try:
        from fxmacrodata_public import FXMacroDataClient
    except Exception as exc:  # noqa: BLE001 - 客户端缺失时按不可用处理
        logger.warning("美联储政策利率客户端不可用: %s", exc)
        return None

    client = None
    records: List[Any] = []
    try:
        client = FXMacroDataClient(timeout=_FETCH_TIMEOUT_SECONDS)
        result = client.execute(
            "indicator_history",
            {"currency": "USD", "indicator": "policy_rate", "limit": _OBSERVATION_LIMIT},
        )
        if hasattr(result, "records"):
            records = list(result.records())
    except Exception as exc:  # noqa: BLE001 - 网络/接口异常按不可用处理
        logger.warning("获取美联储政策利率失败: %s", exc)
        return None
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响结果
                pass

    observations = _extract_observations(records)
    if not observations:
        keys = sorted({key for row in records if isinstance(row, dict) for key in row})
        logger.warning("美联储政策利率响应无可解析观测值，字段: %s", keys[:12])
        return None

    as_of, rate = observations[0]
    previous_rate = observations[1][1] if len(observations) > 1 else None
    change_bp = round((rate - previous_rate) * 100, 1) if previous_rate is not None else None
    return PolicyRateSnapshot(
        rate_pct=rate,
        as_of=as_of,
        change_bp=change_bp,
        previous_rate_pct=previous_rate,
        source="FXMacroData",
        fetched_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )


def get_policy_rate_snapshot(
    *,
    today: Optional[date] = None,
    refresh: bool = False,
) -> Optional[PolicyRateSnapshot]:
    """Return the latest policy-rate fact, cached per calendar day."""
    cache_key = (today or date.today()).isoformat()
    if not refresh:
        with _CACHE_LOCK:
            if cache_key in _CACHE:
                return _CACHE[cache_key]
    snapshot = _fetch_policy_rate()
    with _CACHE_LOCK:
        _CACHE.clear()
        _CACHE[cache_key] = snapshot
    return snapshot


def reset_policy_rate_cache() -> None:
    """Clear the daily cache (used by tests and manual refresh)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def render_cn_market_review_external_line(
    snapshot: Optional[PolicyRateSnapshot],
) -> str:
    """Render one fact line for the A-share market review; never a trading call."""
    if snapshot is None:
        return "- **外部环境**：美联储政策利率数据暂不可用（来源 FXMacroData），仅作事实记录。"
    detail = f"{snapshot.rate_pct:.2f}%（截至 {snapshot.as_of}"
    if snapshot.change_bp is not None:
        detail += f"，较上次 {snapshot.change_bp:+.1f}bp"
    detail += f"，{snapshot.source}）"
    return f"- **外部环境**：美联储政策利率 {detail}，仅作事实记录，不作为 A 股方向判断依据。"
