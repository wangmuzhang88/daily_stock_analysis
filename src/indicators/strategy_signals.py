# -*- coding: utf-8 -*-
"""把 ``strategies/*.yaml`` 里的文字规则落成可执行、可回归的信号函数。

约定：
- 输入是已按时间升序排列的日线 DataFrame，至少包含 open/high/low/close/volume；
- 最后一个交易日是「昨日」，需要盘中数据的策略（低开涨停套利）由调用方传 ``today_open``；
- 每个函数只做判定与打分建议，不读数据库、不发请求，异常输入以「数据不足」返回。

阈值与评分调整全部对齐 YAML 里的 ``instructions``，改动时两边要同步。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from src.indicators.tdx_formula import (
    COUNT,
    HHV,
    LLV,
    MA,
    REF,
)

_COLUMN_ALIASES: Dict[str, Sequence[str]] = {
    "open": ("open", "开盘", "开盘价"),
    "high": ("high", "最高", "最高价"),
    "low": ("low", "最低", "最低价"),
    "close": ("close", "收盘", "收盘价"),
    "volume": ("volume", "vol", "成交量"),
}


@dataclass(frozen=True)
class StrategySignal:
    """单个策略在最新一根 K 线上的判定结果。"""

    strategy: str
    triggered: bool
    verdict: str
    score_delta: int
    reasons: Tuple[str, ...] = ()
    metrics: Dict[str, Any] = field(default_factory=dict)


def _normalize(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    if df is None or len(df) == 0:
        return None
    lookup = {str(column).strip().lower(): column for column in df.columns}
    resolved: Dict[str, str] = {}
    for target, aliases in _COLUMN_ALIASES.items():
        for alias in aliases:
            source = lookup.get(alias.lower())
            if source is not None:
                resolved[target] = source
                break
        if target not in resolved:
            return None
    frame = df[[resolved[key] for key in _COLUMN_ALIASES]].copy()
    frame.columns = list(_COLUMN_ALIASES)
    return frame.astype(float)


def _insufficient(strategy: str, bars: int, required: int) -> StrategySignal:
    return StrategySignal(
        strategy=strategy,
        triggered=False,
        verdict="数据不足，无法判定",
        score_delta=0,
        reasons=(f"仅有 {bars} 根 K 线，至少需要 {required} 根",),
        metrics={"bars": bars},
    )


def bull_trend_signal(
    df: pd.DataFrame,
    *,
    max_deviation: float = 0.08,
    volume_multiple: float = 1.5,
) -> StrategySignal:
    """默认多头趋势：MA5 >= MA10 >= MA20 且 MA20 斜率向上。"""

    frame = _normalize(df)
    if frame is None or len(frame) < 25:
        return _insufficient("bull_trend", 0 if frame is None else len(frame), 25)

    close, volume = frame["close"], frame["volume"]
    ma5, ma10, ma20 = MA(close, 5), MA(close, 10), MA(close, 20)
    last = -1
    stacked = bool(ma5.iloc[last] >= ma10.iloc[last] >= ma20.iloc[last])
    slope_up = bool(ma20.iloc[last] > REF(ma20, 5).iloc[last])
    close_now = float(close.iloc[last])
    ma20_now = float(ma20.iloc[last])
    deviation = (close_now - float(ma5.iloc[last])) / float(ma5.iloc[last])

    reasons: list[str] = []
    score = 0
    if stacked and slope_up:
        score += 12
        reasons.append("MA5 >= MA10 >= MA20 且 MA20 斜率向上，多头结构成立")
    else:
        reasons.append(
            "均线未形成多头排列" if not stacked else "MA20 斜率未向上，趋势强度不足"
        )

    pullback_stable = (
        float(frame["low"].iloc[last]) <= ma20_now * 1.01
        and close_now > ma20_now
        and close_now > float(frame["open"].iloc[last])
    )
    if pullback_stable:
        score += 8
        reasons.append("回踩 MA20 未破并收阳，属于回踩企稳")

    prior_high = float(HHV(close, 20).shift(1).iloc[last])
    volume_ratio = float(volume.iloc[last]) / float(MA(volume, 5).iloc[last])
    if close_now > prior_high and volume_ratio >= volume_multiple:
        score += 10
        reasons.append(
            f"放量突破 20 日高点（量比 {volume_ratio:.2f}，阈值 {volume_multiple:.1f}）"
        )

    breakdown = close_now < ma20_now
    if breakdown:
        score -= 12
        reasons.append("收盘跌破 MA20，趋势转弱")

    if deviation > max_deviation and not breakdown:
        reasons.append(
            f"价格高于 MA5 达 {deviation * 100:.1f}%，追高风险上升，优先等回踩"
        )

    score = max(-12, min(30, score))
    triggered = stacked and slope_up and not breakdown
    if triggered:
        verdict = "多头结构成立，可回调分批参与" if deviation <= max_deviation else "多头结构成立但已偏离 MA5，等回踩"
    elif breakdown:
        verdict = "跌破 MA20，多头逻辑失效"
    else:
        verdict = "多头结构未成立，暂不出手"

    return StrategySignal(
        strategy="bull_trend",
        triggered=triggered,
        verdict=verdict,
        score_delta=score,
        reasons=tuple(reasons),
        metrics={
            "ma5": round(float(ma5.iloc[last]), 4),
            "ma10": round(float(ma10.iloc[last]), 4),
            "ma20": round(ma20_now, 4),
            "deviation_from_ma5": round(deviation, 4),
            "volume_ratio": round(volume_ratio, 3),
        },
    )


def _rolling_beta_r2(high: pd.Series, low: pd.Series, window: int) -> pd.DataFrame:
    log_high, log_low = np.log(high), np.log(low)
    beta = log_high.rolling(window, min_periods=window).cov(log_low) / log_low.rolling(
        window, min_periods=window
    ).var()
    r2 = log_high.rolling(window, min_periods=window).corr(log_low) ** 2
    return pd.DataFrame({"beta": beta, "r2": r2})


def _deviation_slope(deviation: pd.Series, window: int) -> Optional[float]:
    segment = deviation.iloc[-window:]
    if len(segment) < window or segment.isna().any():
        return None
    base = float(segment.iloc[0])
    normalized = segment / base if abs(base) > 1e-12 else segment
    x = np.arange(len(normalized), dtype=float)
    slope = np.polyfit(x, normalized.to_numpy(dtype=float), 1)[0]
    return float(slope * 10000)


def rsrs_momentum_signal(
    df: pd.DataFrame,
    *,
    index_df: Optional[pd.DataFrame] = None,
    beta_window: int = 18,
    zscore_window: int = 600,
    momentum_window: int = 20,
    allow_threshold: float = -0.68,
    block_threshold: float = -0.43,
    overheat_pct: float = 0.048,
    momentum_jump: float = 19.0,
) -> StrategySignal:
    """RSRS 动量择时：先用 RSRS 判断环境，再用乖离动量判断个股强度。"""

    frame = _normalize(df)
    if frame is None or len(frame) < 95:
        return _insufficient("rsrs_momentum_timing", 0 if frame is None else len(frame), 95)

    benchmark = _normalize(index_df) if index_df is not None else frame
    if benchmark is None or len(benchmark) < beta_window + 20:
        return _insufficient(
            "rsrs_momentum_timing", 0 if benchmark is None else len(benchmark), beta_window + 20
        )

    stats = _rolling_beta_r2(benchmark["high"], benchmark["low"], beta_window)
    effective_window = min(zscore_window, max(20, int(stats["beta"].notna().sum())))
    beta = stats["beta"]
    zscore = (
        beta - beta.rolling(effective_window, min_periods=effective_window).mean()
    ) / beta.rolling(effective_window, min_periods=effective_window).std(ddof=0)
    rsrs_series = (zscore * stats["r2"]).dropna()
    if rsrs_series.empty:
        return _insufficient("rsrs_momentum_timing", len(benchmark), beta_window + effective_window)
    rsrs = float(rsrs_series.iloc[-1])

    close = frame["close"]
    deviation = close / MA(close, 90) - 1
    momentum = _deviation_slope(deviation, momentum_window)
    if momentum is None:
        return _insufficient("rsrs_momentum_timing", len(frame), 90 + momentum_window)
    previous_momentum = _deviation_slope(deviation.iloc[:-1], momentum_window)

    change_pct = float(close.iloc[-1] / close.iloc[-2] - 1)
    ma20 = float(MA(close, 20).iloc[-1])
    close_now = float(close.iloc[-1])

    reasons: list[str] = []
    allowed = rsrs > allow_threshold
    blocked = rsrs < block_threshold
    if blocked:
        reasons.append(f"RSRS={rsrs:.2f} 低于 {block_threshold}，禁止开新仓")
    elif allowed:
        reasons.append(f"RSRS={rsrs:.2f} 高于 {allow_threshold}，环境允许开仓")
    else:
        reasons.append(f"RSRS={rsrs:.2f} 处于中性区间，不新增仓位")

    if momentum > 0:
        reasons.append(f"乖离动量分为 {momentum:.1f}，动量延续")
    else:
        reasons.append(f"乖离动量分为 {momentum:.1f}，动能转负")

    overheated = change_pct > overheat_pct
    if overheated:
        reasons.append(f"当日涨幅 {change_pct * 100:.2f}% 超过 {overheat_pct * 100:.1f}%，视为过热")
    if previous_momentum is not None and momentum - previous_momentum > momentum_jump:
        reasons.append(
            f"动量分单日跳升 {momentum - previous_momentum:.1f}，属于脉冲异动"
        )
    below_ma20 = close_now / ma20 < 1.0
    if below_ma20:
        reasons.append("收盘低于 MA20，触发止损提示")

    if allowed and momentum > 0:
        score = 10
    elif blocked or momentum <= 0:
        score = -12
    else:
        score = 0

    triggered = allowed and not blocked and momentum > 0 and not overheated and not below_ma20
    if triggered:
        verdict = "环境允许且动量延续，可按计划分批"
    elif blocked:
        verdict = "RSRS 禁止开新仓，已有仓位考虑减仓"
    elif below_ma20:
        verdict = "跌破 MA20，先止损再谈参与"
    elif overheated:
        verdict = "当日过热，不开新仓"
    else:
        verdict = "动量不支持，暂不加仓"

    return StrategySignal(
        strategy="rsrs_momentum_timing",
        triggered=triggered,
        verdict=verdict,
        score_delta=score,
        reasons=tuple(reasons),
        metrics={
            "rsrs": round(rsrs, 4),
            "window_bars": effective_window,
            "approx_window": effective_window < zscore_window,
            "momentum": round(momentum, 3),
            "momentum_jump": None if previous_momentum is None else round(momentum - previous_momentum, 3),
            "change_pct": round(change_pct, 4),
            "close_to_ma20": round(close_now / ma20, 4),
        },
    )


def _limit_pct(code: Optional[str], name: Optional[str]) -> float:
    text = str(code or "").strip().lower()
    digits = "".join(ch for ch in text if ch.isdigit())
    if "st" in str(name or "").lower():
        return 0.05
    if digits.startswith(("688", "30")):
        return 0.20
    if digits.startswith(("4", "8")) and len(digits) == 6:
        return 0.30
    return 0.10


def _limit_up_price(previous_close: float, pct: float) -> float:
    return round(previous_close * (1 + pct), 2)


def gap_down_limit_up_signal(
    df: pd.DataFrame,
    *,
    today_open: float,
    code: Optional[str] = None,
    name: Optional[str] = None,
    position_window: int = 60,
    open_range: Tuple[float, float] = (0.96, 0.97),
    min_bars: int = 250,
) -> StrategySignal:
    """低开涨停套利：昨日首板 + 60 日区间下半区 + 今日低开 3%-4%。"""

    frame = _normalize(df)
    if frame is None or len(frame) < position_window + 10:
        return _insufficient("gap_down_limit_up_arb", 0 if frame is None else len(frame), position_window + 10)

    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    blockers: list[str] = []
    if "st" in str(name or "").lower():
        blockers.append("ST 标的，策略排除")
    if digits.startswith(("688", "30")) or (digits.startswith(("4", "8")) and len(digits) == 6):
        blockers.append("科创板/创业板/北交所标的，策略排除")
    if len(frame) < min_bars:
        blockers.append(f"仅 {len(frame)} 根 K 线，上市不足 {min_bars} 个交易日，按次新股排除")
    if not today_open or today_open <= 0:
        blockers.append("缺少今日开盘价，无法判定低开幅度")

    pct = _limit_pct(code, name)
    previous_close = float(frame["close"].iloc[-1])
    prior_close = float(frame["close"].iloc[-2])
    limit_price = _limit_up_price(prior_close, pct)
    yesterday_limit_up = abs(previous_close - limit_price) <= 0.011
    if not yesterday_limit_up:
        blockers.append(
            f"昨日收盘 {previous_close:.2f} 不等于涨停价 {limit_price:.2f}，无首板前提"
        )

    if yesterday_limit_up:
        previous_series = REF(frame["close"], 1)
        limit_series = (previous_series * (1 + pct)).round(2)
        hit_flags = ((frame["close"] - limit_series).abs() <= 0.011).astype(float)
        board_count = float(COUNT(hit_flags, 10).iloc[-1])
        if board_count > 1:
            blockers.append(f"近 10 日涨停 {int(board_count)} 次，属于连板股，策略排除")
    else:
        board_count = float("nan")

    high = float(HHV(frame["high"], position_window).iloc[-1])
    low = float(LLV(frame["low"], position_window).iloc[-1])
    relative_position = (previous_close - low) / (high - low) if high > low else 1.0
    if relative_position > 0.5:
        blockers.append(f"60 日相对位置 {relative_position:.2f} 高于 0.5，位置偏高")

    open_ratio = today_open / previous_close if previous_close else float("nan")
    low_bound, high_bound = open_range
    if today_open and previous_close:
        if open_ratio < low_bound:
            blockers.append(f"低开 {abs(open_ratio - 1) * 100:.2f}% 过度，承接失败风险高")
        elif open_ratio > high_bound:
            blockers.append(f"低开仅 {abs(open_ratio - 1) * 100:.2f}%，分歧不足")

    triggered = not blockers
    if triggered:
        verdict = "满足全部前提，可日内参与，收盘前清仓"
        score = 10
        reasons = (
            f"昨日首板涨停（{limit_price:.2f}）且近 10 日仅 1 次涨停",
            f"60 日相对位置 {relative_position:.2f}，处于区间下半区",
            f"今日低开 {abs(open_ratio - 1) * 100:.2f}%（{open_ratio:.3f}），落在 3%-4% 区间",
        )
    else:
        verdict = "不可做：" + "；".join(blockers[:2])
        score = -10 if any("连板" in item or "位置偏高" in item for item in blockers) else 0
        reasons = tuple(blockers)

    return StrategySignal(
        strategy="gap_down_limit_up_arb",
        triggered=triggered,
        verdict=verdict,
        score_delta=score,
        reasons=reasons,
        metrics={
            "limit_pct": pct,
            "limit_price": limit_price,
            "previous_close": round(previous_close, 4),
            "open_ratio": round(open_ratio, 4) if previous_close else None,
            "relative_position": round(relative_position, 4),
            "board_count_10d": None if board_count != board_count else int(board_count),
        },
    )
