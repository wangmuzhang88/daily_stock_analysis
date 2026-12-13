# -*- coding: utf-8 -*-
"""散户情绪指数·四维文本分量（P0 规则版）。

输入为大盘复盘已抓取的新闻/讨论条目，输出 0-100 的文本情绪分与四个维度明细，
作为主指数的辅助分量（默认权重 0.2）。设计口径见
``docs/retail-sentiment-text-component-design.md``。

约束：
- 不抓取社交平台，不使用平台私有接口；
- 规则确定性计算，不调用 LLM；
- 样本不足、覆盖度不足或任一环节异常时返回可降级结果，绝不编造数值。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

TEXT_SCHEMA_VERSION = "retail-text-v1"
DIMENSION_WEIGHTS: Dict[str, float] = {
    "retail_ratio": 40.0,
    "signal_strength": 25.0,
    "extremity": 20.0,
    "purity": 15.0,
}
MIN_SAMPLE_SIZE = 8
SMALL_SAMPLE_SIZE = 20
MAX_AGE_HOURS = 72.0
HALF_LIFE_HOURS = 24.0
SINGLE_SOURCE_CAP = 0.4
MIN_COVERAGE = 0.6
DIVERGENCE_THRESHOLD = 20.0
RULE_CONFIDENCE = 0.6

RETAIL_KEYWORDS: Tuple[str, ...] = (
    "小白", "新手", "请问", "怎么买", "求带", "看不懂",
    "梭哈", "满仓", "追高", "割肉", "抄底", "恐慌", "慌了",
    "老师", "大神", "喊单", "跟着买", "有没有人买",
    "newbie", "beginner", "how to buy", "all in", "panic sell",
)
COUNTER_KEYWORDS: Tuple[str, ...] = (
    "估值", "仓位管理", "止损纪律", "长期持有", "基本面", "资产配置",
    "valuation", "position sizing", "stop-loss discipline",
)
BULLISH_KEYWORDS: Tuple[str, ...] = (
    "买入", "加仓", "看多", "突破", "利好", "上车", "反弹", "上涨",
    "bullish", "buy the dip", "breakout",
)
BEARISH_KEYWORDS: Tuple[str, ...] = (
    "卖出", "减仓", "看空", "跌破", "利空", "跑路", "跳水", "下跌", "割肉",
    "bearish", "sell-off", "crash",
)
NEUTRAL_KEYWORDS: Tuple[str, ...] = (
    "观望", "震荡", "持有", "wait and see", "sideways",
)

_TITLE_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def build_text_component(
    news_items: Optional[Sequence[Any]],
    *,
    main_index: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """把新闻条目转换为四维文本分量；无可用条目时返回 ``None``。"""
    try:
        items = _normalize_items(news_items or [])
        if not items:
            return None

        current = now or datetime.now()
        items, dropped_stale = _apply_time_window(items, current)
        if not items:
            return None

        items = _deduplicate(items)
        warnings: List[str] = []
        if dropped_stale:
            warnings.append("stale_texts")
        if any(item["published_ts"] is None for item in items):
            warnings.append("missing_published_at")

        items, single_source = _apply_single_source_cap(items)
        if single_source:
            warnings.append("single_source")

        for item in items:
            _label_item(item)

        sample_size = len(items)
        if sample_size < MIN_SAMPLE_SIZE:
            return {
                "schema_version": TEXT_SCHEMA_VERSION,
                "status": "insufficient_sample",
                "score": None,
                "coverage": 0.0,
                "sample_size": sample_size,
                "dimensions": {},
                "stance_distribution": {"bullish": 0, "bearish": 0, "neutral": 0},
                "sources": _source_breakdown(items),
                "divergence": False,
                "warnings": warnings + ["insufficient_sample"],
            }

        if sample_size < SMALL_SAMPLE_SIZE:
            warnings.append("small_sample")

        dimensions = _compute_dimensions(items)
        coverage = round(sum(dimension["weight"] for dimension in dimensions.values()) / 100.0, 2)
        score = _weighted_score(dimensions)
        status = "ok" if coverage >= MIN_COVERAGE else "degraded"
        if status == "degraded":
            warnings.append("low_coverage")

        divergence = bool(
            main_index is not None and score is not None
            and abs(score - float(main_index)) >= DIVERGENCE_THRESHOLD
        )

        return {
            "schema_version": TEXT_SCHEMA_VERSION,
            "status": status,
            "score": round(score, 2) if score is not None else None,
            "coverage": coverage,
            "sample_size": sample_size,
            "dimensions": dimensions,
            "stance_distribution": _stance_distribution(items),
            "sources": _source_breakdown(items),
            "divergence": divergence,
            "warnings": warnings,
        }
    except Exception as exc:  # noqa: BLE001 - 文本分量失败不得影响主指数
        logger.warning("[散户情绪] 文本分量计算失败: %s", exc)
        return None


def _normalize_items(news_items: Sequence[Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for raw in news_items:
        if isinstance(raw, dict):
            title = str(raw.get("title") or raw.get("name") or "").strip()
            snippet = str(
                raw.get("snippet") or raw.get("summary") or raw.get("content") or ""
            ).strip()
            source = str(raw.get("source") or "news").strip() or "news"
            published = raw.get("published_at") or raw.get("published_date") or raw.get("time")
        else:
            title = str(getattr(raw, "title", "") or "").strip()
            snippet = str(getattr(raw, "snippet", "") or "").strip()
            source = str(getattr(raw, "source", "") or "news").strip() or "news"
            published = getattr(raw, "published_at", None) or getattr(raw, "published_date", None)

        if not title and not snippet:
            continue
        items.append(
            {
                "title": title,
                "snippet": snippet,
                "source": source,
                "published_ts": _parse_timestamp(published),
            }
        )
    return items


def _apply_time_window(
    items: List[Dict[str, Any]],
    now: datetime,
) -> Tuple[List[Dict[str, Any]], int]:
    now_ts = now.timestamp()
    kept: List[Dict[str, Any]] = []
    dropped = 0
    for item in items:
        age_hours = 0.0 if item["published_ts"] is None else (now_ts - item["published_ts"]) / 3600.0
        if age_hours > MAX_AGE_HOURS:
            dropped += 1
            continue
        item["decay"] = 0.5 ** (max(0.0, age_hours) / HALF_LIFE_HOURS)
        kept.append(item)
    return kept, dropped


def _deduplicate(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: set = set()
    unique: List[Dict[str, Any]] = []
    for item in items:
        key = _TITLE_CLEAN_RE.sub("", item["title"].lower()) or _TITLE_CLEAN_RE.sub(
            "", item["snippet"].lower()
        )[:40]
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _apply_single_source_cap(
    items: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], bool]:
    total = len(items)
    if total == 0:
        return items, False
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        buckets.setdefault(item["source"], []).append(item)

    # 单一来源时截断只会丢样本、不会增加多样性，仅标记不裁剪。
    if len(buckets) <= 1:
        return items, True

    cap = max(1, int(total * SINGLE_SOURCE_CAP))
    capped_sources = {
        source for source, bucket in buckets.items() if len(bucket) > cap
    }
    if not capped_sources:
        return items, False

    kept: List[Dict[str, Any]] = []
    for source, bucket in buckets.items():
        if source in capped_sources:
            kept.extend(bucket[:cap])
        else:
            kept.extend(bucket)
    return kept, True


def _label_item(item: Dict[str, Any]) -> None:
    text = f"{item['title']} {item['snippet']}".lower()
    retail_hits = sum(1 for keyword in RETAIL_KEYWORDS if keyword in text)
    counter_hits = sum(1 for keyword in COUNTER_KEYWORDS if keyword in text)
    bull_hits = sum(1 for keyword in BULLISH_KEYWORDS if keyword in text)
    bear_hits = sum(1 for keyword in BEARISH_KEYWORDS if keyword in text)
    neutral_hits = sum(1 for keyword in NEUTRAL_KEYWORDS if keyword in text)

    item["retail_signal"] = retail_hits > 0 and counter_hits == 0
    item["strength"] = min(1.0, 0.4 + 0.15 * (retail_hits - 1)) if item["retail_signal"] else 0.0
    if bull_hits > bear_hits and bull_hits >= neutral_hits:
        stance = "bullish"
    elif bear_hits > bull_hits and bear_hits >= neutral_hits:
        stance = "bearish"
    else:
        stance = "neutral"
    item["stance"] = stance
    item["confidence"] = RULE_CONFIDENCE


def _compute_dimensions(items: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    total_weight = sum(item["decay"] for item in items) or 1.0
    retail_items = [item for item in items if item["retail_signal"]]
    retail_weight = sum(item["decay"] for item in retail_items)
    bull_weight = sum(item["decay"] for item in items if item["stance"] == "bullish")
    bear_weight = sum(item["decay"] for item in items if item["stance"] == "bearish")
    neutral_weight = sum(item["decay"] for item in items if item["stance"] == "neutral")

    dimensions: Dict[str, Dict[str, Any]] = {}

    ratio_value = _clamp(100.0 * retail_weight / total_weight)
    dimensions["retail_ratio"] = _dimension(ratio_value, DIMENSION_WEIGHTS["retail_ratio"])

    if retail_items:
        strengths = _clip_percentile([item["strength"] for item in retail_items])
        strength_mean = _weighted_mean(strengths, [item["decay"] for item in retail_items])
        dimensions["signal_strength"] = _dimension(
            _clamp(strength_mean * 100.0), DIMENSION_WEIGHTS["signal_strength"]
        )

    frame = (bull_weight - bear_weight) / total_weight
    dimensions["extremity"] = _dimension(
        _clamp(abs(frame) * 100.0), DIMENSION_WEIGHTS["extremity"]
    )

    dominant_ratio = max(bull_weight, bear_weight, neutral_weight) / total_weight
    confidences = _clip_percentile([item["confidence"] for item in items])
    confidence_mean = _weighted_mean(confidences, [item["decay"] for item in items])
    purity = 100.0 * (0.5 * dominant_ratio + 0.5 * confidence_mean)
    dimensions["purity"] = _dimension(_clamp(purity), DIMENSION_WEIGHTS["purity"])

    return dimensions


def _dimension(value: float, weight: float) -> Dict[str, Any]:
    return {"value": round(value, 2), "weight": weight, "status": "ok"}


def _weighted_score(dimensions: Dict[str, Dict[str, Any]]) -> Optional[float]:
    total_weight = sum(dimension["weight"] for dimension in dimensions.values())
    if total_weight <= 0:
        return None
    return sum(
        dimension["value"] * dimension["weight"] for dimension in dimensions.values()
    ) / total_weight


def _stance_distribution(items: List[Dict[str, Any]]) -> Dict[str, int]:
    distribution = {"bullish": 0, "bearish": 0, "neutral": 0}
    for item in items:
        distribution[item["stance"]] += 1
    return distribution


def _source_breakdown(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    total = len(items) or 1
    counts: Dict[str, int] = {}
    for item in items:
        counts[item["source"]] = counts.get(item["source"], 0) + 1
    return [
        {"name": source, "count": count, "ratio": round(count / total, 2)}
        for source, count in sorted(counts.items(), key=lambda pair: pair[1], reverse=True)
    ]


def _weighted_mean(values: Sequence[float], weights: Sequence[float]) -> float:
    total = sum(weights)
    if total <= 0:
        return sum(values) / len(values) if values else 0.0
    return sum(value * weight for value, weight in zip(values, weights)) / total


def _clip_percentile(values: Sequence[float]) -> List[float]:
    if len(values) < 10:
        return list(values)
    ordered = sorted(values)
    lower = ordered[int(len(ordered) * 0.05)]
    upper = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return [min(upper, max(lower, value)) for value in values]


def _parse_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, (int, float)):
        number = float(value)
        return number / 1000.0 if number > 1e11 else number
    else:
        text = str(value).strip()
        if not text:
            return None
        moment = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M"):
            try:
                moment = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if moment is None:
            try:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
    if moment.tzinfo is not None:
        return moment.astimezone(timezone.utc).timestamp()
    return moment.timestamp()


def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, value))
