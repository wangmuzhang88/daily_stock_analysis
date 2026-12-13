#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测同花顺「投资账本」MCP：授权 + tools/list + 一次只读调用。

本脚本只打印结果，不写项目数据库，也不改动任何配置；真正的接入实现位于
``src/services/tzzb_mcp_client.py``。

用法::

    python scripts/tzzb_mcp_probe.py                       # 授权（如需）+ 列工具
    python scripts/tzzb_mcp_probe.py --force-auth          # 忽略缓存重新授权
    python scripts/tzzb_mcp_probe.py --call-tool queryStockPosition \
        --call-args '{"fundKey": "43259308", "rzrqFundKey": "", "manualId": ""}'
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Dict

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.services.tzzb_mcp_client import (  # noqa: E402 - 需先补齐项目根路径
    DEFAULT_AS_BASE,
    DEFAULT_MCP_URL,
    DEFAULT_TOKEN_PATH,
    TzzbMcpClient,
    TzzbMcpSettings,
)

TOOL_CALL_MAX_CHARS = 4000


def _build_settings(args: argparse.Namespace) -> TzzbMcpSettings:
    settings = TzzbMcpSettings.from_env()
    overrides: Dict[str, Any] = {}
    if args.mcp_url:
        overrides["mcp_url"] = args.mcp_url
    if args.as_base:
        overrides["as_base"] = args.as_base.rstrip("/")
    if args.token_path:
        overrides["token_path"] = args.token_path
    if args.use_system_proxy:
        overrides["use_system_proxy"] = True
    return dataclasses.replace(settings, **overrides) if overrides else settings


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 旧终端兼容
        pass

    parser = argparse.ArgumentParser(description="探测投资账本 MCP（只读，不落库）")
    parser.add_argument("--mcp-url", default="", help=f"默认 {DEFAULT_MCP_URL}")
    parser.add_argument("--as-base", default="", help=f"默认 {DEFAULT_AS_BASE}")
    parser.add_argument(
        "--token-path",
        default="",
        help=f"token 缓存路径，默认 {DEFAULT_TOKEN_PATH}",
    )
    parser.add_argument("--timeout", type=int, default=300, help="等待浏览器授权回调的秒数")
    parser.add_argument("--force-auth", action="store_true", help="忽略缓存 token，重新授权")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器，只打印 URL")
    parser.add_argument("--use-system-proxy", action="store_true", help="走系统代理（默认直连）")
    parser.add_argument(
        "--call-tool",
        default="none",
        help="要试调的工具名；none=只列工具",
    )
    parser.add_argument("--call-args", default="{}", help="试调工具的参数 JSON")
    args = parser.parse_args()

    client = TzzbMcpClient(_build_settings(args))
    if args.force_auth or not client.has_cached_token():
        client.authorize(open_browser=not args.no_browser, timeout_seconds=args.timeout)

    tools = client.list_tools()
    print(f"\n工具数量：{len(tools)}")
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        properties = list((schema.get("properties") or {}).keys())
        required = schema.get("required") or []
        print(f"- {tool.get('name')}: {(tool.get('description') or '').strip()[:160]}")
        print(f"    params={properties} required={required}")

    if args.call_tool and args.call_tool != "none":
        print(f"\n试调工具：{args.call_tool}")
        try:
            call_args = json.loads(args.call_args)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"--call-args 不是合法 JSON：{exc}")
        result = client.call_tool(args.call_tool, call_args)
        text = json.dumps(result, ensure_ascii=False, indent=2)
        print(text[:TOOL_CALL_MAX_CHARS])
        if len(text) > TOOL_CALL_MAX_CHARS:
            print(f"...（截断，共 {len(text)} 字符）")

    print("\n完成：以上为投资账本 MCP 的真实工具清单与返回结构。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
