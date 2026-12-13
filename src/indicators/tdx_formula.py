# -*- coding: utf-8 -*-
"""通达信公式语义的指标原语。

只保留策略信号真正需要的部分：全部输入输出都是 ``pandas.Series``，索引对齐，
不在内部做任何排序或去空值，便于在策略里像写通达信公式一样组合：

    ma5, ma20 = MA(close, 5), MA(close, 20)
    bull = (ma5 > ma20) & CROSS(close, ma20)
"""

from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

SeriesLike = Union[pd.Series, list, tuple, np.ndarray]


def _series(value: SeriesLike) -> pd.Series:
    if isinstance(value, pd.Series):
        return value.astype(float)
    return pd.Series(value, dtype=float)


def MA(value: SeriesLike, period: int) -> pd.Series:
    """简单移动平均。"""

    return _series(value).rolling(period, min_periods=period).mean()


def EMA(value: SeriesLike, period: int) -> pd.Series:
    """指数移动平均（通达信 EMA 口径，等价于 span=period 的递归平滑）。"""

    return _series(value).ewm(span=period, adjust=False).mean()


def SMA(value: SeriesLike, period: int, weight: int = 1) -> pd.Series:
    """通达信 ``SMA(X, N, M)``：``Y = (M * X + (N - M) * Y') / N``。"""

    return _series(value).ewm(alpha=float(weight) / float(period), adjust=False).mean()


def REF(value: SeriesLike, period: int = 1) -> pd.Series:
    """引用 ``period`` 根 K 线之前的值。"""

    return _series(value).shift(period)


def DIFF(value: SeriesLike, period: int = 1) -> pd.Series:
    """与 ``period`` 根 K 线之前的差值。"""

    return _series(value).diff(period)


def STD(value: SeriesLike, period: int) -> pd.Series:
    """总体标准差（通达信 STD 用总体口径，非样本口径）。"""

    return _series(value).rolling(period, min_periods=period).std(ddof=0)


def SUM(value: SeriesLike, period: int) -> pd.Series:
    """区间求和；``period <= 0`` 时从首根 K 线累加。"""

    series = _series(value)
    if period <= 0:
        return series.expanding().sum()
    return series.rolling(period, min_periods=period).sum()


def HHV(value: SeriesLike, period: int) -> pd.Series:
    """区间最高值；``period <= 0`` 时取历史最高。"""

    series = _series(value)
    if period <= 0:
        return series.expanding().max()
    return series.rolling(period, min_periods=period).max()


def LLV(value: SeriesLike, period: int) -> pd.Series:
    """区间最低值；``period <= 0`` 时取历史最低。"""

    series = _series(value)
    if period <= 0:
        return series.expanding().min()
    return series.rolling(period, min_periods=period).min()


def CROSS(left: SeriesLike, right: SeriesLike) -> pd.Series:
    """上穿：本根 ``left > right`` 且上一根 ``left <= right``。"""

    left_series, right_series = _series(left), _series(right)
    now = left_series > right_series
    before = REF(left_series, 1) <= REF(right_series, 1)
    return (now & before).fillna(False)


def COUNT(condition: SeriesLike, period: int) -> pd.Series:
    """区间内条件成立的根数；``period <= 0`` 时从首根 K 线累计。"""

    flags = _series(condition).fillna(0.0).astype(float)
    if period <= 0:
        return flags.cumsum()
    return flags.rolling(period, min_periods=period).sum()


def BARSLAST(condition: SeriesLike) -> pd.Series:
    """距离上一次条件成立经过的根数，最近一次成立为 0，从未成立为 NaN。"""

    flags = _series(condition).fillna(0.0).astype(float) > 0
    positions = np.arange(len(flags), dtype=float)
    last_hit = pd.Series(np.where(flags.to_numpy(), positions, np.nan)).ffill()
    return pd.Series(positions - last_hit.to_numpy(), index=flags.index)


def IF(condition: SeriesLike, when_true: SeriesLike, when_false: SeriesLike) -> pd.Series:
    """条件取值。"""

    cond = _series(condition).fillna(0.0).astype(bool)
    true_values = _series(when_true).to_numpy()
    false_values = _series(when_false).to_numpy()
    return pd.Series(np.where(cond.to_numpy(), true_values, false_values), index=cond.index)
