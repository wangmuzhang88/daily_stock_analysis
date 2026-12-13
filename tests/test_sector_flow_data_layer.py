# -*- coding: utf-8 -*-
"""板块资金流数据层解析单测（不联网，monkeypatch requests.get）。"""

import pytest

import data_provider.akshare_fetcher as fetcher


@pytest.fixture(autouse=True)
def _reset_sector_flow_breaker(monkeypatch):
    """重置模块级熔断状态，避免用例之间互相污染。"""
    monkeypatch.setattr(fetcher, "_SECTOR_FLOW_BREAKER_UNTIL", 0.0)


class _FakeResponse:
    def __init__(self, payload=None, text=None):
        self._payload = payload
        self.text = text if text is not None else ""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


_BOARD_HTML = """
<div class="pop-cont">
    <b>B</b>
    <a href="/bkzj/BK1036.html">半导体</a>
    <a href="/bkzj/BK1031.html">光伏设备</a>
    <b>X</b>
    <a href="/bkzj/BK0147.html">新疆板块</a>
    <a href="/bkzj/BK1036.html">半导体</a>
    <a href="/bkzj/BK9999.html"></a>
</div>
"""


def _isolate_ipv4_fallback(monkeypatch):
    """默认禁止真实的 IPv4 兜底网络请求，需要时由用例自行覆盖。"""

    class _BlockedSession:
        def get(self, *args, **kwargs):
            raise fetcher.requests.exceptions.ConnectionError("ipv4 fallback blocked")

    monkeypatch.setattr(fetcher, "_ipv4_session", lambda: _BlockedSession())


def test_board_list_from_html_excludes_regions_and_duplicates(monkeypatch):
    monkeypatch.setattr(fetcher.requests, "get", lambda *args, **kwargs: _FakeResponse(text=_BOARD_HTML))

    boards = fetcher._fetch_sector_board_list_html(5.0)

    assert [item["code"] for item in boards] == ["BK1036", "BK1031"]
    assert all(item["name"] != "新疆板块" for item in boards)


def test_board_list_falls_back_from_clist_to_html(monkeypatch):
    calls = []

    def fake_get(url, *args, **kwargs):
        calls.append(url)
        if "clist" in url:
            raise fetcher.requests.exceptions.ConnectionError("blocked")
        return _FakeResponse(text=_BOARD_HTML)

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    boards = fetcher.fetch_sector_board_list()

    assert [item["code"] for item in boards] == ["BK1036", "BK1031"]
    # 概念 + 行业两次 clist 失败后回退到页面
    assert len([url for url in calls if "clist" in url]) == 2
    assert len([url for url in calls if "bkzj" in url]) == 1


def test_board_list_returns_empty_when_all_sources_fail(monkeypatch):
    def fake_get(*args, **kwargs):
        raise fetcher.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    assert fetcher.fetch_sector_board_list() == []


def test_net_inflows_parse_and_batch(monkeypatch):
    requested_batches = []

    def fake_get(url, params=None, **kwargs):
        secids = params["secids"].split(",")
        requested_batches.append(len(secids))
        rows = [
            {
                "f12": secid.split(".")[1],
                "f14": f"板块{secid.split('.')[1]}",
                "f62": float(index * 1e8) if index else "-",
            }
            for index, secid in enumerate(secids)
        ]
        return _FakeResponse(payload={"data": {"diff": rows}})

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    result = fetcher.fetch_sector_net_inflows([f"BK{i:04d}" for i in range(1, 6)], batch_size=2)

    # 每个批次的首个元素 f62 为 "-"（无效值）被丢弃，其余保留
    assert set(result) == {"BK0002", "BK0004"}
    assert result["BK0002"]["net_inflow"] == 1e8
    assert requested_batches == [2, 2, 1]


def test_net_inflows_skip_failed_batch(monkeypatch):
    def fake_get(url, params=None, **kwargs):
        if params["secids"].startswith("90.BK0001"):
            raise fetcher.requests.exceptions.ConnectionError("blocked")
        return _FakeResponse(payload={"data": {"diff": [{"f12": "BK0003", "f14": "板块3", "f62": 1e8}]}})

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    result = fetcher.fetch_sector_net_inflows(["BK0001", "BK0002", "BK0003"], batch_size=1)

    assert set(result) == {"BK0003"}


