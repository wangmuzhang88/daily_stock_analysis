# -*- coding: utf-8 -*-
"""板块资金动向服务单测（不联网，全部 monkeypatch 数据层函数）。"""

from types import SimpleNamespace

import pytest

from src.services import sector_flow_service as service_module
from src.services.sector_flow_service import SectorFlowService, _is_excluded_board


def _config(enabled=True, top_n=10, watchlist=None, fallback=None):
    return SimpleNamespace(
        sector_flow_enabled=enabled,
        sector_flow_top_n=top_n,
        sector_flow_watchlist=watchlist,
        sector_flow_fallback_source=fallback,
    )


def _minutes(code, name, values, trade_date="2026-11-27", times=None):
    labels = times or [f"09:{31 + index:02d}" for index in range(len(values))]
    return {
        "code": code,
        "name": name,
        "trade_date": trade_date,
        "times": list(labels),
        "values": list(values),
    }


class _Recorder:
    """记录数据层调用次数，便于验证缓存与降级。"""

    def __init__(self, boards=None, inflows=None, minutes=None, daily=None, top_stocks=None):
        self.boards = list(boards or [])
        self.inflows = dict(inflows or {})
        self.minutes = dict(minutes or {})
        self.daily = dict(daily or {})
        self.top_stocks = dict(top_stocks or {})
        self.board_calls = 0
        self.inflow_calls = 0
        self.minute_calls = []
        self.daily_calls = []
        self.top_stock_calls = []


@pytest.fixture(autouse=True)
def _clear_cache():
    service_module.reset_cache()
    yield
    service_module.reset_cache()


@pytest.fixture
def patch_data_layer(monkeypatch):
    def _patch(recorder):
        import data_provider.akshare_fetcher as fetcher_module

        def fake_boards(timeout=10.0):
            recorder.board_calls += 1
            return list(recorder.boards)

        def fake_inflows(codes, timeout=10.0, batch_size=200, max_workers=4):
            recorder.inflow_calls += 1
            return {code: recorder.inflows[code] for code in codes if code in recorder.inflows}

        def fake_minutes(secid, timeout=10.0):
            recorder.minute_calls.append(secid)
            return recorder.minutes.get(secid)

        def fake_daily(secid, days=60, timeout=10.0):
            recorder.daily_calls.append(secid)
            return recorder.daily.get(secid)

        def fake_top_stocks(secid, limit=10, timeout=10.0):
            recorder.top_stock_calls.append(secid)
            return list(recorder.top_stocks.get(secid, []))

        monkeypatch.setattr(fetcher_module, "fetch_sector_board_list", fake_boards)
        monkeypatch.setattr(fetcher_module, "fetch_sector_net_inflows", fake_inflows)
        monkeypatch.setattr(fetcher_module, "fetch_sector_flow_minutes", fake_minutes)
        monkeypatch.setattr(fetcher_module, "fetch_sector_net_inflow_daily", fake_daily)
        monkeypatch.setattr(fetcher_module, "fetch_sector_top_stocks", fake_top_stocks)

    return _patch


def _boards(*items):
    return [{"code": code, "name": name, "type": "board"} for code, name in items]


def _daily(code, name, dates, values):
    return {"code": code, "name": name, "dates": list(dates), "values": list(values)}


def test_disabled_returns_none_without_requests(patch_data_layer):
    recorder = _Recorder(boards=_boards(("BK1036", "半导体")))
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config(enabled=False))

    assert service.build_snapshot() is None
    assert service.build_context_line() == ""
    assert recorder.board_calls == 0
    assert recorder.inflow_calls == 0
    assert recorder.minute_calls == []


def test_disabled_strict_truthy_not_enough():
    """非布尔真值不应开启外部请求（防测试对象/MagicMock 误触发）。"""
    service = SectorFlowService(config=SimpleNamespace(sector_flow_enabled=1))
    assert service.build_snapshot() is None


