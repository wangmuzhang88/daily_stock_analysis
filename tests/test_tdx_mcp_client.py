# -*- coding: utf-8 -*-
"""通达信 MCP 资讯客户端与服务层单测（不联网，monkeypatch requests.post）。"""

import json
from types import SimpleNamespace

import pytest

import data_provider.tdx_mcp_client as tdx_client
from data_provider.tdx_mcp_client import TdxMcpClient, TdxMcpError
from src.services.tdx_intel_service import TdxIntelService


class _FakeResponse:
    def __init__(self, *, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.content = text.encode("utf-8")
        self.headers = headers or {}


def _sse(payload):
    return "event: message\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _initialize_response(session_id="sess-1"):
    return _FakeResponse(
        text=_sse({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05"}}),
        headers={"mcp-session-id": session_id},
    )


def _tool_response(text):
    return _FakeResponse(
        text=_sse(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"content": [{"type": "text", "text": text}]},
            }
        )
    )


_NEWS_PAYLOAD = {
    "ok": True,
    "tool": "资讯查询",
    "data": [
        ["标题", "时间", "链接", "来源", "摘要"],
        ["贵州茅台拟派现320亿元", "2026-11-27 18:14:41", "http://a", "e公司", "每股派25.60元"],
        ["大摩上调目标价", "2026-11-27 09:36:00", "http://b", "经济通", "上调至超配"],
    ],
}


def test_query_news_parses_table_and_reuses_session(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json.get("method"))
        if json.get("method") == "initialize":
            return _initialize_response()
        return _tool_response(__import__("json").dumps(_NEWS_PAYLOAD, ensure_ascii=False))

    monkeypatch.setattr(tdx_client.requests, "post", fake_post)

    client = TdxMcpClient(api_key="key-1")
    first = client.query_news(name="贵州茅台", symbol="600519", limit=5)
    second = client.query_news(name="贵州茅台", symbol="600519", limit=5)

    assert [item["title"] for item in first] == ["贵州茅台拟派现320亿元", "大摩上调目标价"]
    assert first[0]["summary"] == "每股派25.60元"
    assert first[0]["source"] == "e公司"
    assert len(second) == 2
    # 只握手一次，后续复用 mcp-session-id
    assert calls.count("initialize") == 1
    assert calls.count("tools/call") == 2


def test_query_news_respects_limit(monkeypatch):
    monkeypatch.setattr(tdx_client.requests, "post", lambda *a, **kw: _initialize_response())

    client = TdxMcpClient(api_key="key-1")
    client._session_id = "sess-1"
    monkeypatch.setattr(
        tdx_client.requests,
        "post",
        lambda *a, **kw: _tool_response(json.dumps(_NEWS_PAYLOAD, ensure_ascii=False)),
    )

    records = client.query_news(name="贵州茅台", limit=1)

    assert len(records) == 1


def test_invalid_api_key_raises(monkeypatch):
    monkeypatch.setattr(
        tdx_client.requests, "post", lambda *a, **kw: _FakeResponse(status_code=401, text="{}")
    )

    client = TdxMcpClient(api_key="bad-key")

    with pytest.raises(TdxMcpError):
        client.query_news(name="贵州茅台")


def test_missing_api_key_is_not_available(monkeypatch):
    client = TdxMcpClient(api_key="")

    assert client.is_available is False
    with pytest.raises(TdxMcpError):
        client.call_tool("wenda_news_query", {})


def test_empty_result_returns_empty_list(monkeypatch):
    monkeypatch.setattr(
        tdx_client.requests,
        "post",
        lambda *a, **kw: _tool_response(json.dumps({"ok": True, "data": []}, ensure_ascii=False)),
    )

    client = TdxMcpClient(api_key="key-1")
    client._session_id = "sess-1"

    assert client.query_news(name="贵州茅台") == []


def test_tool_is_error_raises(monkeypatch):
    monkeypatch.setattr(
        tdx_client.requests,
        "post",
        lambda *a, **kw: _FakeResponse(
            text=_sse(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"isError": True, "content": [{"type": "text", "text": "boom"}]},
                }
            )
        ),
    )

    client = TdxMcpClient(api_key="key-1")
    client._session_id = "sess-1"

    with pytest.raises(TdxMcpError):
        client.call_tool("wenda_news_query", {"name": "贵州茅台"})


