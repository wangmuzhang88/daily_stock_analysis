# -*- coding: utf-8 -*-
"""last30days 社媒舆情服务单测。"""

import json
import subprocess

import pytest

from src.services.last30days_social_service import Last30DaysSocialService


class _FakeCompleted:
    def __init__(self, payload=None, returncode=0, stderr=b""):
        self.returncode = returncode
        self.stdout = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
        self.stderr = stderr


def _service(tmp_path, enabled=True, script_exists=True):
    skill_dir = tmp_path / "skill"
    scripts = skill_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    if script_exists:
        (scripts / "last30days.py").write_text("# stub", encoding="utf-8")

    class _Config:
        last30days_social_enabled = enabled
        last30days_social_python = "python"
        last30days_social_skill_dir = str(skill_dir)
        last30days_social_timeout_seconds = 30.0

    return Last30DaysSocialService(config=_Config())


def _payload():
    return {
        "weibo": [
            {"text": "贵州茅台今日放量上涨，机构看好后市", "url": "https://weibo.com/a", "relevance": 1.0, "score": 92,
             "engagement": {"likes": 120, "num_comments": 8}},
            {"text": "大盘综述：两市超四千股下跌", "url": "https://weibo.com/b", "relevance": 0.2, "score": 10},
        ],
        "zhihu": [
            {"text": "如何评价贵州茅台的分红政策", "url": "https://zhihu.com/q/1", "relevance": 0.9, "score": 80,
             "engagement": {"likes": 30}},
        ],
        "douyin": [],
        "xiaohongshu": [],
    }


def test_unavailable_when_disabled_or_script_missing(tmp_path, monkeypatch):
    disabled = _service(tmp_path / "disabled", enabled=False)
    assert disabled.is_available is False
    assert disabled.build_context_line("600519", "贵州茅台") is None

    missing = _service(tmp_path / "missing", enabled=True, script_exists=False)
    assert missing.is_available is False


def test_normalize_filters_weak_relevance_and_dedupes(tmp_path):
    service = _service(tmp_path)
    normalized = service._normalize(_payload())

    assert normalized["total"] == 2
    assert normalized["counts"] == {"weibo": 1, "zhihu": 1}
    urls = [item["url"] for item in normalized["items"]]
    assert "https://weibo.com/b" not in urls
    assert normalized["items"][0]["score"] >= normalized["items"][1]["score"]


def test_build_context_line_formats_platforms_and_engagement(tmp_path, monkeypatch):
    service = _service(tmp_path)
    monkeypatch.setattr(
        "src.services.last30days_social_service.subprocess.run",
        lambda *args, **kwargs: _FakeCompleted(_payload()),
    )

    context = service.build_context_line("600519", "贵州茅台")

    assert "【社媒舆情】" in context
    assert "微博 1" in context and "知乎 1" in context
    assert "赞120/评8" in context
    assert "https://weibo.com/a" in context


def test_subprocess_failure_degrades_silently(tmp_path, monkeypatch):
    service = _service(tmp_path)
    monkeypatch.setattr(
        "src.services.last30days_social_service.subprocess.run",
        lambda *args, **kwargs: _FakeCompleted(returncode=1, stderr=b"boom"),
    )
    assert service.build_context_line("600519", "贵州茅台") is None

    monkeypatch.setattr(
        "src.services.last30days_social_service.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(subprocess.TimeoutExpired("cmd", 1)),
    )
    assert service.build_context_line("600519", "贵州茅台") is None


def test_invalid_json_degrades_silently(tmp_path, monkeypatch):
    service = _service(tmp_path)

    class _Broken:
        returncode = 0
        stdout = b"not-json"
        stderr = b""

    monkeypatch.setattr(
        "src.services.last30days_social_service.subprocess.run",
        lambda *args, **kwargs: _Broken(),
    )
    assert service.build_context_line("600519", "贵州茅台") is None


def test_result_is_cached_per_keyword_and_day(tmp_path, monkeypatch):
    service = _service(tmp_path)
    calls = []

    def _run(*args, **kwargs):
        calls.append(1)
        return _FakeCompleted(_payload())

    monkeypatch.setattr("src.services.last30days_social_service.subprocess.run", _run)

    assert service.build_context_line("600519", "贵州茅台")
    assert service.build_context_line("600519", "贵州茅台")
    assert len(calls) == 1


@pytest.mark.parametrize("keyword", [None, "", "   "])
def test_blank_keyword_returns_none(tmp_path, keyword):
    service = _service(tmp_path)
    assert service.build_context_line("600519", keyword) is None