def test_builds_snapshot_from_full_board_list(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体"), ("BK0447", "通信设备")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 23824183528.0},
            "BK0447": {"name": "通信设备", "net_inflow": -3080000000.0},
        },
        minutes={
            "BK1036": _minutes("BK1036", "半导体", [100.0, 23824183528.0]),
            "BK0447": _minutes("BK0447", "通信设备", [-10.0, -3080000000.0]),
        },
    )
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config())

    snapshot = service.build_snapshot()

    assert snapshot is not None
    assert snapshot["schema_version"] == "sector-fund-flow-v1"
    assert snapshot["status"] == "ok"
    assert snapshot["trade_date"] == "2026-11-27"
    assert snapshot["board_count"] == 2
    assert snapshot["times"] == ["09:31", "09:32"]
    assert [row["name"] for row in snapshot["ranking"]["top"]] == ["半导体", "通信设备"]
    assert [row["name"] for row in snapshot["ranking"]["bottom"]] == ["通信设备", "半导体"]
    assert snapshot["series"][0]["net_inflow"] == 238.24
    assert recorder.board_calls == 1
    assert recorder.inflow_calls == 1


def test_units_converted_to_yi(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体")),
        inflows={"BK1036": {"name": "半导体", "net_inflow": 23824183528.0}},
        minutes={"BK1036": _minutes("BK1036", "半导体", [1234567890.0, 23824183528.0])},
    )
    patch_data_layer(recorder)
    snapshot = SectorFlowService(config=_config()).build_snapshot()

    assert snapshot["unit"] == "亿元"
    assert snapshot["series"][0]["values"] == [12.35, 238.24]
    assert snapshot["ranking"]["top"][0]["net_inflow"] == 238.24


def test_wide_and_label_boards_are_excluded(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(
            ("BK1036", "半导体"),
            ("BK0596", "融资融券"),
            ("BK0500", "HS300_"),
            ("BK0501", "大盘股"),
            ("BK0502", "2026中报预增"),
            ("BK0503", "长期破净"),
        ),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 23800000000.0},
            "BK0596": {"name": "融资融券", "net_inflow": 101000000000.0},
            "BK0500": {"name": "HS300_", "net_inflow": 38300000000.0},
            "BK0501": {"name": "大盘股", "net_inflow": 52400000000.0},
            "BK0502": {"name": "2026中报预增", "net_inflow": 46100000000.0},
            "BK0503": {"name": "长期破净", "net_inflow": -2200000000.0},
        },
        minutes={"BK1036": _minutes("BK1036", "半导体", [100.0, 23800000000.0])},
    )
    patch_data_layer(recorder)
    snapshot = SectorFlowService(config=_config()).build_snapshot()

    names = [row["name"] for row in snapshot["ranking"]["top"]]
    assert names == ["半导体"]
    assert snapshot["board_count"] == 1


@pytest.mark.parametrize(
    "name,expected",
    [
        ("半导体", False),
        ("5G概念", False),
        ("CPO概念", False),
        ("融资融券", True),
        ("大盘成长", True),
        ("科技风格", True),
        ("HS300_", True),
        ("2026中报预增", True),
        ("近期新高", True),
        ("基金增仓", True),
        ("参股银行", True),
        ("同花顺漂亮100", True),
        ("高股息精选", True),
        ("", True),
    ],
)
def test_is_excluded_board_rules(name, expected):
    assert _is_excluded_board(name) is expected


def test_watchlist_overrides_board_list(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK9999", "不应被使用")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 1000000000.0},
            "BK1031": {"name": "光伏设备", "net_inflow": -500000000.0},
        },
        minutes={
            "BK1036": _minutes("BK1036", "半导体", [1.0, 1000000000.0]),
            "BK1031": _minutes("BK1031", "光伏设备", [1.0, -500000000.0]),
        },
    )
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config(watchlist="半导体:BK1036,BK1031"))

    snapshot = service.build_snapshot()

    assert snapshot is not None
    assert recorder.board_calls == 0
    assert set(recorder.minute_calls) == {"BK1036", "BK1031"}
    assert [row["name"] for row in snapshot["ranking"]["top"]] == ["半导体", "光伏设备"]
    assert any("SECTOR_FLOW_WATCHLIST" in item for item in snapshot["warnings"])


