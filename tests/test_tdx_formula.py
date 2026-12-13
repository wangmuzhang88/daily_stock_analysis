# -*- coding: utf-8 -*-
"""通达信公式原语的 golden 测试：固定输入 -> 固定输出。"""

import numpy as np
import pandas as pd
import pytest

from src.indicators.tdx_formula import (
    BARSLAST,
    COUNT,
    CROSS,
    DIFF,
    EMA,
    HHV,
    IF,
    LLV,
    MA,
    REF,
    SMA,
    STD,
    SUM,
)


def test_ma_matches_rolling_mean():
    result = MA([1, 2, 3, 4], 2)

    assert pd.isna(result.iloc[0])
    assert result.iloc[1:].tolist() == [1.5, 2.5, 3.5]


def test_ema_uses_recursive_smoothing():
    result = EMA([1, 2, 3], 2)

    assert result.iloc[0] == pytest.approx(1.0)
    assert result.iloc[1] == pytest.approx(5 / 3)
    assert result.iloc[2] == pytest.approx(2.5555555555555554)


def test_sma_follows_tdx_weighting():
    flat = SMA([1, 1, 1], 3, 1)
    ramp = SMA([1, 2, 3], 3, 1)

    assert flat.tolist() == [1.0, 1.0, 1.0]
    assert ramp.iloc[0] == pytest.approx(1.0)
    assert ramp.iloc[1] == pytest.approx(4 / 3)
    assert ramp.iloc[2] == pytest.approx(17 / 9)


def test_ref_and_diff_shift_values():
    assert REF([1, 2, 3], 1).iloc[1:].tolist() == [1.0, 2.0]
    assert DIFF([5, 7, 10]).iloc[1:].tolist() == [2.0, 3.0]


def test_std_uses_population_formula():
    assert STD([1, 2, 3], 3).iloc[-1] == pytest.approx(float(np.std([1, 2, 3])))


def test_sum_and_extremes():
    assert SUM([1, 2, 3], 2).iloc[1:].tolist() == [3.0, 5.0]
    assert HHV([3, 1, 4], 2).iloc[1:].tolist() == [3.0, 4.0]
    assert LLV([3, 1, 4], 2).iloc[1:].tolist() == [1.0, 1.0]
    assert HHV([3, 1, 4], 0).iloc[-1] == 4.0


def test_cross_detects_upward_break():
    result = CROSS([1, 2, 3], [2, 2, 2])

    assert result.tolist() == [False, False, True]


def test_count_and_barslast():
    assert COUNT([False, True, True], 2).iloc[1:].tolist() == [1.0, 2.0]

    bars = BARSLAST([False, True, False, False, True])
    assert np.isnan(bars.iloc[0])
    assert bars.iloc[1:].tolist() == [0.0, 1.0, 2.0, 0.0]


def test_if_selects_branch():
    result = IF([1, 0, 1], [10, 20, 30], [40, 50, 60])

    assert result.tolist() == [10.0, 50.0, 30.0]
