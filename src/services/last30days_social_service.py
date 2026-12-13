# -*- coding: utf-8 -*-
"""
===================================
last30days-cn 社媒舆情补充
===================================

职责：
1. 以子进程方式调用本地安装的 last30days-cn，抓取 A 股个股在中文社媒的近期讨论
2. 归一化为精简上下文，注入个股分析的 news_context，供 LLM 作为线索参考
3. 失败、超时、未安装、未登录时静默降级，不影响主分析流程

约束：
- 默认关闭，需显式设置 LAST30DAYS_SOCIAL_ENABLED=true
- 只作为「舆情线索」，不参与确定性打分
- 结果按「关键词 + 当日」缓存，避免同一标的重复拉取
"""

import json
import logging
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_PLATFORM_LABELS = {
    "weibo": "微博",
    "zhihu": "知乎",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
}
_DEFAULT_PLATFORMS = "weibo,zhihu,douyin,xiaohongshu"


class Last30DaysSocialService:
    """last30days-cn 社媒舆情服务（仅 A 股，可选，默认关闭）。"""

    def __init__(
        self,
        config: Any = None,
        skill_dir: Optional[str] = None,
        python_executable: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        cache_ttl_seconds: float = 6 * 60 * 60,
        max_items: int = 6,
        days: int = 7,
        platforms: str = _DEFAULT_PLATFORMS,
    ) -> None:
        self.config = config
        self.enabled = bool(getattr(config, "last30days_social_enabled", False))
        self.skill_dir = (
            skill_dir
            or getattr(config, "last30days_social_skill_dir", None)
            or os.path.join(os.path.expanduser("~"), ".agents", "skills", "last30days-cn")
        )
        self.python_executable = (
            python_executable
            or getattr(config, "last30days_social_python", None)
            or sys.executable
        )
        self.timeout_seconds = float(
            timeout_seconds
            if timeout_seconds is not None
            else getattr(config, "last30days_social_timeout_seconds", 90.0)
        )
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_items = max(1, int(max_items))
        self.days = max(1, min(30, int(days)))
        self.platforms = platforms or _DEFAULT_PLATFORMS
        self._cache: Dict[str, tuple] = {}
        self._skill_script = os.path.join(self.skill_dir, "scripts", "last30days.py")

    @property
    def is_available(self) -> bool:
        """开关打开且本地脚本存在时才可用。"""
        return self.enabled and os.path.isfile(self._skill_script)

    def build_context_line(self, code: str, name: Optional[str] = None) -> Optional[str]:
        """返回可直接拼进 news_context 的舆情摘要；无数据时返回 None。"""
        if not self.is_available:
            return None
        keyword = (name or code or "").strip()
        if not keyword:
            return None
        payload = self._fetch(keyword)
        if not payload:
            return None
        return self._format_context(payload, keyword)

    def _fetch(self, keyword: str) -> Optional[Dict[str, Any]]:
        cache_key = f"{keyword}|{time.strftime('%Y-%m-%d')}"
        cached = self._cache.get(cache_key)
        if cached and (time.time() - cached[0]) < self.cache_ttl_seconds:
            return cached[1]

        command = [
            self.python_executable,
            self._skill_script,
            keyword,
            "--days",
            str(self.days),
            "--search",
            self.platforms,
            "--emit",
            "json",
        ]
        started = time.time()
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("[社媒舆情] last30days 调用失败: %s", exc)
            self._cache[cache_key] = (time.time(), None)
            return None

        if completed.returncode != 0:
            logger.warning(
                "[社媒舆情] last30days 退出码 %s: %s",
                completed.returncode,
                (completed.stderr or b"").decode("utf-8", errors="replace")[:200],
            )
            self._cache[cache_key] = (time.time(), None)
            return None

        try:
            raw = json.loads((completed.stdout or b"").decode("utf-8", errors="replace"))
        except ValueError as exc:
            logger.warning("[社媒舆情] last30days 输出无法解析: %s", exc)
            self._cache[cache_key] = (time.time(), None)
            return None

        normalized = self._normalize(raw)
        if normalized:
            logger.info(
                "[社媒舆情] %s 获取 %s 条（耗时 %.1fs）",
                keyword,
                normalized.get("total", 0),
                time.time() - started,
            )
        self._cache[cache_key] = (time.time(), normalized)
        return normalized

    def _normalize(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """把按平台分组的原始结果压平成统一条目，并过滤弱相关内容。"""
        if not isinstance(payload, dict):
            return None

        counts: Dict[str, int] = {}
        items: List[Dict[str, Any]] = []
        seen_urls = set()

        for platform, label in _PLATFORM_LABELS.items():
            entries = payload.get(platform)
            if not isinstance(entries, list):
                continue
            kept = 0
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                text = str(entry.get("text") or "").strip()
                url = str(entry.get("url") or "").strip()
                if len(text) < 10 or not url or url in seen_urls:
                    continue
                if float(entry.get("relevance") or 0) < 0.7:
                    continue
                seen_urls.add(url)
                kept += 1
                items.append(
                    {
                        "platform": platform,
                        "label": label,
                        "text": text,
                        "url": url,
                        "date": entry.get("date"),
                        "score": float(entry.get("score") or 0),
                        "engagement": entry.get("engagement") or {},
                    }
                )
            if kept:
                counts[platform] = kept

        if not items:
            return None

        items.sort(key=lambda item: item["score"], reverse=True)
        return {
            "counts": counts,
            "total": len(items),
            "items": items[: self.max_items],
            "days": self.days,
        }

    @staticmethod
    def _format_engagement(engagement: Dict[str, Any]) -> str:
        parts = []
        for key, label in (("likes", "赞"), ("num_comments", "评"), ("reposts", "转")):
            value = engagement.get(key)
            if isinstance(value, (int, float)) and value > 0:
                parts.append(f"{label}{int(value)}")
        return "/".join(parts)

    def _format_context(self, payload: Dict[str, Any], keyword: str) -> str:
        counts = payload.get("counts") or {}
        coverage = " / ".join(f"{_PLATFORM_LABELS[p]} {counts[p]}" for p in counts)
        lines = [
            f"【社媒舆情】近 {payload.get('days')} 天「{keyword}」的中文社媒讨论"
            f"（{coverage}，取前 {len(payload.get('items') or [])} 条，仅供参考，非基本面结论）"
        ]
        for index, item in enumerate(payload.get("items") or [], start=1):
            text = " ".join(str(item.get("text") or "").split())[:90]
            engagement = self._format_engagement(item.get("engagement") or {})
            suffix = f"（{engagement}）" if engagement else ""
            lines.append(f"{index}. [{item.get('label')}]{text}{suffix} {item.get('url')}")
        return "\n".join(lines)
