"""UX13 B1: 기억한 게임 정리 (`known_games`) — 같은 실행 파일의 기억한 게임만 끄고, 기억하지 않는
같은 이름 프로세스는 그대로, 다른 작업이 쓰는 게임이면 `game_in_use`로 아무것도 끄지 않는다."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import uuid
from collections.abc import Iterator

import pytest

from kookabug_core.engine.errors import EngineError
from kookabug_core.known_games import (
    GAME_IN_USE,
    KnownGame,
    game_alive,
    owner_label,
    replace_known,
    same_executable,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job·프로세스")


def test_same_executable() -> None:
    assert same_executable("C:/Games/A/Game.exe", r"c:\games\a\GAME.EXE")
    assert not same_executable("C:/Games/A/Game.exe", "C:/Games/B/Game.exe")
    # 한쪽이 이름뿐이면 파일 이름으로
    assert same_executable("Game.exe", "C:/Games/B/game.exe")
    assert not same_executable("Game.exe", "Other.exe")
    assert not same_executable("", "Game.exe")


def test_json_round_trip_and_labels() -> None:
    game = KnownGame("agent:a1", 42, "123", "C:/g.exe", "kookabug-game-x", in_use=True)
    assert KnownGame.from_json(game.to_json()) == game
    plain = KnownGame("human", 7, "", "g.exe")
    assert plain.to_json() == {"owner": "human", "pid": 7, "created": "", "executable": "g.exe"}
    assert owner_label("human") == "사람이 띄움"
    assert "작업 j1" in owner_label("job:j1") and "Agent a1" in owner_label("agent:a1")


@contextlib.contextmanager
def _sleepers(count: int) -> Iterator[list[subprocess.Popen[bytes]]]:
    procs = [
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        for _ in range(count)
    ]
    try:
        yield procs
    finally:
        for proc in procs:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(10)


def _created(pid: int) -> str:
    from kookabug_core.win import identify

    ident = identify(pid)
    assert ident is not None
    return str(ident.created)


def test_stops_job_game_keeps_unremembered_same_name() -> None:
    from kookabug_core.win.job import Job

    job = Job.create(f"kookabug-game-test-{uuid.uuid4().hex}", kill_on_close=False)
    try:
        with _sleepers(2) as (known, stranger):
            job.assign(known.pid)
            game = KnownGame("human", known.pid, _created(known.pid), sys.executable, job.name)
            assert game_alive(game)
            notes = replace_known([game], sys.executable)
            assert len(notes) == 1
            assert str(known.pid) in notes[0] and "사람이 띄움" in notes[0]
            assert known.wait(10) is not None
            assert not game_alive(game)
            # 같은 실행 파일이지만 기억하지 않는 프로세스는 그대로
            assert stranger.poll() is None
            # 다시 불러도 끌 것이 없다
            assert replace_known([game], sys.executable) == []
    finally:
        job.close()


def test_stops_by_pid_and_created_without_job() -> None:
    with _sleepers(1) as (known,):
        game = KnownGame("agent:a1", known.pid, _created(known.pid), sys.executable)
        # 다른 실행 파일을 띄우면 그대로
        assert replace_known([game], "C:/Other/Game.exe") == []
        assert known.poll() is None
        # 생성 시각이 다르면 (PID 재사용) 끄지 않는다
        stale = KnownGame("agent:a1", known.pid, "1", sys.executable)
        assert replace_known([stale], sys.executable) == []
        assert known.poll() is None
        notes = replace_known([game], sys.executable)
        assert len(notes) == 1 and "Agent a1" in notes[0]
        assert known.wait(10) is not None


def test_in_use_game_refuses_and_stops_nothing() -> None:
    with _sleepers(2) as (busy, other):
        games = [
            KnownGame("human", other.pid, _created(other.pid), sys.executable),
            KnownGame("job:j1", busy.pid, _created(busy.pid), sys.executable, in_use=True),
        ]
        with pytest.raises(EngineError) as caught:
            replace_known(games, sys.executable)
        assert caught.value.code == GAME_IN_USE
        assert busy.poll() is None and other.poll() is None
        # 쓰는 중인 게임이 이미 끝났으면 막지 않는다
        busy.kill()
        busy.wait(10)
        assert len(replace_known(games, sys.executable)) == 1
        assert other.wait(10) is not None
