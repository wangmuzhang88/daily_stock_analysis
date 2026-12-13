# -*- coding: utf-8 -*-
"""Tests for CLI stock-list token classification guards."""

from main import _classify_stock_list_tokens


def test_rejects_four_digit_bare_code():
    """PowerShell 把 002922 当整数传成 2922 时，必须整批拒绝而不是当港股分析。"""

    assert _classify_stock_list_tokens(["560780", "2922"], entry_label="--stocks") is None


def test_keeps_leading_zero_code():
    codes, targets = _classify_stock_list_tokens(["002922"], entry_label="--stocks")

    assert codes == ["002922"]
    assert targets[0].canonical_id == "sz002922"


def test_keeps_six_digit_a_share_code():
    codes, targets = _classify_stock_list_tokens(["600685", "000001"], entry_label="--stocks")

    assert codes == ["600685", "000001"]
    assert [t.canonical_id for t in targets] == ["sh600685", "sz000001"]


def test_prefixed_hk_code_is_not_treated_as_zero_loss():
    """显式 hk 前缀的 5 位港股代码不受 4 位裸数字规则影响。"""

    resolved = _classify_stock_list_tokens(["hk00700"], entry_label="--stocks")

    assert resolved is not None
    assert resolved[0] == ["HK00700"]