def test_minutes_parse_klines(monkeypatch):
    klines = [
        "2026-11-27 09:31,100000000.0,0,0,0,0",
        "2026-11-27 09:32,200000000.0,0,0,0,0",
        "2026-11-28 09:31,300000000.0,0,0,0,0",
        "2026-11-27 09:33,-,0,0,0,0",
    ]
    monkeypatch.setattr(
        fetcher.requests,
        "get",
        lambda *args, **kwargs: _FakeResponse(
            payload={"data": {"code": "BK1036", "name": "半导体", "klines": klines}}
        ),
    )

    data = fetcher.fetch_sector_flow_minutes("BK1036")

    assert data["code"] == "BK1036"
    assert data["name"] == "半导体"
    assert data["trade_date"] == "2026-11-27"
    # 跨交易日与无效值被丢弃
    assert data["times"] == ["09:31", "09:32"]
    assert data["values"] == [100000000.0, 200000000.0]


def test_minutes_accepts_prefixed_secid(monkeypatch):
    captured = {}

    def fake_get(url, params=None, **kwargs):
        captured.update(params)
        return _FakeResponse(payload={"data": {"klines": ["2026-11-27 09:31,1.0,0,0,0,0"]}})

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    assert fetcher.fetch_sector_flow_minutes("90.BK1036") is not None
    assert captured["secid"] == "90.BK1036"


def test_minutes_return_none_on_empty_or_error(monkeypatch):
    _isolate_ipv4_fallback(monkeypatch)
    monkeypatch.setattr(fetcher.requests, "get", lambda *args, **kwargs: _FakeResponse(payload={"data": None}))
    assert fetcher.fetch_sector_flow_minutes("BK1036") is None

    def boom(*args, **kwargs):
        raise fetcher.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(fetcher.requests, "get", boom)
    assert fetcher.fetch_sector_flow_minutes("BK1036") is None
    assert fetcher.fetch_sector_flow_minutes("") is None


def test_daily_net_inflow_parse_klines(monkeypatch):
    klines = [
        "2026-09-01,100000000.0,-1.0,-2.0,3.0,4.0",
        "2026-09-02,-,0,0,0,0",
        "2026-09-03,-300000000.0,0,0,0,0",
    ]
    captured = {}

    def fake_get(url, params=None, **kwargs):
        captured["url"] = url
        captured.update(params)
        return _FakeResponse(payload={"data": {"code": "BK1036", "name": "半导体", "klines": klines}})

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    data = fetcher.fetch_sector_net_inflow_daily("BK1036", days=30)

    assert captured["url"] == fetcher.SECTOR_FLOW_KLINE_HIST_ENDPOINT
    assert captured["klt"] == 101
    assert captured["lmt"] == 30
    assert captured["secid"] == "90.BK1036"
    assert data["code"] == "BK1036"
    assert data["name"] == "半导体"
    # 无效值被丢弃，日期保持升序
    assert data["dates"] == ["2026-09-01", "2026-09-03"]
    assert data["values"] == [100000000.0, -300000000.0]


def test_daily_net_inflow_returns_none_on_empty_or_error(monkeypatch):
    _isolate_ipv4_fallback(monkeypatch)
    monkeypatch.setattr(fetcher.requests, "get", lambda *args, **kwargs: _FakeResponse(payload={"data": None}))
    assert fetcher.fetch_sector_net_inflow_daily("BK1036") is None

    def boom(*args, **kwargs):
        raise fetcher.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(fetcher.requests, "get", boom)
    assert fetcher.fetch_sector_net_inflow_daily("BK1036") is None
    assert fetcher.fetch_sector_net_inflow_daily("") is None


def test_top_stocks_parse_and_skip_invalid_rows(monkeypatch):
    captured = {}

    def fake_get(url, params=None, **kwargs):
        captured.update(params)
        return _FakeResponse(payload={"data": {"diff": [
            {"f12": "688981", "f14": "中芯国际", "f2": 88.5, "f3": 3.21, "f62": 1234000000.0},
            {"f12": "600000", "f14": "浦发银行", "f2": 10.0, "f3": -0.5, "f62": "-"},
            {"f12": "", "f14": "无效", "f2": 1.0, "f3": 1.0, "f62": 100000000.0},
        ]}})

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    stocks = fetcher.fetch_sector_top_stocks("BK1036", limit=10)

    assert captured["fs"] == "b:BK1036"
    assert captured["fid"] == "f62"
    assert captured["po"] == 1
    assert captured["pz"] == 10
    assert stocks == [
        {
            "code": "688981",
            "name": "中芯国际",
            "price": 88.5,
            "change_pct": 3.21,
            "net_inflow": 1234000000.0,
        }
    ]


