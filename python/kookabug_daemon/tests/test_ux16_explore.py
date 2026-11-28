"""UX16 D — 탐색 세션 없이 걸어도 지도에 남긴다 (자동 기록 세션), 맞는 화면 없음 표시.

실제 daemon(ThreadDaemon)과 가짜 예제 게임(실제 runner 제어 실행). 자동 세션의 한동안 걸음 없음은
세션 표 단위로 본다.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.cli import cli_env

from kb_testing.daemon import ThreadDaemon
from kb_testing.fake_game import START_BUTTON, WINDOW, FakeGame, make_fake_game
from kookabug_daemon.explore import IMPLICIT_IDLE_S, ExploreSessions

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux16", "attended": False}
TITLE_RECT = [412, 380, 200, 64]
LOGIN_RECT = [400, 205, 320, 50]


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


def explore_json(game: FakeGame, session: str) -> dict[str, Any]:
    path = game.root / "screens" / "_explored" / session / "explore.json"
    return json.loads(path.read_text(encoding="utf-8"))


def card(game: FakeGame, session: str, key: str) -> dict[str, Any]:
    path = game.root / "screens" / "_explored" / session / f"{key}.screen.json"
    return json.loads(path.read_text(encoding="utf-8"))


def to_scene(game: FakeGame, scene: str) -> None:
    state = game.state()
    state["scene"], state["pending"] = scene, []
    game.state_file.write_text(json.dumps(state), encoding="utf-8")


def test_step_without_session_opens_implicit_and_records(
    game: FakeGame, daemon: ThreadDaemon
) -> None:
    with daemon.client(AGENT) as agent, daemon.client() as ui:
        # 입력 없는 걸음은 세션을 열지 않는다. 맞는 화면이 없으면 unknown_screen
        look = agent.call("explore.step", {"window": WINDOW}, timeout=120)
        assert "explore_session" not in look
        assert look["unknown_screen"] is True and look["new_screen"] is True
        # 입력 있는 걸음: 자동 기록 세션을 연다
        step = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        auto = step["explore_session"]
        assert auto["implicit"] is True and auto["opened"] is True
        session = auto["id"]
        body = explore_json(game, session)
        assert body["implicit"] is True and body["status"] == "active"
        assert body["title"].startswith("자동 기록") and "goal" not in body
        assert body["max_steps"] >= 1000 and body["steps"] == 1
        assert game.state()["scene"] == "login"
        # 세션이 있으니 저장이 된다 (탐색 세션 없이 걷던 Agent도 처음 보는 화면을 남긴다)
        agent.call(
            "screens.save",
            {
                "key": "login",
                "frame_id": step["frame"]["frame_id"],
                "detect": {"all": [{"image": LOGIN_RECT}]},
            },
            timeout=120,
        )
        to_scene(game, "title")
        back = agent.call("explore.step", {"window": "@game"}, timeout=120)
        assert back["explore_session"] == {"id": session, "implicit": True, "opened": False}
        agent.call(
            "screens.save",
            {
                "key": "title",
                "frame_id": back["frame"]["frame_id"],
                "detect": {"all": [{"image": TITLE_RECT}]},
            },
            timeout=120,
        )
        # 아는 화면 사이 이동은 자동 기록 (지금 탐색 세션처럼)
        again = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        assert again["explore_session"]["opened"] is False
        assert again["move"] == {
            "from": "title",
            "to": "login",
            "status": "recorded",
            "card": "title",
        }
        assert "unknown_screen" not in again
        assert [m["to"] for m in card(game, session, "title")["moves"]] == ["login"]
        # kb_explore_start: 자동 세션을 닫고 새로 연다
        started = agent.call("explore.start", {"title": "직접 탐색", "window": WINDOW})
        assert started["session"] != session
        assert explore_json(game, session)["status"] == "ended"
        assert "implicit" not in explore_json(game, started["session"])
        listed = {s["id"]: s for s in ui.call("explore.list", {})["sessions"]}
        assert listed[session]["status"] == "ended"
        # 직접 연 세션은 그대로 두고 explore_active (자동 세션만 바꾼다)
        with pytest.raises(Exception) as caught:
            agent.call("explore.start", {"title": "또", "window": WINDOW})
        assert (
            "explore_active" in str(caught.value)
            or getattr(caught.value, "kind", "") == "explore_active"
        )
        agent.call("explore.end", {})


def test_implicit_session_idles_out(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    sessions = ExploreSessions(root)
    first, opened = sessions.open_implicit(7, "agent-a", "mcp", "@game")
    assert opened and first.implicit
    again, opened = sessions.open_implicit(7, "agent-a", "mcp", "@game")
    assert again is first and not opened
    assert sessions.active_agents() == {"agent-a"}
    # 한동안 걸음 없음: 쓰는 중이 아니고, 다음 걸음이 닫고 새로 연다
    first.touched = time.monotonic() - IMPLICIT_IDLE_S - 1
    assert sessions.active_agents() == set()
    fresh, opened = sessions.open_implicit(7, "agent-a", "mcp", "@game")
    assert opened and fresh.id != first.id
    ended = json.loads((first.folder / "explore.json").read_text(encoding="utf-8"))
    assert ended["status"] == "ended"
    # 직접 연 세션은 걸음이 없어도 닫지 않는다
    sessions.end(7)
    manual = sessions.start(7, "agent-a", "mcp", "직접", None, None, 10)
    manual.touched = time.monotonic() - IMPLICIT_IDLE_S - 1
    assert sessions.reusable(7) == (manual, None)  # 닫기는 다음 걸음의 reusable 한 곳
    assert sessions.get(7) is manual
    assert sessions.end_implicit(7) is None and sessions.get(7) is manual
