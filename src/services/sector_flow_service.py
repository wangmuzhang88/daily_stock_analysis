# -*- coding: utf-8 -*-
"""
===================================
Sector Fund Flow Service
===================================

A 股板块资金动向（东方财富板块资金流）：
1. 板块当日主力净流入排行榜（行业 + 概念全量板块，top/bottom N）
2. 当日主力净流入绝对值最大的前 N 个板块的分钟累计净流入曲线

数据来源：
- 板块清单：东财 clist 接口；被拒时退回 ``data.eastmoney.com/bkzj`` 页面侧栏导航；
  若配置了 ``SECTOR_FLOW_WATCHLIST``，则只使用该清单（用户显式指定优先）。
- 排行：push2 ``ulist.np`` 批量接口（``f62`` = 今日主力净流入，单位元）。
- 曲线：push2 ``fflow/kline`` 接口（当日 1 分钟累计主力净流入，单位元）。
- 降级：东财接口整体不可用时（``SECTOR_FLOW_FALLBACK_SOURCE=ths``），改用同花顺
  数据中心行业/概念资金流排行（即时 + 5日 + 20日），只下发排行、不含分时曲线。
  同花顺为大单统计口径，与东财主力净流入口径存在差异，因此 ``source`` 与 ``warnings``
  会显式标注，不做跨源混算。

约定：
- 金额统一换算为亿元后下发，前端不再做单位换算。
- 取不到数据一律返回 ``None``，由调用方决定不下发字段，绝不编造；
  分钟点按基准时间轴对齐，缺失点沿用前一个有效值（首个缺失记 0），不做插值。
- 可选能力，由 ``SECTOR_FLOW_ENABLED`` 控制，默认关闭。
"""

import copy
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.config import get_config

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "sector-fund-flow-v1"
_CACHE_TTL_SECONDS = 600
# 东财与降级源都取不到时只做短负缓存，避免批量个股分析反复发起外部请求
_FAILURE_CACHE_TTL_SECONDS = 120
_BOARD_CACHE_TTL_SECONDS = 6 * 3600
_EMPTY_BOARD_CACHE_TTL_SECONDS = 60
_DEFAULT_TOP_N = 10
_MAX_TOP_N = 20
_MAX_CONCURRENCY = 5
_DAILY_LOOKBACK_DAYS = 60
_MAX_TOP_STOCKS = 10
_YI = 100000000.0
_THS_PERIODS = (("d1", "即时"), ("d5", "5日排行"), ("d20", "20日排行"))
_THS_BOARD_TYPES = ("industry", "concept")

# 东财板块口径里混有大量“特色/宽基标签板块”（两融标的、指数成分、机构持仓、
# 规模风格、业绩预告、涨跌停统计等），主力净流入动辄千亿级别，会整体挤占排行榜，
# 因此在全量清单口径下按 名称集合 + 前后缀 + 关键字 三层规则排除；
# 用户显式配置 SECTOR_FLOW_WATCHLIST 时不做任何过滤。
_EXCLUDED_BOARD_NAMES = frozenset({
    "融资融券", "沪股通", "深股通", "MSCI中国", "富时罗素", "标普道琼斯A股", "标准普尔",
    "证金持股", "汇金持股", "基金重仓", "基金减仓", "保险重仓", "社保重仓",
    "QFII重仓", "券商重仓", "信托重仓", "机构重仓", "养老金", "红利股", "趋势股",
    "超级品牌", "破净股", "次新股", "低价股", "百元股", "高送转",
    "壳资源", "ST股", "举牌", "股权转让", "转债标的", "AB股", "B股", "AH股",
    "深成500", "创业成份", "创业板综", "科创板", "上证50_", "上证180_", "上证380_",
    "中证500", "沪深300_", "央视50_", "深证100R", "茅指数", "宁组合",
    "预盈预增", "预亏预减", "昨日涨停", "昨日连板", "昨日触板", "今日涨停",
    # 同花顺概念口径里的指数成分/风格聚合板块（降级源使用）
    "高股息精选",
})

