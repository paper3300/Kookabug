"""UX16 2라운드 B: `control.type`·`explore.step`의 `method: keys`는 보내기 직전 대상 창 입력기를
읽기만 하고, 한글 모드면 보내기는 하되 결과에 경고 한 줄 (`warning`). unicode는 읽지 않는다.

실제 daemon(ThreadDaemon)과 가짜 예제 게임(실제 runner 제어 실행). 입력기 읽기는 대역으로 바꾼다.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from helpers.cli import cli_env

from kb_testing.daemon import ThreadDaemon
from kb_testing.fake_game import WINDOW, FakeGame, make_fake_game
from kookabug_daemon.methods import control
from kookabug_platform.ime import HANGUL_WARNING

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux16i", "attended": False}


@pytest.fixture
def game(tmp_path: Path) -> FakeGame:
    return make_fake_game(tmp_path, screens=False)


@pytest.fixture
def daemon(game: FakeGame) -> Iterator[ThreadDaemon]:
    tmp = game.root.parent
    env = cli_env(tmp, None)
    env["KOOKABUG_USER_CONFIG_DIR"] = str(tmp / "user")
    with game.daemon(env) as d:
        yield d


def test_keys_reads_ime_and_warns_but_sends(
    daemon: ThreadDaemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def hangul(hwnd: int) -> str | None:
        asked.append(hwnd)
        return HANGUL_WARNING

    monkeypatch.setattr(control, "_ime_warning", hangul)
    with daemon.client(AGENT) as agent:
        plain = agent.call("control.type", {"window": WINDOW, "text": "ab"}, timeout=120)
        assert plain["verdict"] == "pass" and "warning" not in plain
        assert asked == []  # unicode는 입력기를 읽지 않는다
        keyed = agent.call(
            "control.type", {"window": WINDOW, "text": "cheat.set 1", "method": "keys"}, timeout=120
        )
        assert keyed["verdict"] == "pass"  # 보내기는 한다
        assert keyed["warning"] == HANGUL_WARNING
        assert len(asked) == 1 and asked[0] != 0
        step = agent.call(
            "explore.step", {"window": "@game", "text": "x", "method": "keys"}, timeout=120
        )
        assert step["input"]["verdict"] == "pass"
        assert step["input"]["warning"] == HANGUL_WARNING


def test_unreadable_ime_is_quiet(daemon: ThreadDaemon, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control, "_ime_warning", lambda hwnd: None)
    with daemon.client(AGENT) as agent:
        keyed = agent.call(
            "control.type", {"window": WINDOW, "text": "x", "method": "keys"}, timeout=120
        )
        assert keyed["verdict"] == "pass" and "warning" not in keyed