def test_empty_board_list_returns_none(patch_data_layer):
    recorder = _Recorder(boards=[])
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config())

    assert service.build_snapshot() is None
    assert recorder.inflow_calls == 0


def test_empty_inflows_returns_none(patch_data_layer):
    recorder = _Recorder(boards=_boards(("BK1036", "半导体")))
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config())

    assert service.build_snapshot() is None
    assert recorder.minute_calls == []


def test_all_minutes_missing_returns_none(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体")),
        inflows={"BK1036": {"name": "半导体", "net_inflow": 1000000000.0}},
        minutes={},
    )
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config())

    assert service.build_snapshot() is None


def test_partial_when_some_minutes_missing(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体"), ("BK0447", "通信设备")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 2000000000.0},
            "BK0447": {"name": "通信设备", "net_inflow": 1000000000.0},
        },
        minutes={"BK1036": _minutes("BK1036", "半导体", [1.0, 2000000000.0])},
    )
    patch_data_layer(recorder)
    snapshot = SectorFlowService(config=_config()).build_snapshot()

    assert snapshot["status"] == "partial"
    assert [item["code"] for item in snapshot["series"]] == ["BK1036"]
    assert any("分钟资金流缺失" in item for item in snapshot["warnings"])


def test_times_aligned_with_forward_fill(patch_data_layer):
    full_times = ["09:31", "09:32", "09:33", "09:34"]
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体"), ("BK0447", "通信设备")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 400000000.0},
            "BK0447": {"name": "通信设备", "net_inflow": 300000000.0},
        },
        minutes={
            "BK1036": _minutes("BK1036", "半导体", [1e8, 2e8, 3e8, 4e8], times=full_times),
            # 少两个点：应沿用前值，不做插值
            "BK0447": _minutes("BK0447", "通信设备", [1e8, 3e8], times=["09:31", "09:33"]),
        },
    )
    patch_data_layer(recorder)
    snapshot = SectorFlowService(config=_config()).build_snapshot()

    assert snapshot["times"] == full_times
    by_code = {item["code"]: item for item in snapshot["series"]}
    assert by_code["BK0447"]["values"] == [1.0, 1.0, 3.0, 3.0]
    assert all(len(item["values"]) == len(snapshot["times"]) for item in snapshot["series"])


def test_series_limited_to_top_n_by_absolute_inflow(patch_data_layer):
    pairs = [(f"BK{index:04d}", f"板块{index}") for index in range(1, 21)]
    recorder = _Recorder(
        boards=_boards(*pairs),
        inflows={
            code: {"name": name, "net_inflow": float(index * 1e9)}
            for index, (code, name) in enumerate(pairs, start=1)
        },
        minutes={code: _minutes(code, name, [1.0, float(index * 1e9)])
                 for index, (code, name) in enumerate(pairs, start=1)},
    )
    patch_data_layer(recorder)
    snapshot = SectorFlowService(config=_config(top_n=3)).build_snapshot()

    assert len(snapshot["series"]) == 3
    assert len(snapshot["ranking"]["top"]) == 3
    assert len(snapshot["ranking"]["bottom"]) == 3
    assert len(recorder.minute_calls) == 3
    # 按绝对值取前 3：板块20/19/18
    assert [item["code"] for item in snapshot["series"]] == ["BK0020", "BK0019", "BK0018"]