# 以这些后缀/前缀结尾的同样是聚合板块（如 科技风格、基金增仓、参股银行、HS300_）
_EXCLUDED_BOARD_SUFFIXES = ("重仓", "持股", "减仓", "增仓", "标的", "风格", "_")
_EXCLUDED_BOARD_PREFIXES = ("参股", "大盘", "中盘", "小盘", "昨日", "同花顺")
_EXCLUDED_BOARD_KEYWORDS = ("破净", "新高", "新低", "成份", "成分")
# 业绩预告类板块统一以年份开头（如 2026中报预增）
_EXCLUDED_BOARD_YEAR_RE = re.compile(r"^\d{4}")

_SNAPSHOT_CACHE: Dict[str, Dict[str, Any]] = {}
_BOARD_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()


def reset_cache() -> None:
    """清空进程内缓存（测试与手动刷新用）。"""
    with _CACHE_LOCK:
        _SNAPSHOT_CACHE.clear()
        _BOARD_CACHE.clear()


def _is_excluded_board(name: str) -> bool:
    text = (name or "").strip()
    if not text:
        return True
    if text in _EXCLUDED_BOARD_NAMES:
        return True
    if text.endswith(_EXCLUDED_BOARD_SUFFIXES):
        return True
    if text.startswith(_EXCLUDED_BOARD_PREFIXES):
        return True
    if any(keyword in text for keyword in _EXCLUDED_BOARD_KEYWORDS):
        return True
    return bool(_EXCLUDED_BOARD_YEAR_RE.match(text))


def _to_yi(value: float) -> float:
    return round(value / _YI, 2)


