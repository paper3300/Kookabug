"""UX16 C: `kb_knowledge_search` 결과·요약에 위키 본문이, `kb_project_info`에 위키 페이지 목록이."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from kb_testing.daemon import ThreadDaemon
from kb_testing.mcp_client import McpClient

pytestmark = pytest.mark.process


def test_wiki_in_search_and_project_info(
    ws: Path, daemon: ThreadDaemon, start_mcp: Callable[..., McpClient]
) -> None:
    pages = ws / "wiki" / "features"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / "clan.md").write_text("# 클랜\n치트: `Cheat Level 30`\n", encoding="utf-8")
    mcp = start_mcp("--unattended")
    mcp.initialize()
    info = mcp.call_tool("kb_project_info")
    head = info["content"][0]["text"]
    wiki = info["structuredContent"]["wiki"]
    assert wiki["total"] >= 1 and "wiki/features/clan.md" in [p["path"] for p in wiki["pages"]]
    assert f"위키 페이지 {wiki['total']}개" in head
    mcp.data("kb_toolset_enable", {"toolsets": ["knowledge"]})
    result = mcp.call_tool("kb_knowledge_search", {"query": "cheat level"})
    assert result["isError"] is False
    found = result["structuredContent"]
    assert [(w["path"], w["line"]) for w in found["wiki"]] == [("wiki/features/clan.md", 2)]
    text = result["content"][0]["text"]
    assert text.startswith(f"지식 항목 {len(found['matches'])}개 · 위키 1곳"), text
    assert "wiki/features/clan.md" in text
    assert mcp.close() == 0