def test_top_n_out_of_range_falls_back(patch_data_layer):
    assert SectorFlowService(config=_config(top_n=0)).top_n == 1
    assert SectorFlowService(config=_config(top_n=999)).top_n == 20
    assert SectorFlowService(config=_config(top_n="bad")).top_n == 10


def test_cache_hit_avoids_duplicate_requests(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体")),
        inflows={"BK1036": {"name": "半导体", "net_inflow": 1000000000.0}},
        minutes={"BK1036": _minutes("BK1036", "半导体", [1.0, 1000000000.0])},
    )
    patch_data_layer(recorder)
    service = SectorFlowService(config=_config())

    first = service.build_snapshot()
    second = service.build_snapshot()

    assert first is not None and second is not None
    assert first["as_of"] == second["as_of"]
    assert recorder.board_calls == 1
    assert recorder.inflow_calls == 1
    assert len(recorder.minute_calls) == 1


def test_context_line_contains_top_inflows(patch_data_layer):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体"), ("BK0447", "通信设备"), ("BK1031", "光伏设备")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 23824183528.0},
            "BK0447": {"name": "通信设备", "net_inflow": 1000000000.0},
            "BK1031": {"name": "光伏设备", "net_inflow": -500000000.0},
        },
        minutes={
            "BK1036": _minutes("BK1036", "半导体", [1.0, 23824183528.0]),
            "BK0447": _minutes("BK0447", "通信设备", [1.0, 1000000000.0]),
            "BK1031": _minutes("BK1031", "光伏设备", [1.0, -500000000.0]),
        },
    )
    patch_data_layer(recorder)

    line = SectorFlowService(config=_config()).build_context_line()

    assert line.startswith("【板块资金动向】2026-11-27")
    assert "半导体 +238.2亿" in line
    assert "净流出首位：光伏设备 -5.0亿" in line


def test_context_line_empty_when_disabled():
    assert SectorFlowService(config=_config(enabled=False)).build_context_line() == ""


def test_data_layer_exception_returns_none(monkeypatch):
    import data_provider.akshare_fetcher as fetcher_module

    def boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(fetcher_module, "fetch_sector_board_list", boom)
    service = SectorFlowService(config=_config())

    assert service.build_snapshot() is None


def _two_board_recorder(**overrides):
    recorder = _Recorder(
        boards=_boards(("BK1036", "半导体"), ("BK0447", "通信设备")),
        inflows={
            "BK1036": {"name": "半导体", "net_inflow": 2000000000.0},
            "BK0447": {"name": "通信设备", "net_inflow": 1000000000.0},
        },
        minutes={
            "BK1036": _minutes("BK1036", "半导体", [1e8, 2e9]),
            "BK0447": _minutes("BK0447", "通信设备", [1e8, 1e9]),
        },
        **overrides,
    )
    return recorder


def test_daily_aligned_to_date_union_with_nulls(patch_data_layer):
    recorder = _two_board_recorder(
        daily={
            "BK1036": _daily("BK1036", "半导体", ["2026-09-01", "2026-09-02"], [1e8, 2e8]),
            # 缺少 09-02，且多出 09-03：按并集对齐，缺日补 None
            "BK0447": _daily("BK0447", "通信设备", ["2026-09-01", "2026-09-03"], [-1e8, 3e8]),
        }
    )
    patch_data_layer(recorder)

    snapshot = SectorFlowService(config=_config()).build_snapshot()

    daily = snapshot["daily"]
    assert daily["unit"] == "亿元"
    assert daily["dates"] == ["2026-09-01", "2026-09-02", "2026-09-03"]
    by_code = {item["code"]: item for item in daily["series"]}
    assert by_code["BK1036"]["values"] == [1.0, 2.0, None]
    assert by_code["BK0447"]["values"] == [-1.0, None, 3.0]
    assert set(recorder.daily_calls) == {"BK1036", "BK0447"}