class SectorFlowService:
    """A 股板块资金动向服务。

    Usage::

        svc = SectorFlowService(config=config)
        snapshot = svc.build_snapshot()
        if snapshot:
            payload["sector_fund_flow"] = snapshot
    """

    def __init__(self, config=None):
        self.config = config or get_config()

    @property
    def is_enabled(self) -> bool:
        # 严格判定 True，避免测试或自定义配置对象里的非布尔真值误开启外部请求
        return getattr(self.config, "sector_flow_enabled", False) is True

    @property
    def top_n(self) -> int:
        raw = getattr(self.config, "sector_flow_top_n", _DEFAULT_TOP_N)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return _DEFAULT_TOP_N
        return max(1, min(_MAX_TOP_N, value))

    @property
    def fallback_source(self) -> str:
        """东财不可用时的降级数据源；未配置该字段时不做任何降级外呼。"""
        raw = getattr(self.config, "sector_flow_fallback_source", None)
        if raw is None:
            return ""
        text = str(raw).strip().lower()
        return "ths" if text == "ths" else ""

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def build_snapshot(self) -> Optional[Dict[str, Any]]:
        """构建板块资金动向快照；数据不可用时返回 None。"""
        if not self.is_enabled:
            return None

        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _SNAPSHOT_CACHE.get("cn")
            if cached and (now - cached["ts"]) < cached.get("ttl", _CACHE_TTL_SECONDS):
                return copy.deepcopy(cached["snapshot"]) if cached.get("snapshot") else None

        try:
            snapshot = self._build_snapshot()
            if not snapshot:
                snapshot = self._build_ths_snapshot()
        except Exception as exc:  # noqa: BLE001 - 外部数据源异常不应影响主流程
            logger.warning("[板块资金] 构建板块资金动向异常: %s", exc)
            return None

        ttl = _CACHE_TTL_SECONDS if snapshot else _FAILURE_CACHE_TTL_SECONDS
        with _CACHE_LOCK:
            _SNAPSHOT_CACHE["cn"] = {
                "ts": time.monotonic(),
                "ttl": ttl,
                "snapshot": copy.deepcopy(snapshot) if snapshot else None,
            }
        return snapshot

    def build_context_line(self) -> str:
        """生成单行中文上下文，用于注入个股分析的 news_context；无数据时返回空串。"""
        snapshot = self.build_snapshot()
        if not snapshot:
            return ""

        top_rows = snapshot["ranking"]["top"][:3]
        if not top_rows:
            return ""
        inflow_text = "、".join(
            f"{row['name']} {row['net_inflow']:+.1f}亿" for row in top_rows
        )
        label = "板块资金动向"
        if snapshot.get("source") and snapshot["source"] != "东方财富":
            label = f"板块资金动向（{snapshot['source']}口径）"
        parts = [f"【{label}】{snapshot['trade_date']} 主力净流入前三：{inflow_text}"]

        bottom_rows = snapshot["ranking"]["bottom"][:1]
        if bottom_rows:
            row = bottom_rows[0]
            parts.append(f"净流出首位：{row['name']} {row['net_inflow']:+.1f}亿")
        return "；".join(parts)

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------

    def _build_snapshot(self) -> Optional[Dict[str, Any]]:
        boards, warnings = self._load_boards()
        if not boards:
            logger.info("[板块资金] 无可用板块清单，跳过板块资金动向")
            return None

        codes = [board["code"] for board in boards]
        name_map = {board["code"]: board["name"] for board in boards}
        inflows = self._load_inflows(codes)
        if not inflows:
            logger.info("[板块资金] 板块主力净流入为空，跳过板块资金动向")
            return None

        ranked: List[Dict[str, Any]] = []
        for code, item in inflows.items():
            value = item.get("net_inflow")
            if value is None or value != value:  # None / NaN
                continue
            name = str(item.get("name") or "").strip() or name_map.get(code, "")
            ranked.append({"code": code, "name": name, "net_inflow": float(value)})

        if not ranked:
            logger.info("[板块资金] 排除标签板块后无有效排行数据，跳过板块资金动向")
            return None

        ranked.sort(key=lambda row: row["net_inflow"], reverse=True)
        top_n = self.top_n

        curve_candidates = sorted(ranked, key=lambda row: abs(row["net_inflow"]), reverse=True)[:top_n]
        minutes = self._load_minutes([row["code"] for row in curve_candidates])
        series, times, trade_date, series_warnings = self._align_series(curve_candidates, minutes)
        warnings.extend(series_warnings)

        if not series:
            logger.info("[板块资金] 所有板块分钟资金流为空，跳过板块资金动向")
            return None

        daily = self._build_daily_section(curve_candidates, series)
        if not daily:
            warnings.append("日线主力净流入数据不可用")

        snapshot: Dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "status": "ok" if len(series) == len(curve_candidates) else "partial",
            "trade_date": trade_date,
            "unit": "亿元",
            "as_of": datetime.now().isoformat(timespec="seconds"),
            "board_count": len(ranked),
            "times": times,
            "series": series,
            "ranking": {
                "top": [self._to_rank_item(row) for row in ranked[:top_n]],
                "bottom": [self._to_rank_item(row) for row in reversed(ranked[-top_n:])],
            },
            "source": "东方财富",
            "warnings": warnings,
        }
        if daily:
            snapshot["daily"] = daily
        return snapshot

    def _build_ths_snapshot(self) -> Optional[Dict[str, Any]]:
        """东财不可用时的降级快照：只下发同花顺板块资金排行，不含分时/日线曲线。"""
        if not self.fallback_source:
            return None

        rankings: Dict[str, List[Dict[str, Any]]] = {}
        for key, period in _THS_PERIODS:
            rows: List[Dict[str, Any]] = []
            for board_type in _THS_BOARD_TYPES:
                rows.extend(
                    row for row in self._load_ths_inflows(board_type, period)
                    if not _is_excluded_board(str(row.get("name") or ""))
                )
            rankings[key] = rows

        if not rankings["d1"]:
            logger.info("[板块资金] 同花顺降级源同样无数据，跳过板块资金动向")
            return None

        top_n = self.top_n
        snapshot: Dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "status": "fallback",
            "mode": "ranking",
            "trade_date": datetime.now().strftime("%Y-%m-%d"),
            "unit": "亿元",
            "as_of": datetime.now().isoformat(timespec="seconds"),
            "board_count": len({row["code"] for row in rankings["d1"]}),
            "ranking": self._rank_block(rankings["d1"], top_n),
            "source": "同花顺",
            "warnings": [
                "东方财富板块资金接口不可用，已降级为同花顺板块资金排行（大单口径，与东财主力净流入口径存在差异）",
                "同花顺降级视图不提供当日分时曲线、板块日线与板块个股明细",
            ],
        }

        cumulative: Dict[str, Dict[str, Any]] = {}
        for key in ("d5", "d20"):
            if rankings[key]:
                cumulative[key] = self._rank_block(rankings[key], top_n)
        if cumulative:
            snapshot["cumulative"] = cumulative
        return snapshot

    @staticmethod
    def _rank_block(rows: Sequence[Dict[str, Any]], top_n: int) -> Dict[str, List[Dict[str, Any]]]:
        ranked = sorted(rows, key=lambda row: row["net_inflow"], reverse=True)
        return {
            "top": [SectorFlowService._to_rank_item(row) for row in ranked[:top_n]],
            "bottom": [SectorFlowService._to_rank_item(row) for row in reversed(ranked[-top_n:])],
        }

    def _load_ths_inflows(self, board_type: str, period: str) -> List[Dict[str, Any]]:
        try:
            from data_provider.akshare_fetcher import fetch_sector_net_inflows_ths

            return fetch_sector_net_inflows_ths(board_type=board_type, period=period) or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("[板块资金] 同花顺资金流获取失败(%s/%s): %s", board_type, period, exc)
            return []

    @staticmethod
    def _to_rank_item(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "code": row["code"],
            "name": row["name"],
            "net_inflow": _to_yi(row["net_inflow"]),
        }

    def _align_series(
        self,
        candidates: Sequence[Dict[str, Any]],
        minutes: Dict[str, Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], List[str], str, List[str]]:
        """按基准交易日时间轴对齐各板块分钟曲线，并换算为亿元。"""
        valid = [
            (row, minutes[row["code"]])
            for row in candidates
            if minutes.get(row["code"]) and minutes[row["code"]].get("times")
        ]
        if not valid:
            return [], [], "", []

        base_data = max(valid, key=lambda item: len(item[1]["times"]))[1]
        times: List[str] = list(base_data["times"])
        trade_date = str(base_data.get("trade_date") or "")

        series: List[Dict[str, Any]] = []
        warnings: List[str] = []
        for row, data in valid:
            name = str(data.get("name") or row["name"])
            if data.get("trade_date") != trade_date:
                warnings.append(f"{name} 分钟资金流交易日不一致，已跳过")
                continue
            lookup = dict(zip(data["times"], data["values"]))
            aligned: List[float] = []
            last_value = 0.0
            for label in times:
                value = lookup.get(label)
                if value is not None:
                    last_value = float(value)
                aligned.append(_to_yi(last_value))
            series.append({
                "code": row["code"],
                "name": name,
                "net_inflow": _to_yi(float(data["values"][-1])),
                "values": aligned,
            })

        missing = [row["name"] for row in candidates if not minutes.get(row["code"])]
        if missing:
            warnings.append(f"部分板块分钟资金流缺失: {','.join(missing[:5])}")
        return series, times, trade_date, warnings

    def _build_daily_section(
        self,
        candidates: Sequence[Dict[str, Any]],
        series: Sequence[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """构建日线净流入区块；整块取不到返回 None（不下发 daily 键）。"""
        plottable = {item["code"] for item in series}
        targets = [row for row in candidates if row["code"] in plottable]
        if not targets:
            return None

        codes = [row["code"] for row in targets]
        daily = self._load_daily(codes)
        if not daily:
            return None
        return self._align_daily(targets, daily, self._load_top_stocks(codes))

    def _align_daily(
        self,
        candidates: Sequence[Dict[str, Any]],
        daily: Dict[str, Dict[str, Any]],
        top_stocks: Dict[str, List[Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        """按交易日并集对齐日线序列（缺失记 None），并换算为亿元。"""
        valid = [
            (row, daily[row["code"]])
            for row in candidates
            if daily.get(row["code"]) and daily[row["code"]].get("dates")
        ]
        if not valid:
            return None

        dates = sorted({date for _, data in valid for date in data["dates"]})
        if not dates:
            return None

        series: List[Dict[str, Any]] = []
        for row, data in valid:
            lookup = dict(zip(data["dates"], data["values"]))
            values: List[Optional[float]] = []
            for label in dates:
                value = lookup.get(label)
                values.append(None if value is None else _to_yi(float(value)))

            item: Dict[str, Any] = {
                "code": row["code"],
                "name": str(data.get("name") or row["name"]),
                "values": values,
            }
            stocks = self._to_stock_items(top_stocks.get(row["code"]) or [])
            if stocks:
                item["top_stocks"] = stocks
            series.append(item)

        return {"unit": "亿元", "dates": dates, "series": series}

    @staticmethod
    def _to_stock_items(stocks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for stock in stocks[:_MAX_TOP_STOCKS]:
            net_inflow = stock.get("net_inflow")
            if net_inflow is None:
                continue
            change_pct = stock.get("change_pct")
            items.append({
                "code": stock.get("code"),
                "name": stock.get("name"),
                "change_pct": None if change_pct is None else round(float(change_pct), 2),
                "net_inflow": _to_yi(float(net_inflow)),
            })
        return items

    # ------------------------------------------------------------------
    # 数据获取与缓存
    # ------------------------------------------------------------------

    def _load_boards(self) -> Tuple[List[Dict[str, str]], List[str]]:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _BOARD_CACHE.get("cn")
            if cached and (now - cached["ts"]) < cached["ttl"]:
                return list(cached["boards"]), list(cached["warnings"])

        warnings: List[str] = []
        boards = self._parse_watchlist()
        if boards:
            warnings.append("使用 SECTOR_FLOW_WATCHLIST 指定的板块清单")
        else:
            try:
                from data_provider.akshare_fetcher import fetch_sector_board_list

                boards = fetch_sector_board_list()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[板块资金] 获取板块清单失败: %s", exc)
                boards = []
            boards = [board for board in boards if not _is_excluded_board(board.get("name", ""))]

        ttl = _BOARD_CACHE_TTL_SECONDS if boards else _EMPTY_BOARD_CACHE_TTL_SECONDS
        with _CACHE_LOCK:
            _BOARD_CACHE["cn"] = {
                "ts": time.monotonic(),
                "boards": list(boards),
                "warnings": list(warnings),
                "ttl": ttl,
            }
        return boards, warnings

    def _parse_watchlist(self) -> List[Dict[str, str]]:
        raw = getattr(self.config, "sector_flow_watchlist", None)
        if not isinstance(raw, str) or not raw.strip():
            return []

        boards: List[Dict[str, str]] = []
        seen = set()
        for entry in raw.split(","):
            text = entry.strip()
            if not text:
                continue
            label, sep, code_part = text.partition(":")
            label = label.strip()
            code = (code_part if sep else label).strip().upper()
            if not code.startswith("BK") or code in seen:
                continue
            seen.add(code)
            boards.append({"code": code, "name": "" if label.upper() == code else label, "type": "watchlist"})
        return boards

    def _load_inflows(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        try:
            from data_provider.akshare_fetcher import fetch_sector_net_inflows

            return fetch_sector_net_inflows(list(codes)) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[板块资金] 获取板块主力净流入失败: %s", exc)
            return {}

    def _load_minutes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        if not codes:
            return {}

        def _fetch(code: str) -> Tuple[str, Optional[Dict[str, Any]]]:
            try:
                from data_provider.akshare_fetcher import fetch_sector_flow_minutes

                return code, fetch_sector_flow_minutes(code)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[板块资金] 板块 %s 分钟资金流获取失败: %s", code, exc)
                return code, None

        result: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=max(1, min(_MAX_CONCURRENCY, len(codes)))) as pool:
            for code, data in pool.map(_fetch, codes):
                if data:
                    result[code] = data
        return result

    def _load_daily(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        if not codes:
            return {}

        def _fetch(code: str) -> Tuple[str, Optional[Dict[str, Any]]]:
            try:
                from data_provider.akshare_fetcher import fetch_sector_net_inflow_daily

                return code, fetch_sector_net_inflow_daily(code, days=_DAILY_LOOKBACK_DAYS)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[板块资金] 板块 %s 日线资金流获取失败: %s", code, exc)
                return code, None

        result: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=max(1, min(_MAX_CONCURRENCY, len(codes)))) as pool:
            for code, data in pool.map(_fetch, codes):
                if data:
                    result[code] = data
        return result

    def _load_top_stocks(self, codes: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
        if not codes:
            return {}

        def _fetch(code: str) -> Tuple[str, List[Dict[str, Any]]]:
            try:
                from data_provider.akshare_fetcher import fetch_sector_top_stocks

                return code, fetch_sector_top_stocks(code, limit=_MAX_TOP_STOCKS) or []
            except Exception as exc:  # noqa: BLE001
                logger.warning("[板块资金] 板块 %s 成分股资金流获取失败: %s", code, exc)
                return code, []

        result: Dict[str, List[Dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=max(1, min(_MAX_CONCURRENCY, len(codes)))) as pool:
            for code, stocks in pool.map(_fetch, codes):
                if stocks:
                    result[code] = stocks
        return result
