"""Kookabug이 기억하는 게임 (UX13 B1): 같은 게임은 하나만.

daemon이 `app.launch`로 띄운 게임(사람·Agent·작업 주체)은 daemon이 기억한다(`LaunchedGames`). 그래프
실행이 같은 실행 파일을 띄우면(`ctx.process.launch`) 그 게임을 먼저 끝내고 띄운다 — 같은 계정이 두
번 로그인되지 않게. daemon은 실행 사양(`RunSpec.games`)에 기억한 게임을 싣고, runner가 띄우기 직전에
여기 함수로 끝낸다.

끄는 것은 **기억한 게임뿐**이다: 이름 있는 게임 Job(런처가 띄운 아래 프로세스까지)이면 그 Job을,
없으면 PID + 생성 시각이 같은 그 프로세스 하나. 같은 이름이라도 기억하지 않는 프로세스(바깥에서 켠
게임·같은 실행 파일을 쓰는 개발용 에디터)는 끄지 않는다. 다른 실행·작업이 지금 쓰는 게임
(`in_use`)이면 끄지 않고 `game_in_use`로 멈춘다.
"""

from __future__ import annotations

import logging
import ntpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kookabug_core.engine.errors import EngineError

__all__ = [
    "GAME_IN_USE",
    "GAME_JOB_PREFIX",
    "HUMAN_OWNER",
    "KnownGame",
    "game_alive",
    "owner_label",
    "replace_known",
    "same_executable",
    "stop_known",
]

log = logging.getLogger(__name__)

GAME_IN_USE: Final = "game_in_use"
GAME_JOB_PREFIX: Final = "kookabug-game-"
"""게임만의 이름 있는 Job 이름 앞부분 (daemon이 띄운 게임·`keep_game` 실행이 띄운 게임,
UX13·UX16)."""
HUMAN_OWNER: Final = "human"
"""사람(앱)이 띄운 게임의 주체 키 (daemon `HUMAN_GAME`과 같은 값)."""
_ERROR_INVALID_PARAMETER: Final = 87


@dataclass(frozen=True, slots=True)
class KnownGame:
    """daemon이 기억하는 게임 하나."""

    owner: str
    """주체 키: `human`·`agent:<id>`·`job:<작업>`."""
    pid: int
    created: str
    """프로세스 생성 시각 (FILETIME 10진). 모르면 빈 글 — 그때는 Job으로만 끈다."""
    executable: str
    """띄운 실행 파일 (설정 `game.executable`)."""
    job: str | None = None
    """이 게임만의 이름 있는 Job (런처가 띄운 아래 프로세스까지)."""
    in_use: bool = False
    """다른 실행·작업이 지금 쓰는 게임 — 끄지 않고 `game_in_use`."""

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "owner": self.owner,
            "pid": self.pid,
            "created": self.created,
            "executable": self.executable,
        }
        if self.job is not None:
            out["job"] = self.job
        if self.in_use:
            out["in_use"] = True
        return out

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> KnownGame:
        job = data.get("job")
        return cls(
            str(data["owner"]),
            int(data["pid"]),
            str(data.get("created", "")),
            str(data["executable"]),
            None if job is None else str(job),
            bool(data.get("in_use", False)),
        )


def owner_label(owner: str) -> str:
    """기록용 주체 이름: `사람이 띄움`·`Agent x가 띄움`·`작업 x가 띄움`."""
    if owner == HUMAN_OWNER:
        return "사람이 띄움"
    kind, _, name = owner.partition(":")
    if kind == "job":
        return f"작업 {name}이(가) 띄움"
    if kind == "agent":
        return f"Agent {name}이(가) 띄움"
    return f"{owner}이(가) 띄움"


def _norm(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))


def same_executable(a: str, b: str) -> bool:
    """같은 실행 파일인가. 둘 다 절대 경로면 정규화한 전체 경로, 아니면 파일 이름(대소문자 무시)."""
    if not a or not b:
        return False
    na, nb = _norm(a), _norm(b)
    if ntpath.isabs(na) and ntpath.isabs(nb):
        return na == nb
    return ntpath.basename(na) == ntpath.basename(nb)