def test_daily_top_stocks_converted_and_capped(patch_data_layer):
    stocks = [
        {
            "code": f"6000{index:02d}",
            "name": f"个股{index}",
            "price": 10.0,
            "change_pct": index * 0.1,
            "net_inflow": 1e8 - index * 1e7,
        }
        for index in range(12)
    ]
    recorder = _two_board_recorder(
        daily={
            "BK1036": _daily("BK1036", "半导体", ["2026-09-01"], [1e8]),
            "BK0447": _daily("BK0447", "通信设备", ["2026-09-01"], [2e8]),
        },
        top_stocks={"BK1036": stocks},
    )
    patch_data_layer(recorder)

    snapshot = SectorFlowService(config=_config()).build_snapshot()

    by_code = {item["code"]: item for item in snapshot["daily"]["series"]}
    top = by_code["BK1036"]["top_stocks"]
    assert len(top) == 10
    assert top[0] == {"code": "600000", "name": "个股0", "change_pct": 0.0, "net_inflow": 1.0}
    # 净流入换算为亿元，涨跌幅保留 2 位
    assert top[3]["change_pct"] == 0.3
    assert top[1]["net_inflow"] == 0.9
    # 取不到个股数据的板块不下发 top_stocks
    assert "top_stocks" not in by_code["BK0447"]


def test_daily_missing_omits_key_and_keeps_intraday(patch_data_layer):
    recorder = _two_board_recorder()
    patch_data_layer(recorder)

    snapshot = SectorFlowService(config=_config()).build_snapshot()

    assert "daily" not in snapshot
    assert snapshot["status"] == "ok"
    assert snapshot["unit"] == "亿元"
    assert any("日线" in item for item in snapshot["warnings"])


def test_daily_exception_does_not_break_snapshot(monkeypatch):
    import data_provider.akshare_fetcher as fetcher_module

    recorder = _two_board_recorder()

    def boom(*args, **kwargs):
        raise RuntimeError("daily down")

    monkeypatch.setattr(fetcher_module, "fetch_sector_board_list", lambda timeout=10.0: list(recorder.boards))
    monkeypatch.setattr(
        fetcher_module,
        "fetch_sector_net_inflows",
        lambda codes, **kwargs: {code: recorder.inflows[code] for code in codes if code in recorder.inflows},
    )
    monkeypatch.setattr(
        fetcher_module,
        "fetch_sector_flow_minutes",
        lambda secid, timeout=10.0: recorder.minutes.get(secid),
    )
    monkeypatch.setattr(fetcher_module, "fetch_sector_net_inflow_daily", boom)
    monkeypatch.setattr(fetcher_module, "fetch_sector_top_stocks", boom)

    snapshot = SectorFlowService(config=_config()).build_snapshot()

    assert snapshot is not None
    assert snapshot["status"] == "ok"
    assert "daily" not in snapshot
    assert len(snapshot["series"]) == 2


# ----------------------------------------------------------------------
# 同花顺降级源（东财 push2 不可用）
# ----------------------------------------------------------------------

_THS_FIXTURES = {
    ("industry", "即时"): [("半导体", 5e9), ("白酒", -2e9)],
    ("concept", "即时"): [("CPO概念", 3e9)],
    ("industry", "5日排行"): [("元件", -8.35e9)],
    ("concept", "20日排行"): [("光刻机", 1.45e9)],
}


def _patch_ths(monkeypatch, calls, fixtures=None):
    import data_provider.akshare_fetcher as fetcher_module

    data = dict(fixtures if fixtures is not None else _THS_FIXTURES)

    def fake_ths(board_type="industry", period="即时"):
        calls.append((board_type, period))
        return [
            {"code": f"THS:{name}", "name": name, "net_inflow": value}
            for name, value in data.get((board_type, period), [])
        ]

    monkeypatch.setattr(fetcher_module, "fetch_sector_net_inflows_ths", fake_ths)