def _service_config(**overrides):
    base = dict(
        tdx_intel_enabled=True,
        tdx_api_key="key-1",
        tdx_mcp_url="http://localhost/traemcp",
        tdx_intel_timeout_seconds=5,
        tdx_intel_max_items=3,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_service_disabled_without_key():
    service = TdxIntelService(config=_service_config(tdx_api_key=None))

    assert service.is_available is False
    assert service.build_context(code="600519", name="贵州茅台", market="cn") == ""


def test_service_disabled_when_flag_off():
    service = TdxIntelService(config=_service_config(tdx_intel_enabled=False))

    assert service.is_available is False


def test_service_build_context_renders_sections(monkeypatch):
    service = TdxIntelService(config=_service_config())

    monkeypatch.setattr(
        service._client,
        "query_news",
        lambda **kwargs: [{"title": "茅台拟派现320亿", "published_at": "2026-11-27 18:14:41", "source": "e公司", "summary": "每股派25.60元"}],
    )
    monkeypatch.setattr(
        service._client,
        "query_reports",
        lambda **kwargs: [{"title": "大摩上调目标价至1800元", "published_at": "2026-11-27 09:36:00", "source": "经济通", "summary": "评级上调至超配"}],
    )

    context = service.build_context(code="600519", name="贵州茅台", market="cn")

    assert "通达信资讯补充" in context
    assert "近期新闻" in context
    assert "券商研报" in context
    assert "茅台拟派现320亿" in context
    assert "11-27 18:14" in context


def test_service_skips_unsupported_market(monkeypatch):
    service = TdxIntelService(config=_service_config())

    def _boom(**kwargs):
        raise AssertionError("美股不应触发通达信资讯调用")

    monkeypatch.setattr(service._client, "query_news", _boom)

    assert service.build_context(code="AAPL", name="Apple", market="us") == ""
    assert service.build_payload(code="AAPL", name="Apple", market="us") is None


def test_service_build_payload_normalizes_records(monkeypatch):
    service = TdxIntelService(config=_service_config())
    monkeypatch.setattr(
        service._client,
        "query_news",
        lambda **kwargs: [
            {
                "标题": "茅台拟派现320亿",
                "时间": "2026-11-27 18:14:41",
                "来源": "e公司",
                "摘要": "每股派25.60元",
                "链接": "https://example.com/news/1",
            },
            {"标题": "", "摘要": "无标题记录应被丢弃"},
        ],
    )
    monkeypatch.setattr(service._client, "query_reports", lambda **kwargs: [])

    payload = service.build_payload(code="600519", name="贵州茅台", market="cn", days=7)

    assert payload["schema_version"] == "tdx-intel-v1"
    assert payload["market"] == "cn"
    assert payload["window"]["days"] == 7
    assert payload["reports"] == []
    assert len(payload["news"]) == 1
    assert payload["news"][0] == {
        "title": "茅台拟派现320亿",
        "published_at": "2026-11-27 18:14:41",
        "source": "e公司",
        "summary": "每股派25.60元",
        "url": "https://example.com/news/1",
    }

    context = TdxIntelService.render_context(payload)
    assert "通达信资讯补充" in context
    assert "茅台拟派现320亿" in context
    assert service.build_context(code="600519", name="贵州茅台", market="cn") == context


def test_service_build_payload_returns_none_without_hits(monkeypatch):
    service = TdxIntelService(config=_service_config())
    monkeypatch.setattr(service._client, "query_news", lambda **kwargs: [])
    monkeypatch.setattr(service._client, "query_reports", lambda **kwargs: [])

    assert service.build_payload(code="600519", name="贵州茅台", market="cn") is None
    assert service.build_context(code="600519", name="贵州茅台", market="cn") == ""