def _job_members(name: str) -> list[int] | None:
    """이름 있는 게임 Job 안 프로세스. Job이 없으면(daemon이 닫음) None."""
    from kookabug_core.win.job import Job

    try:
        job = Job.open(name)
    except OSError:
        return None
    with job:
        try:
            return job.process_ids()
        except OSError:
            return None


def _process_alive(pid: int, created: str) -> bool:
    from kookabug_core.win import ProcessId
    from kookabug_core.win.process import Process

    if not created.isdigit():
        return False
    try:
        with Process.open(ProcessId(pid, int(created))) as proc:
            return proc.alive()
    except ProcessLookupError:
        return False


def game_alive(game: KnownGame) -> bool:
    """그 게임이 아직 살아 있는가 (Job 안 프로세스가 있거나 PID + 생성 시각이 같은 프로세스)."""
    if game.job is not None:
        members = _job_members(game.job)
        if members is not None:
            return bool(members)
    return _process_alive(game.pid, game.created)


def stop_known(game: KnownGame) -> bool:
    """기억한 게임을 끝낸다. 살아 있던 것을 끝냈으면 True, 이미 끝나 있었으면 False. 끝내지 못했으면
    `EngineError(launch_failed)` — 같은 게임을 둘 띄우지 않는다."""
    if game.job is not None:
        from kookabug_core.recovery import clean_job
        from kookabug_core.win.job import Job

        try:
            job = Job.open(game.job)
        except OSError:
            job = None  # daemon이 Job을 닫았다 — 그 프로세스 하나로
        if job is not None:
            try:
                alive = bool(job.process_ids())
            except OSError:
                alive = True
            clean_job(job)  # 끝내기 → 기다림 → 이 핸들 닫기
            if alive and _job_members(game.job):
                raise _not_stopped(game.pid, "")
            return alive
    return _stop_process(game.pid, game.created)


def _not_stopped(pid: int, why: str) -> EngineError:
    detail = f": {why}" if why else ""
    return EngineError(
        "launch_failed", f"이전 게임 PID {pid}를 끝내지 못했다{detail} — 새로 띄우지 않았다"
    )


def _stop_process(pid: int, created: str) -> bool:
    from kookabug_core.win import ProcessId
    from kookabug_core.win.process import Process

    if not created.isdigit():
        return False
    try:
        proc = Process.open(ProcessId(pid, int(created)), terminate=True)
    except ProcessLookupError as exc:
        code = getattr(exc.__cause__, "winerror", None)
        if exc.__cause__ is None or code == _ERROR_INVALID_PARAMETER:
            return False  # 없거나 같은 PID의 다른 프로세스
        raise _not_stopped(pid, str(exc)) from exc
    with proc:
        if not proc.alive():
            return False
        try:
            proc.terminate(1)
        except OSError as exc:
            raise _not_stopped(pid, str(exc)) from exc
        if proc.wait(5.0) is None:
            raise _not_stopped(pid, "5초 안에 끝나지 않았다")
    return True


def replace_known(games: Sequence[KnownGame], path: str) -> list[str]:
    """`path`를 띄우기 직전: 같은 실행 파일의 기억한 게임을 끝낸다. 기록할 글(끈 게임마다 한 줄)을
    돌려준다. 다른 실행·작업이 쓰는 게임이 살아 있으면 아무것도 끄지 않고 `game_in_use`."""
    same = [g for g in games if same_executable(g.executable, path)]
    for game in same:
        if game.in_use and game_alive(game):
            raise EngineError(
                GAME_IN_USE,
                f"같은 게임 PID {game.pid}({owner_label(game.owner)})을 다른 실행·작업이 쓰는 "
                "중이라 새로 띄우지 않았다 — 그 작업이 끝난 뒤 다시 하거나, 여러 개가 필요한 "
                "테스트면 게임 실행 노드에 allow_multiple을 켠다",
            )
    notes: list[str] = []
    for game in same:
        if stop_known(game):
            text = f"이전 게임 PID {game.pid}({owner_label(game.owner)})을 끄고 새로 띄웠다"
            log.info("%s", text)
            notes.append(text)
    return notes
