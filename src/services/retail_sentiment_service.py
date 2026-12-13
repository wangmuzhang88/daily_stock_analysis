# -*- coding: utf-8 -*-
"""
===================================
Retail Sentiment Index Service
===================================

基于项目已有热榜数据（东方财富人气榜 / 飙升榜 / 雪球关注榜）计算 A 股散户情绪指数。

口径说明：
- 本地没有榜单历史快照，无法给出真实历史分位，本期使用横截面关注度分
  ``attention_score``（榜单平均涨幅 + 上涨占比 + 涨停占比），不使用模拟数据。
- 任何关键数据缺失一律返回 ``None``，由调用方决定不下发字段，绝不编造数据。

可选能力，由 ``RETAIL_SENTIMENT_ENABLED`` 控制，默认关闭。
"""

import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.config import get_config

logger = logging.getLogger(__name__)

DEFAULT_ETF_CODES: Tuple[str, ...] = ("513100", "518880", "515880", "512480")
_HOT_STOCK_LIMIT = 10
_CACHE_TTL_SECONDS = 600

# 原始数据缓存（人气榜 / ETF 行情分开缓存），避免一次批量分析反复打外部接口
_HOT_CACHE: Dict[str, Dict[str, Any]] = {}
_ETF_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()

# (上限, level_code, 中文分档, advice_code, 中文建议)
_LEVELS: Tuple[Tuple[float, str, str, str, str], ...] = (
    (20.0, "extreme_fear", "极度悲观", "contrarian_buy", "情绪极度悲观，通常对应恐慌抛售区，可关注分批左侧机会，但不抢反弹。"),
    (40.0, "fear", "悲观", "staged_accumulate", "情绪偏冷，等待企稳信号后分批布局，避免一次性重仓。"),
    (60.0, "neutral", "中性", "stay_balanced", "情绪中性，跟随量价与主线强弱操作，不做情绪博弈。"),
    (80.0, "greedy", "乐观", "trim_into_strength", "情绪偏热，注意兑现节奏，不追高。"),
    (float("inf"), "extreme_greed", "极度乐观", "reduce_exposure", "情绪过热，防范情绪顶与高位分歧，优先降低仓位与杠杆。"),
)


def reset_cache() -> None:
    """清空进程内缓存（测试与手动刷新用）。"""
    with _CACHE_LOCK:
        _HOT_CACHE.clear()
        _ETF_CACHE.clear()