def _patch_empty_eastmoney(monkeypatch):
    import data_provider.akshare_fetcher as fetcher_module

    monkeypatch.setattr(fetcher_module, "fetch_sector_board_list", lambda timeout=10.0: [])
    monkeypatch.setattr(fetcher_module, "fetch_sector_net_inflows", lambda codes, **kwargs: {})


def test_fallback_to_ths_ranking_when_eastmoney_unavailable(monkeypatch):
    _patch_empty_eastmoney(monkeypatch)
    calls = []
    _patch_ths(monkeypatch, calls)

    snapshot = SectorFlowService(config=_config(fallback="ths")).build_snapshot()

    assert snapshot is not None
    assert snapshot["status"] == "fallback"
    assert snapshot["mode"] == "ranking"
    assert snapshot["source"] == "同花顺"
    assert snapshot["unit"] == "亿元"
    assert snapshot["board_count"] == 3
    # 行业 + 概念合并排序，金额换算为亿元
    assert [row["name"] for row in snapshot["ranking"]["top"]] == ["半导体", "CPO概念", "白酒"]
    assert snapshot["ranking"]["top"][0]["net_inflow"] == 50.0
    assert [row["name"] for row in snapshot["ranking"]["bottom"]] == ["白酒", "CPO概念", "半导体"]
    # 降级视图没有分时曲线与日线
    assert "times" not in snapshot
    assert "series" not in snapshot
    assert "daily" not in snapshot
    assert snapshot["cumulative"]["d5"]["top"][0] == {
        "code": "THS:元件",
        "name": "元件",
        "net_inflow": -83.5,
    }
    assert snapshot["cumulative"]["d20"]["top"][0]["name"] == "光刻机"
    assert any("同花顺" in item for item in snapshot["warnings"])
    assert len(calls) == 6


def test_fallback_context_line_marks_ths_caliber(monkeypatch):
    _patch_empty_eastmoney(monkeypatch)
    _patch_ths(monkeypatch, [])

    line = SectorFlowService(config=_config(fallback="ths")).build_context_line()

    assert line.startswith("【板块资金动向（同花顺口径）】")
    assert "半导体 +50.0亿" in line


def test_fallback_disabled_returns_none(monkeypatch):
    _patch_empty_eastmoney(monkeypatch)
    calls = []
    _patch_ths(monkeypatch, calls)

    assert SectorFlowService(config=_config(fallback="none")).build_snapshot() is None
    assert calls == []


def test_fallback_not_used_when_eastmoney_succeeds(patch_data_layer, monkeypatch):
    calls = []
    _patch_ths(monkeypatch, calls)
    patch_data_layer(_two_board_recorder())

    snapshot = SectorFlowService(config=_config(fallback="ths")).build_snapshot()

    assert snapshot["source"] == "东方财富"
    assert calls == []


def test_failed_snapshot_is_negative_cached(monkeypatch):
    _patch_empty_eastmoney(monkeypatch)
    calls = []
    _patch_ths(monkeypatch, calls, fixtures={})
    service = SectorFlowService(config=_config(fallback="ths"))

    assert service.build_snapshot() is None
    assert len(calls) == 6
    # 负缓存期内不重复外呼
    assert service.build_snapshot() is None
    assert len(calls) == 6


def test_fallback_filters_aggregate_boards(monkeypatch):
    _patch_empty_eastmoney(monkeypatch)
    _patch_ths(monkeypatch, [], fixtures={
        ("industry", "即时"): [("半导体", 5e9)],
        ("concept", "即时"): [
            ("融资融券", -8.17e10),
            ("同花顺漂亮100", 1.89e10),
            ("高股息精选", 9.22e8),
            ("CPO概念", 3e9),
        ],
    })

    snapshot = SectorFlowService(config=_config(fallback="ths")).build_snapshot()

    assert [row["name"] for row in snapshot["ranking"]["top"]] == ["半导体", "CPO概念"]
    assert snapshot["board_count"] == 2

