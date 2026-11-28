"""UX15 — 화면 지도 자동 반영: 실제 daemon(ThreadDaemon) + 가짜 예제 게임.

- A2 저장하면 바로 확정 화면 (대화 상자 없음), 같은 키 재저장은 확정 화면을 고침
- A2 다른 세션의 같은 화면은 합친다 (이동 더하기·가 본 길이 생긴 untried 정리·사람 이동 보존)
- A2 반영 실패: 저장은 성공, 후보는 확인 전에 남고 이유가 지도 카드에, 다음 저장 때 다시
- A1 정책 끔: 옛 흐름 (후보만)
- A3 쌓인 후보: 지도 열기 때 세션 순서로 한 번 반영
- E 같은 정지 화면에 도착한 이동의 도착을 더 구체적인 화면으로 고침
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.cli import cli_env

from kb_testing.daemon import ThreadDaemon
from kb_testing.fake_game import START_BUTTON, WINDOW, FakeGame, make_fake_game
from kookabug_daemon.client import DaemonClient, DaemonError

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux15", "attended": False}
AGENT2 = {**AGENT, "id": "agent-ux15-b"}
TITLE_RECT = [412, 380, 200, 64]
LOGO_RECT = [330, 160, 365, 70]
LOGIN_RECT = [400, 205, 320, 50]
LOADING_RECT = [310, 348, 404, 24]
START_ELEMENT = {"name": "start", "kind": "button", "rect": TITLE_RECT}


def esc_back(table: dict[str, Any]) -> None:
    """로그인 화면 esc → 타이틀 (게임 화면을 몰래 바꾸지 않고 실제 입력으로 돌아간다 — UX16 2라운드:
    입력 걸음의 출발은 입력 직전 프레임의 판별이다)."""
    table["transitions"].append(
        {"after_frames": 0, "from": "login", "on": {"key": "esc", "kind": "key"}, "to": "title"}
    )


@contextlib.contextmanager
def running(
    tmp_path: Path, *, auto: bool, esc: bool = False
) -> Iterator[tuple[FakeGame, ThreadDaemon]]:
    patch = esc_back if esc else None
    game = make_fake_game(tmp_path, screens=False, auto_adopt=auto, scenario_patch=patch)
    env = cli_env(tmp_path, None)
    env["KOOKABUG_USER_CONFIG_DIR"] = str(tmp_path / "user")
    with game.daemon(env) as d:
        yield game, d


def step(agent: DaemonClient, **params: Any) -> dict[str, Any]:
    return agent.call("explore.step", {"window": "@game", **params}, timeout=120)


def save(
    agent: DaemonClient, frame: dict[str, Any], key: str, *rects: list[int], **extra: Any
) -> dict[str, Any]:
    params: dict[str, Any] = {"key": key, "frame_id": frame["frame_id"], "title": key, **extra}
    if rects:
        params["detect"] = {"all": [{"image": r} for r in rects]}
    return agent.call("screens.save", params, timeout=120)


def to_scene(game: FakeGame, scene: str) -> None:
    state = game.state()
    state["scene"], state["pending"], state["shown"] = scene, [], 0
    game.state_file.write_text(json.dumps(state), encoding="utf-8")


def confirmed(game: FakeGame, sid: str) -> dict[str, Any]:
    return json.loads((game.root / "screens" / f"{sid}.screen.json").read_text(encoding="utf-8"))


def record(game: FakeGame, session: str) -> dict[str, Any]:
    path = game.root / "screens" / "_explored" / session / "explore.json"
    return json.loads(path.read_text(encoding="utf-8"))


def candidate_exists(game: FakeGame, session: str, key: str) -> bool:
    return (game.root / "screens" / "_explored" / session / f"{key}.screen.json").is_file()


def set_policy(game: FakeGame, on: bool) -> None:
    path = game.root / "kookabug.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["automation"]["screens"] = {"auto_adopt": on}
    path.write_text(json.dumps(config), encoding="utf-8")


# ---------------------------------------------------------------- A2


def test_save_adopts_at_once_and_resave_updates(tmp_path: Path) -> None:
    with running(tmp_path, auto=True) as (game, daemon), daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "자동", "window": WINDOW})["session"]
        saved = save(agent, step(agent)["frame"], "title", TITLE_RECT, description="처음")
        assert saved["adopted"] == [
            {"session": session, "key": "title", "id": "title", "mode": "new",
             "path": "screens/title.screen.json"}
        ]  # fmt: skip
        assert confirmed(game, "title")["description"] == "처음"
        assert candidate_exists(game, session, "title")  # 후보 원본은 남는다
        assert record(game, session)["promoted"] == {"title": "title"}
        # 다음 화면을 저장하면 출발 카드의 이동도 확정 화면에 바로
        login = step(agent, point=list(START_BUTTON))
        saved = save(agent, login["frame"], "login", LOGIN_RECT)
        assert {(i["key"], i["mode"]) for i in saved["adopted"]} == {
            ("login", "new"),
            ("title", "update"),
        }
        assert [m["to"] for m in confirmed(game, "title")["moves"]] == ["login"]
        # 같은 키 재저장 = 확정 화면을 고친다 (사람 확인 없이)
        saved = save(agent, step(agent, keys="esc", wait_ms=300)["frame"], "login", title="로그인")
        assert ("login", "update") in {(i["key"], i["mode"]) for i in saved["adopted"]}
        assert confirmed(game, "login")["title"] == "로그인"
        # 지도: 자동 반영된 후보는 카드로 그리지 않는다
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
        assert sorted(s["node"] for s in built["screens"]) == ["login", "title"]
        assert {s["node"]: s["auto"][0]["mode"] for s in built["screens"]} == {
            "title": "update",
            "login": "update",
        }
        assert built["start"] == "title"
        agent.call("explore.end", {})


def test_other_session_same_screen_merges(tmp_path: Path) -> None:
    untried = {"via": {"click": {"element": "start"}}, "status": "untried"}
    human = {"via": {"key": "f9"}, "to": None, "status": "untried", "note": "사람이 씀"}
    with running(tmp_path, auto=True) as (game, daemon):
        with daemon.client(AGENT) as agent:
            first = agent.call("explore.start", {"title": "1", "window": WINDOW})["session"]
            frame = step(agent)["frame"]
            save(agent, frame, "title", TITLE_RECT, elements=[START_ELEMENT], moves=[untried])
            login = step(agent, point=list(START_BUTTON))
            save(agent, login["frame"], "login", LOGIN_RECT)
            agent.call("explore.end", {})
        # 사람이 확정 타이틀에 이동을 하나 썼다
        doc = confirmed(game, "title")
        doc["moves"].append(human)
        (game.root / "screens" / "title.screen.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8"
        )
        to_scene(game, "title")
        with daemon.client(AGENT2) as agent:
            second = agent.call("explore.start", {"title": "2", "window": WINDOW})["session"]
            frame = step(agent)["frame"]
            tried = {"via": {"click": {"element": "start"}}, "to": "login_b", "status": "tried"}
            saved = save(
                agent, frame, "title_b", TITLE_RECT, elements=[START_ELEMENT], moves=[tried]
            )
            assert saved["adopted"][0]["id"] == "title" and saved["adopted"][0]["mode"] == "merge"
            login = step(agent, point=list(START_BUTTON))
            saved = save(agent, login["frame"], "login_b", LOGIN_RECT)
            assert ("login_b", "login", "merge") in {
                (i["key"], i.get("id"), i.get("mode")) for i in saved["adopted"]
            }
            agent.call("explore.end", {})
        doc = confirmed(game, "title")
        assert human in doc["moves"]  # 사람이 쓴 이동은 그대로
        assert not any(m["status"] == "untried" and m.get("to") is None and "click" in m["via"]
                       for m in doc["moves"])  # fmt: skip
        assert {"via": {"click": {"element": "start"}}, "to": "login", "status": "tried"} in doc[
            "moves"
        ]  # 다른 세션 키 login_b는 합친 확정 ID로 풀린다
        assert record(game, second)["promoted"] == {"title_b": "title", "login_b": "login"}
        assert candidate_exists(game, second, "title_b") and candidate_exists(game, first, "title")
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
        assert sorted(s["node"] for s in built["screens"]) == ["login", "title"]
        title_card = next(s for s in built["screens"] if s["node"] == "title")
        assert {(a["session"], a["key"]) for a in title_card["auto"]} == {
            (first, "title"),
            (second, "title_b"),
        }
        # 점 클릭(시작 단추 안)과 요소 클릭이 같은 도착이면 선 하나 (C)
        title_edges = [e for e in built["edges"] if e["from"] == "title" and e["to"] == "login"]
        assert len(title_edges) == 1 and title_edges[0]["label"] == "start"


def refused(agent: DaemonClient, method: str, params: dict[str, Any]) -> DaemonError:
    with pytest.raises(DaemonError) as caught:
        agent.call(method, params, timeout=120)
    return caught.value


def test_reused_key_from_other_session(tmp_path: Path) -> None:
    """다른 세션 확정 화면 ID와 같은 키는 같은 화면일 때만 받는다(반영이 합친다). 다른 화면이면
    `screen_exists`("다른 키를 쓴다") — `_2`와 모호한 `to`가 생기지 않는다 (검수 1 High a)."""
    with running(tmp_path, auto=True) as (game, daemon):
        with daemon.client(AGENT) as agent:
            agent.call("explore.start", {"title": "1", "window": WINDOW})
            save(agent, step(agent)["frame"], "title", TITLE_RECT)
            login = step(agent, point=list(START_BUTTON))
            save(agent, login["frame"], "menu", LOGIN_RECT)
            agent.call("explore.end", {})
        to_scene(game, "title")
        with daemon.client(AGENT2) as agent:
            second = agent.call("explore.start", {"title": "2", "window": WINDOW})["session"]
            frame = step(agent)["frame"]
            saved = save(agent, frame, "title", TITLE_RECT, description="다시 본 타이틀")
            assert saved["adopted"][0]["id"] == "title" and saved["adopted"][0]["mode"] == "merge"
            # 같은 키(menu)로 다른 화면(로딩) → 막는다
            to_scene(game, "loading")
            loading = step(agent, wait_ms=300)["frame"]
            params = {"key": "menu", "frame_id": loading["frame_id"], "title": "menu",
                      "detect": {"all": [{"image": LOADING_RECT}]}}  # fmt: skip
            error = refused(agent, "screens.save", params)
            assert error.kind == "screen_exists" and "다른 키를 쓴다" in str(error)
            saved = save(agent, loading, "loading", LOADING_RECT)
            assert saved["adopted"][-1]["id"] == "loading"
            agent.call("explore.end", {})
        assert record(game, second)["promoted"] == {"title": "title", "loading": "loading"}
        assert confirmed(game, "title")["description"] == "다시 본 타이틀"  # 비어 있던 것만 채움
        assert not (game.root / "screens" / "menu_2.screen.json").exists()


def test_recorded_arrival_at_confirmed_stays(tmp_path: Path) -> None:
    """같은 키·다른 화면 저장을 막으므로, 확정 `title`에 도착한 자동 기록 이동은 그대로
    `title`이다."""
    with running(tmp_path, auto=True, esc=True) as (game, daemon):
        with daemon.client(AGENT) as agent:
            agent.call("explore.start", {"title": "1", "window": WINDOW})
            save(agent, step(agent)["frame"], "title", TITLE_RECT)
            login = step(agent, point=list(START_BUTTON))
            save(agent, login["frame"], "login", LOGIN_RECT)
            agent.call("explore.end", {})
        to_scene(game, "title")
        with daemon.client(AGENT2) as agent:
            agent.call("explore.start", {"title": "2", "window": WINDOW})
            assert step(agent)["identify"]["matches"][0]["id"] == "title"  # 확정 타이틀
            step(agent, point=list(START_BUTTON))  # → 확정 로그인
            back = step(agent, keys="esc", wait_ms=500)  # 로그인 → 타이틀
            assert back["move"]["from"] == "login" and back["move"]["to"] == "title"
            to_scene(game, "loading")
            loading = step(agent, wait_ms=300)["frame"]
            params = {"key": "title", "frame_id": loading["frame_id"], "title": "title",
                      "detect": {"all": [{"image": LOADING_RECT}]}}  # fmt: skip
            assert refused(agent, "screens.save", params).kind == "screen_exists"
            agent.call("explore.end", {})
        moves = confirmed(game, "login")["moves"]
        assert {"via": {"key": "esc"}, "to": "title", "status": "tried"} in moves
        assert not (game.root / "screens" / "title_2.screen.json").exists()


def test_adopt_failure_keeps_candidate_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kookabug_core import screen_promote

    real = screen_promote.adopt

    def broken(root: Path, request: Any) -> Any:
        raise screen_promote.PromoteError("io_error", "디스크가 잠겼다")

    with running(tmp_path, auto=True) as (game, daemon), daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "실패", "window": WINDOW})["session"]
        frame = step(agent)["frame"]
        monkeypatch.setattr(screen_promote, "adopt", broken)
        saved = save(agent, frame, "title", TITLE_RECT)
        assert saved["path"].endswith("title.screen.json")  # 저장은 성공
        assert saved["adopted"] == [
            {"session": session, "key": "title", "error": "디스크가 잠겼다"}
        ]
        assert not (game.root / "screens" / "title.screen.json").exists()
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
        card = next(s for s in built["screens"] if s["node"] == f"x:{session}/title")
        assert card["state"] == "explored" and card["adopt_error"] == "디스크가 잠겼다"
        assert card["adopt_error_kind"] == "retry"
        # 내용 문제(판정 조건 없음)는 같은 내용이면 다시 하지 않는다
        saved = save(agent, frame, "bare")
        bare = next(i for i in saved["adopted"] if i["key"] == "bare")
        assert bare["error"].startswith("판정 조건이 없어 자동 반영하지 않았다")
        agent.call("explore.end", {})
        # 끝난 세션: 일시적 실패는 다음 지도 열기 때 다시 한다 (검수 1 Mid 2)
        monkeypatch.setattr(screen_promote, "adopt", real)
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
        assert (game.root / "screens" / "title.screen.json").is_file()
        bare = next(s for s in built["screens"] if s["node"] == f"x:{session}/bare")
        assert bare["adopt_error_kind"] == "content"
        assert record(game, session)["adopted"]["title"]["mode"] == "new"


def test_policy_off_keeps_candidates(tmp_path: Path) -> None:
    with running(tmp_path, auto=False) as (game, daemon), daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "끔", "window": WINDOW})["session"]
        saved = save(agent, step(agent)["frame"], "title", TITLE_RECT)
        assert "adopted" not in saved
        assert not (game.root / "screens" / "title.screen.json").exists()
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
        assert [s["node"] for s in built["screens"]] == [f"x:{session}/title"]
        agent.call("explore.end", {})


# ---------------------------------------------------------------- A3


def test_backlog_adopts_once_on_map_open(tmp_path: Path) -> None:
    with running(tmp_path, auto=False) as (game, daemon):
        sessions: list[str] = []
        for info in (AGENT, AGENT2):
            if sessions:
                to_scene(game, "title")
            with daemon.client(info) as agent:
                sid = agent.call("explore.start", {"title": "옛", "window": WINDOW})["session"]
                sessions.append(sid)
                save(agent, step(agent)["frame"], "title", TITLE_RECT)
                login = step(agent, point=list(START_BUTTON))
                save(agent, login["frame"], "login", LOGIN_RECT)
                agent.call("explore.end", {})
        set_policy(game, True)
        with daemon.client() as ui:
            built = ui.call("screens.map", {})
            again = ui.call("screens.map", {})
        assert sorted(s["node"] for s in built["screens"]) == ["login", "title"]
        assert built["start"] == "title"
        first, second = sessions
        assert record(game, first)["adopted"]["title"]["mode"] == "new"
        assert record(game, second)["adopted"]["title"]["mode"] == "merge"
        assert all(candidate_exists(game, s, k) for s in sessions for k in ("title", "login"))
        assert again["revision"] == built["revision"]  # 두 번째 열기는 할 일이 없다


# ---------------------------------------------------------------- E


def test_arrival_fixed_by_more_specific_screen(tmp_path: Path) -> None:
    with running(tmp_path, auto=False, esc=True) as (game, daemon), daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "도착", "window": WINDOW})["session"]
        save(agent, step(agent)["frame"], "title", TITLE_RECT)
        login = step(agent, point=list(START_BUTTON))
        save(agent, login["frame"], "login", LOGIN_RECT)
        back = step(agent, keys="esc", wait_ms=500)  # 로그인 → 타이틀
        assert back["move"]["to"] == "title"  # 이 화면 카드가 아직 없어 덜 구체적인 타이틀
        # 그 정지 화면으로 더 구체적인 화면(조건 둘)을 저장하면 도착을 고친다
        saved = save(agent, back["frame"], "logged", TITLE_RECT, LOGO_RECT)
        assert saved["retargeted"] == [{"from": "login", "old": "title", "to": "logged"}]
        path = game.root / "screens" / "_explored" / session / "login.screen.json"
        moves = json.loads(path.read_text(encoding="utf-8"))["moves"]
        assert moves == [{"via": {"key": "esc"}, "to": "logged", "status": "tried"}]
        agent.call("explore.end", {})
