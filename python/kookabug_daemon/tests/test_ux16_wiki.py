"""UX16 C: `knowledge.search`가 위키 본문도 찾고, `project.qa_info`가 위키 페이지 목록을 준다.

앞 작업이 위키에 산문으로 남긴 치트·입력 함정을 다음 작업이 지식 찾기 한 번으로 찾게 한다.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from kb_testing.daemon import ThreadDaemon
from kb_testing.sample_game import copy_example_workspace

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "panel", "attended": True}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = copy_example_workspace(tmp_path)
    local = root / ".kookabug" / "local.json"
    body = json.loads(local.read_text("utf-8"))
    body["permissions"] = {"preset": "curator"}
    local.write_text(json.dumps(body), encoding="utf-8")
    wiki = root / "wiki"
    (wiki / "features").mkdir(parents=True, exist_ok=True)
    (wiki / "features" / "clan.md").write_text(
        "# 클랜\n\n레벨 치트: 콘솔에 `Cheat Level 30`\n가입은 확인 버튼\nCHEAT 두 번째\n"
        "cheat 세 번째\ncheat 네 번째\n",
        encoding="utf-8",
    )
    (wiki / "environment.md").write_text(
        "# 환경\n게임 콘솔은 글자 입력이 안 들어가 method=keys 로 친다 (cheat 입력)\n",
        encoding="utf-8",
    )
    os.utime(wiki / "environment.md", (1_700_000_000, 1_700_000_000))
    return root


@pytest.fixture
def daemon(ws: Path) -> Iterator[ThreadDaemon]:
    with ThreadDaemon(ws) as d:
        yield d


def test_search_finds_wiki_lines(daemon: ThreadDaemon) -> None:
    with daemon.client(AGENT) as agent:
        found = agent.call("knowledge.search", {"query": " cheat "})
        # 지식 항목 묶음은 그대로, 위키는 따로 (같은 페이지는 3줄까지, 대소문자·공백 무시)
        assert "matches" in found and "truncated" in found
        lines = [(w["path"], w["line"]) for w in found["wiki"]]
        assert lines == [
            ("wiki/environment.md", 2),
            ("wiki/features/clan.md", 3),
            ("wiki/features/clan.md", 5),
            ("wiki/features/clan.md", 6),
        ]
        assert found["wiki_truncated"] is False
        clan = found["wiki"][1]
        assert clan["title"] == "클랜" and clan["snippet"] == "레벨 치트: 콘솔에 `Cheat Level 30`"
        # 공백 무시: "레 벨"도 "레벨"에 맞는다
        assert [w["line"] for w in agent.call("knowledge.search", {"query": "레 벨"})["wiki"]] == [
            3
        ]
        # 지식 파일을 골라 찾으면 위키는 찾지 않는다
        only = agent.call("knowledge.search", {"query": "cheat", "files": ["cheats"]})
        assert "wiki" not in only


def test_qa_info_lists_wiki_pages(daemon: ThreadDaemon) -> None:
    with daemon.client(AGENT) as agent:
        wiki = agent.call("project.qa_info")["wiki"]
    paths = [p["path"] for p in wiki["pages"]]
    assert wiki["total"] == len(paths) >= 2
    # 최근 수정순 (environment.md는 옛 시각으로 맞춰 둠)
    assert paths[-1] == "wiki/environment.md" and "wiki/features/clan.md" in paths
    assert "wiki/index.md" not in paths and "wiki/log.md" not in paths
    titles = {p["path"]: p["title"] for p in wiki["pages"]}
    assert titles["wiki/features/clan.md"] == "클랜"
