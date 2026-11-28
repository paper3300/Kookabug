"""UX16 2라운드: daemon이 워크스페이스를 붙잡을 때 `AGENTS.md` 관리 구간만 지금 안내로 다시 쓴다."""

from __future__ import annotations

from pathlib import Path

import pytest

from kb_testing.daemon import ThreadDaemon
from kb_testing.sample_game import copy_example_workspace
from kookabug_core.workspace import AGENTS_BEGIN, AGENTS_END, AGENTS_SECTION, agents_md_section

pytestmark = [pytest.mark.process, pytest.mark.timeout(120)]


def test_daemon_start_refreshes_managed_section(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    path = root / "AGENTS.md"
    head, tail = "# 팀 규칙\n- 직접 쓴 줄\n\n", "\n\n## 팀 꼬리말\n"
    path.write_text(f"{head}{AGENTS_BEGIN}\n옛 안내\n{AGENTS_END}{tail}", encoding="utf-8")
    with ThreadDaemon(root):
        pass
    text = path.read_text(encoding="utf-8")
    assert agents_md_section(root) == AGENTS_SECTION.strip("\n")
    assert text.startswith(head) and text.endswith(tail)


def test_daemon_start_leaves_unmarked_file(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    path = root / "AGENTS.md"
    path.write_text("# 표시 없는 손글\n", encoding="utf-8")
    with ThreadDaemon(root):
        pass
    assert path.read_text(encoding="utf-8") == "# 표시 없는 손글\n"