class RetailSentimentService:
    """A 股散户情绪指数服务。

    Usage::

        svc = RetailSentimentService(config=config)
        snapshot = svc.build_snapshot(overview=market_overview)
        if snapshot:
            payload["retail_sentiment_index"] = snapshot
    """

    def __init__(self, data_manager=None, config=None):
        self.config = config or get_config()
        self._data_manager = data_manager

    @property
    def is_enabled(self) -> bool:
        # 严格判定 True，避免测试或自定义配置对象里的非布尔真值误开启外部请求
        return getattr(self.config, "retail_sentiment_enabled", False) is True

    @property
    def data_manager(self):
        if self._data_manager is None:
            from data_provider.base import DataFetcherManager

            self._data_manager = DataFetcherManager()
        return self._data_manager

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def build_snapshot(
        self,
        *,
        overview=None,
        include_etf: bool = True,
        news_items: Optional[List[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """构建散户情绪指数快照；数据不可用时返回 None。

        Args:
            overview: 大盘概览，用于补充涨跌家数/涨停家数分量；未传时只用人气榜分量
            include_etf: 是否附带 ETF 分项；个股上下文注入时传 False，避免无谓的外部请求
            news_items: 可选新闻/讨论条目，用于计算四维文本分量
        """
        if not self.is_enabled:
            return None

        try:
            hot_rows = self._load_hot_rows()
        except Exception as exc:  # noqa: BLE001 - 外部数据源异常不应影响主流程
            logger.warning("[散户情绪] 获取热榜数据异常: %s", exc)
            return None

        valid_rows = [row for row in hot_rows if self._coerce_float(row.get("change_pct")) is not None]
        if not valid_rows:
            logger.info("[散户情绪] 人气榜无有效涨跌幅数据，跳过情绪指数")
            return None

        try:
            etf_items = self._load_etf_items() if include_etf else []
            snapshot = self._build_from_rows(valid_rows, etf_items, overview=overview)
            return self._apply_text_component(snapshot, news_items)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[散户情绪] 计算情绪指数异常: %s", exc)
            return None

    def _apply_text_component(
        self,
        snapshot: Dict[str, Any],
        news_items: Optional[List[Any]],
    ) -> Dict[str, Any]:
        """按配置追加四维文本分量，并按权重合成进主指数。"""
        if getattr(self.config, "retail_sentiment_text_enabled", False) is not True:
            return snapshot

        from src.services.retail_sentiment_text import build_text_component

        component = build_text_component(news_items or [], main_index=snapshot.get("index"))
        if not component:
            return snapshot

        base_index = float(snapshot.get("index") or 0.0)
        component["main_index"] = round(base_index, 2)
        snapshot["text_component"] = component

        if component.get("status") != "ok" or component.get("score") is None:
            return snapshot

        raw_weight = getattr(self.config, "retail_sentiment_text_weight", 0.2)
        try:
            weight = max(0.0, min(0.3, float(raw_weight)))
        except (TypeError, ValueError):
            weight = 0.2
        if weight <= 0:
            return snapshot

        combined = (1.0 - weight) * base_index + weight * float(component["score"])
        combined = round(self._clamp(combined), 2)
        component["applied_weight"] = weight
        snapshot["index"] = combined
        level_code, level_label, advice_code, advice_label = self._classify(combined)
        snapshot["level_code"] = level_code
        snapshot["level_label"] = level_label
        snapshot["advice_code"] = advice_code
        snapshot["advice_label"] = advice_label
        snapshot["extremity_score"] = round(abs(combined - 50.0) * 2.0, 2)
        snapshot["buy_index"] = round(self._clamp((50.0 - combined) * 2.0), 2)
        snapshot["sell_index"] = round(self._clamp((combined - 50.0) * 2.0), 2)
        sell_index = snapshot["sell_index"]
        snapshot["buy_sell_ratio"] = (
            None if sell_index <= 0 else round(snapshot["buy_index"] / sell_index, 2)
        )
        return snapshot

    def build_context_line(self, news_items: Optional[List[Any]] = None) -> str:
        """生成单行中文上下文，用于注入 news_context；无数据时返回空串。"""
        snapshot = self.build_snapshot(include_etf=False, news_items=news_items)
        if not snapshot:
            return ""

        parts = [
            f"【散户情绪指数】{snapshot['index']:.1f}/100（{snapshot['level_label']}，"
            f"关注度 {snapshot['attention_score']:.0f}，极端度 {snapshot['extremity_score']:.0f}）",
            f"买入指数 {snapshot['buy_index']:.0f} / 卖出指数 {snapshot['sell_index']:.0f}",
        ]
        ratio = snapshot.get("buy_sell_ratio")
        if ratio is not None:
            parts.append(f"买卖比 {ratio:g}")
        component = snapshot.get("text_component") or {}
        if component.get("score") is not None:
            parts.append(f"文本分量 {component['score']:.0f}（{component.get('status')}）")
        parts.append(snapshot["advice_label"])
        return "｜".join(parts)

    # ------------------------------------------------------------------
    # 数据获取与缓存
    # ------------------------------------------------------------------

    def _load_hot_rows(self) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _HOT_CACHE.get("cn")
            if cached and (now - cached["ts"]) < _CACHE_TTL_SECONDS:
                return cached["rows"]

        rows = self._fetch_hot_rows()
        with _CACHE_LOCK:
            _HOT_CACHE["cn"] = {"ts": time.monotonic(), "rows": rows}
        return rows

    def _load_etf_items(self) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _ETF_CACHE.get("cn")
            if cached and (now - cached["ts"]) < _CACHE_TTL_SECONDS:
                return cached["items"]

        items = self._fetch_etf_items()
        with _CACHE_LOCK:
            _ETF_CACHE["cn"] = {"ts": time.monotonic(), "items": items}
        return items

    def _fetch_hot_rows(self) -> List[Dict[str, Any]]:
        try:
            rows = self.data_manager.get_hot_stocks(_HOT_STOCK_LIMIT)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[散户情绪] 获取人气榜失败: %s", exc)
            return []
        if not rows:
            logger.info("[散户情绪] 人气榜数据为空")
            return []
        return [row for row in rows if isinstance(row, dict)]

    def _fetch_etf_items(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for code in DEFAULT_ETF_CODES:
            change_pct = None
            name = ""
            try:
                quote = self.data_manager.get_realtime_quote(code)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[散户情绪] ETF %s 行情获取失败: %s", code, exc)
                quote = None
            if quote is not None:
                change_pct = self._coerce_float(getattr(quote, "change_pct", None))
                name = str(getattr(quote, "name", "") or "")

            if change_pct is None:
                items.append({"code": code, "name": name, "status": "unavailable"})
            else:
                items.append({
                    "code": code,
                    "name": name,
                    "change_pct": round(change_pct, 2),
                    "status": "ok",
                })
        return items

    # ------------------------------------------------------------------
    # 计算
    # ------------------------------------------------------------------

    def _build_from_rows(
        self,
        valid_rows: List[Dict[str, Any]],
        etf_items: List[Dict[str, Any]],
        *,
        overview=None,
    ) -> Dict[str, Any]:
        changes = [self._coerce_float(row.get("change_pct")) for row in valid_rows]
        changes = [value for value in changes if value is not None]
        hot_change_mean = sum(changes) / len(changes)
        hot_up_ratio = sum(1 for value in changes if value > 0) / len(changes)

        up_count = int(getattr(overview, "up_count", 0) or 0) if overview is not None else 0
        down_count = int(getattr(overview, "down_count", 0) or 0) if overview is not None else 0
        limit_up_count = int(getattr(overview, "limit_up_count", 0) or 0) if overview is not None else 0
        breadth_total = up_count + down_count
        market_up_ratio = (up_count / breadth_total) if breadth_total > 0 else None
        limit_up_ratio = (limit_up_count / breadth_total) if breadth_total > 0 else None

        weighted: List[Tuple[float, float]] = [
            (0.55, self._scale_change(hot_change_mean)),
            (0.30, hot_up_ratio * 100.0),
        ]
        if limit_up_ratio is not None:
            weighted.append((0.15, self._clamp(limit_up_ratio * 500.0)))

        total_weight = sum(weight for weight, _ in weighted)
        attention_score = sum(weight * value for weight, value in weighted) / total_weight

        if market_up_ratio is not None:
            index = 0.7 * attention_score + 0.3 * market_up_ratio * 100.0
        else:
            index = attention_score
        index = self._clamp(index)

        extremity_score = abs(index - 50.0) * 2.0
        sell_index = self._clamp((index - 50.0) * 2.0)
        buy_index = self._clamp((50.0 - index) * 2.0)
        buy_sell_ratio = None if sell_index <= 0 else round(buy_index / sell_index, 2)

        level_code, level_label, advice_code, advice_label = self._classify(index)

        components: Dict[str, Any] = {
            "hot_change_mean": round(hot_change_mean, 2),
            "hot_up_ratio": round(hot_up_ratio, 4),
            "hot_stock_count": len(changes),
        }
        if limit_up_ratio is not None:
            components["limit_up_ratio"] = round(limit_up_ratio, 4)
        if market_up_ratio is not None:
            components["market_up_ratio"] = round(market_up_ratio, 4)

        warnings: List[str] = []
        unavailable_etfs = [item["code"] for item in etf_items if item.get("status") != "ok"]
        if unavailable_etfs:
            warnings.append(f"ETF 行情不可用: {','.join(unavailable_etfs)}")
        if market_up_ratio is None:
            warnings.append("涨跌家数缺失，情绪指数仅使用人气榜分量")

        hot_stocks = [
            {
                "rank": row.get("rank"),
                "code": str(row.get("code") or ""),
                "name": str(row.get("name") or ""),
                "change_pct": round(self._coerce_float(row.get("change_pct")), 2),
            }
            for row in valid_rows
        ]
        source = next(
            (str(row.get("source")) for row in valid_rows if row.get("source")),
            "热榜数据",
        )

        return {
            "schema_version": "retail-sentiment-v1",
            "status": "ok",
            "index": round(index, 2),
            "level_code": level_code,
            "level_label": level_label,
            "advice_code": advice_code,
            "advice_label": advice_label,
            "attention_score": round(attention_score, 2),
            "extremity_score": round(extremity_score, 2),
            "buy_index": round(buy_index, 2),
            "sell_index": round(sell_index, 2),
            "buy_sell_ratio": buy_sell_ratio,
            "components": components,
            "hot_stocks": hot_stocks,
            "etf_items": etf_items,
            "source": source,
            "as_of": datetime.now().isoformat(timespec="seconds"),
            "warnings": warnings,
        }

    @staticmethod
    def _classify(index: float) -> Tuple[str, str, str, str]:
        for upper, level_code, level_label, advice_code, advice_label in _LEVELS:
            if index < upper:
                return level_code, level_label, advice_code, advice_label
        return _LEVELS[-1][1], _LEVELS[-1][2], _LEVELS[-1][3], _LEVELS[-1][4]

    @staticmethod
    def _scale_change(change_pct: float) -> float:
        """涨跌幅映射到 0-100：+16.7% → 100，0% → 50，-16.7% → 0。

        系数取 3.0 而非 5.0：人气榜前 N 名在强势日平均涨幅常达 10% 以上，
        用 5.0 会把关注度分长期顶在 100，失去区分度。
        """
        return RetailSentimentService._clamp(50.0 + change_pct * 3.0)

    @staticmethod
    def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
        return max(lower, min(upper, value))

    @staticmethod
    def _coerce_float(value: Any) -> Optional[float]:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value) if value == value else None  # NaN 过滤
        if isinstance(value, str):
            text = value.strip().replace(",", "").replace("%", "")
            if not text:
                return None
            try:
                return float(text)
            except ValueError:
                return None
        return None