def test_top_stocks_accepts_dict_diff_and_degrades(monkeypatch):
    monkeypatch.setattr(
        fetcher.requests,
        "get",
        lambda *args, **kwargs: _FakeResponse(
            payload={"data": {"diff": {"0": {"f12": "600519", "f14": "贵州茅台", "f2": 1500.0, "f3": -1.2, "f62": 5e8}}}}
        ),
    )
    stocks = fetcher.fetch_sector_top_stocks("90.BK1036")
    assert stocks[0]["name"] == "贵州茅台"
    assert stocks[0]["net_inflow"] == 5e8

    def boom(*args, **kwargs):
        raise fetcher.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(fetcher.requests, "get", boom)
    assert fetcher.fetch_sector_top_stocks("BK1036") == []
    assert fetcher.fetch_sector_top_stocks("") == []


def test_sector_flow_request_falls_back_to_ipv4_pool(monkeypatch):
    """默认网络栈（IPv6 优先）断开时，应切换 IPv4 连接池重试。"""
    calls = []

    def failing_get(url, *args, **kwargs):
        calls.append("default")
        raise fetcher.requests.exceptions.ConnectionError("Remote end closed connection")

    class _FakeSession:
        def get(self, url, params=None, headers=None, timeout=None):
            calls.append("ipv4")
            return _FakeResponse(payload={"data": {"diff": [
                {"f12": "688981", "f14": "中芯国际", "f2": 88.5, "f3": 3.21, "f62": 1e9},
            ]}})

    monkeypatch.setattr(fetcher.requests, "get", failing_get)
    monkeypatch.setattr(fetcher, "_ipv4_session", lambda: _FakeSession())

    stocks = fetcher.fetch_sector_top_stocks("BK1036")

    assert [item["code"] for item in stocks] == ["688981"]
    assert calls == ["default", "ipv4"]


def test_sector_flow_request_uses_default_stack_when_healthy(monkeypatch):
    calls = []

    def ok_get(url, *args, **kwargs):
        calls.append("default")
        return _FakeResponse(payload={"data": {"diff": []}})

    monkeypatch.setattr(fetcher.requests, "get", ok_get)

    assert fetcher.fetch_sector_top_stocks("BK1036") == []
    assert calls == ["default"]


def test_sector_flow_request_retries_backup_host_then_trips_breaker(monkeypatch):
    """默认栈与 IPv4 主节点都失败时，应尝试备用节点，随后短暂熔断只走一次 IPv4。"""
    tried_urls = []

    class _FailingSession:
        def get(self, url, params=None, headers=None, timeout=None):
            tried_urls.append(url)
            raise fetcher.requests.exceptions.ConnectionError("reset")

    def failing_get(url, *args, **kwargs):
        tried_urls.append(url)
        raise fetcher.requests.exceptions.ConnectionError("reset")

    monkeypatch.setattr(fetcher, "_SECTOR_FLOW_BREAKER_UNTIL", 0.0)
    monkeypatch.setattr(fetcher.time, "sleep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(fetcher.requests, "get", failing_get)
    monkeypatch.setattr(fetcher, "_ipv4_session", lambda: _FailingSession())

    with pytest.raises(fetcher.requests.exceptions.ConnectionError):
        fetcher._sector_flow_request(fetcher.SECTOR_FLOW_CLIST_ENDPOINT, {}, 1)

    hosts = {url.split("/")[2] for url in tried_urls}
    assert "push2.eastmoney.com" in hosts
    assert "1.push2.eastmoney.com" in hosts
    assert fetcher._SECTOR_FLOW_BREAKER_UNTIL > 0

    tried_urls.clear()
    with pytest.raises(fetcher.requests.exceptions.ConnectionError):
        fetcher._sector_flow_request(fetcher.SECTOR_FLOW_CLIST_ENDPOINT, {}, 1)
    assert len(tried_urls) == 1
