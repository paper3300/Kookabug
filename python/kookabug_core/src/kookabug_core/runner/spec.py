"""실행 사양 `RunSpec` (구현 계획 M0b 2.6, `rpc.schema.json#/$defs/RunSpec`).

감독자가 runner의 stdin에 JSON 하나로 주고 닫는다. 형식은 메타스키마로 검사하고, 빠진 시간 값은
여기 기본값으로 채운다 (감독자·테스트 하네스·runner가 같은 기본값을 쓴다).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, Literal

from kookabug_core.engine.debug import Breakpoint
from kookabug_core.known_games import KnownGame
from kookabug_core.schema import check_shape
from kookabug_core.win import ProcessId

__all__ = [
    "DEFAULT_SELF_KILL_MARGIN_MS",
    "DEFAULT_SHUTDOWN_GRACE_MS",
    "GAME_LABEL",
    "PROTOCOL",
    "VIDEO_FINISH_MAX_MS",
    "AttachSpec",
    "BoundWindow",
    "ControlSpec",
    "PlatformSpec",
    "RunSpec",
    "SpecError",
    "bind_find_window",
    "control_title_matches",
    "ident_from_json",
    "ident_to_json",
]

PROTOCOL: Final = 1
"""감독자 ↔ runner 제어 프로토콜 버전 (`runner.hello`, `run.start`)."""
GAME_LABEL: Final = "@game"
"""UX7: 실행한 게임 창 — 기록에 실제 제목 대신 남기는 이름."""

DEFAULT_WORKER_CANCEL_GRACE_MS: Final = 2_000
DEFAULT_WORKER_START_TIMEOUT_MS: Final = 30_000
DEFAULT_SHUTDOWN_GRACE_MS: Final = 5_000
DEFAULT_SELF_KILL_MARGIN_MS: Final = 10_000
VIDEO_FINISH_MAX_MS: Final = 30_000
"""영상 마무리 단계 상한 (`runner.video_finishing`): run.end 뒤 인코더 준비를 더 기다리는 최대 실제
시간. runner가 청하는 기본값이고 감독자는 이보다 길게 허락하지 않는다 (R1 F1 3라운드)."""
DEFAULT_CAPTURE_TIMEOUT_MS: Final = 2_000
"""`run.capture_timeout_ms` 기본값: 관측 호출 하나의 설정 기한 (M1 2.6, 조율자 결정 Q2)."""
DEFAULT_FRAME_BUDGET_MIB: Final = 512
"""`run.frame_budget_mib` 기본값: 프레임 저장소 바이트 예산 (M1 2.7, Q15)."""
DEFAULT_FRAME_OUTPUT_REFS: Final = 32
"""`run.frame_output_refs` 기본값: 출력 참조로 남기는 캡처 수 (M1 2.7, Q15)."""
MIB: Final = 1 << 20


class SpecError(ValueError):
    """실행 사양이 잘못됐다 (runner가 실행을 시작할 수 없다)."""


def ident_to_json(ident: ProcessId) -> dict[str, Any]:
    """`ProcessIdent`: 생성 시각(FILETIME)은 RPC 정수 범위를 넘으므로 10진 문자열로."""
    return {"pid": ident.pid, "created": str(ident.created)}


def ident_from_json(data: Mapping[str, Any]) -> ProcessId:
    return ProcessId(pid=int(data["pid"]), created=int(data["created"]))


@dataclass(frozen=True, slots=True)
class PlatformSpec:
    """`none`(캡처·입력 없음), `fake`(가짜 프레임·장면·입력 기록), `windows`(WGC 캡처·SendInput
    입력·창·프로세스). `fake`에 `scenario`(장면 전이 표 JSON 파일, `FakeScenario`)가 있으면
    `frames` 대신 그 장면을 쓴다. `hooks`는 어느 종류에서나 입력 백엔드에 씌우는 숨은 테스트
    기능이다."""

    kind: Literal["none", "fake", "windows"] = "none"
    frames: tuple[str, ...] = ()
    input_log: str | None = None
    hooks: Mapping[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
    scenario: str | None = None
    state_file: str | None = None
    """검사 전용 (M7 3.12): 장면 가짜 게임의 상태를 실행 사이에 잇는 파일. `fake`·`scenario`만."""

    def __post_init__(self) -> None:
        # 검사 전용 상태 파일이 실제 플랫폼·장면 없는 가짜에 섞이지 않게 (제품 경로 누출 금지)
        if self.state_file is not None and (self.kind != "fake" or self.scenario is None):
            raise SpecError("state_file은 장면 가짜 플랫폼(fake + scenario)에만 쓴다")

    @classmethod
    def fake_from(cls, spec: Mapping[str, Any], base: Path) -> PlatformSpec:
        """숨은 테스트 옵션 `--platform-fake`의 사양 객체(`frames`·`scenario`·`input_log`·
        `hooks`·`state_file`) → 가짜 플랫폼. 장면 표·입력 기록·상태 파일 경로는 사양 파일
        폴더(`base`) 기준이다 (runner는 다른 작업 폴더에서 돈다). `draw_fields`는 daemon 가짜
        캡처만 쓴다(실행 사양에 넣지 않는다)."""

        def beside(value: Any) -> str | None:
            return None if value is None else str((base / str(value)).resolve())

        return cls(
            "fake",
            frames=tuple(spec.get("frames", ())),
            input_log=beside(spec.get("input_log")),
            hooks=spec.get("hooks", {}),
            scenario=beside(spec.get("scenario")),
            state_file=beside(spec.get("state_file")),
        )

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind}
        if self.frames:
            data["frames"] = list(self.frames)
        if self.input_log is not None:
            data["input_log"] = self.input_log
        if self.hooks:
            data["hooks"] = {hook: dict(names) for hook, names in self.hooks.items()}
        if self.scenario is not None:
            data["scenario"] = self.scenario
        if self.state_file is not None:
            data["state_file"] = self.state_file
        return data


def control_title_matches(actual: str, wanted: str) -> bool:
    """에이전트 제어 실행의 창 제목 규칙: **정확히 같음** (daemon 창 정하기와 runner 붙기가 같은
    함수를 쓴다 — 끝 개행·대소문자 차이도 다른 창이다, M7 R1)."""
    return actual == wanted


@dataclass(frozen=True, slots=True)
class BoundWindow:
    """daemon이 정한 에이전트 제어 실행의 대상 창 (M7 R1). runner는 창을 다시 찾지 않고 이
    바인딩에만 붙는다 — 붙을 때 PID·프로세스 생성 시각·제목을 확인하고 다르면 붙지 않는다(입력
    없음).
    `hwnd`가 0이면 daemon이 창을 하나로 정하지 못한 것이다(없음·여럿): 붙지 않는다.
    `match_title`이 False면(UX7 `@game`) 제목은 비교하지 않는다 — 로그인 뒤 제목이 바뀌는 게임도
    같은 프로세스(PID·생성 시각)의 같은 창이면 붙는다. 그때 `title`은 빈 글이다(기록에 실제 제목을
    남기지 않는다)."""

    hwnd: int
    pid: int
    created: str
    title: str
    match_title: bool = True

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "created": self.created,
            "title": self.title,
        }
        if not self.match_title:
            out["match_title"] = False
        return out

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> BoundWindow:
        return cls(
            int(data["hwnd"]),
            int(data["pid"]),
            str(data["created"]),
            str(data["title"]),
            bool(data.get("match_title", True)),
        )


@dataclass(frozen=True, slots=True)
class AttachSpec:
    """붙여 실행 (UX7 D): daemon이 기억한 게임 창. runner는 이 창을 처음 대상 창으로 두고 게임
    실행·종료 노드를 건너뛴다. `from_node`가 있으면 루트 그래프의 그 노드부터 시작한다."""

    hwnd: int
    pid: int
    created: str
    from_node: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "created": self.created,
            "from_node": self.from_node,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> AttachSpec:
        node = data.get("from_node")
        return cls(
            int(data["hwnd"]),
            int(data["pid"]),
            str(data["created"]),
            None if node is None else str(node),
        )


def bind_find_window(platform: Any, bound: BoundWindow) -> None:
    """실행 플랫폼의 창 찾기(`find_window`)를 그 바인딩 확인으로 바꾼다 (에이전트 제어 실행)."""
    from kookabug_sdk.types import WindowRef

    def find_window(title: str | None, process_name: str | None, owned: bool) -> Any:
        if bound.hwnd == 0:
            return None
        ref = WindowRef(
            handle=bound.hwnd, title=bound.title, pid=bound.pid, process_created=bound.created
        )
        try:
            info = platform.window_info(ref)
        except Exception:  # 닫힘·다른 프로세스가 다시 씀(window_gone·mismatch)
            return None
        window = info.window
        if (
            window.handle != bound.hwnd
            or window.pid != bound.pid
            or str(window.process_created) != bound.created
            or (bound.match_title and not control_title_matches(str(info.title), bound.title))
        ):
            return None
        if not bound.match_title:
            # `@game`(UX7): 창 제목에 계정 ID 같은 값이 들어가는 게임이 있다 — 실행 기록(창 붙기
            # 출력)에는 실제 제목 대신 `@game`만 남긴다
            return replace(window, title=GAME_LABEL)
        return window

    platform.find_window = find_window


@dataclass(frozen=True, slots=True)
class ControlSpec:
    pipe: str
    key: bytes


@dataclass(frozen=True, slots=True)
class RunSpec:
    run_id: str
    run_dir: Path
    workspace_root: Path
    graph: str
    control: ControlSpec
    job_name: str
    supervisor: ProcessId
    deadline_ms: int
    profile: str | None = None
    settings: Mapping[str, Any] = field(default_factory=dict[str, Any])
    plugin_modules: tuple[str, ...] = ()
    platform: PlatformSpec = field(default_factory=PlatformSpec)
    worker_cancel_grace_ms: int = DEFAULT_WORKER_CANCEL_GRACE_MS
    worker_start_timeout_ms: int = DEFAULT_WORKER_START_TIMEOUT_MS
    shutdown_grace_ms: int = DEFAULT_SHUTDOWN_GRACE_MS
    self_kill_margin_ms: int = DEFAULT_SELF_KILL_MARGIN_MS
    capture_timeout_ms: int = DEFAULT_CAPTURE_TIMEOUT_MS
    frame_budget_mib: int = DEFAULT_FRAME_BUDGET_MIB
    frame_output_refs: int = DEFAULT_FRAME_OUTPUT_REFS
    breakpoints: tuple[Breakpoint, ...] = ()
    """시작할 때의 브레이크포인트 (M3 2.1). 사람이 UI에서 시작한 실행만 daemon이 채운다."""
    graph_value: Mapping[str, Any] | None = None
    """루트 그래프 값 (M5 에이전트 제어 실행). 있으면 워크스페이스 파일 대신 이 값을 스냅샷에
    쓴다."""
    source: str | None = None
    """실행 출처 (`agent_control`). `run.json`에 남는다."""
    agent: Mapping[str, Any] | None = None
    """그 실행을 낸 에이전트 (`{id}`, 에이전트 제어 실행)."""
    record_override: Mapping[str, Any] | None = None
    """실행별 기록 강제 (`{screenshots: off, video: off, by}`, M7 R2 — `redact_secrets`는 무시,
    UX11 B). 시작 정책에 덮고 `run.json`에 남긴다."""
    bound_window: BoundWindow | None = None
    """에이전트 제어 실행의 대상 창 (M7 R1). 있으면 창 붙기는 이 바인딩만 쓴다."""
    unattended: bool = False
    """사람 없는 Agent 연결이 시작한 실행 (M8 3.5): 치트 노드는 무인 허용 분류만 통과한다."""
    overlay: Mapping[str, Mapping[str, str]] | None = None
    """스냅샷 덧씌움 (M8 3.6): 워크스페이스 기준 경로 → `{file: overlay/<n>.bin, sha256}`. 감독자가
    시작 때 실행 폴더에 고정한 바이트다."""
    basis: Mapping[str, Any] | None = None
    """`run.json basis`에 남길 실행 기준 기록 (M8 3.6)."""
    job: str | None = None
    """이 실행을 낸 작업 ID (M8)."""
    forbidden: tuple[Mapping[str, str], ...] | None = None
    """Agent 주체 실행의 금지 동작 (M8 3.7·R6, daemon이 시작 때 고정). 있으면 runner가 입력마다
    `forbidden.judge`를 부른다. 사람·검증 실행에는 없다."""
    attach: AttachSpec | None = None
    """붙여 실행 (UX7 D): 켜져 있는 게임 창·시작 노드. 있으면 `source`는 `agent_attach`다."""
    games: tuple[KnownGame, ...] = ()
    """daemon이 기억하는 게임 (UX13 B1): 같은 실행 파일을 띄우기 직전에 끝낸다."""
    keep_game: bool = False
    """UX16 E1: 실행이 끝나도 이 실행이 띄운 게임을 끄지 않는다 — runner는 띄울 때 `game.kept`
    이벤트를 남기고, 감독자는 실행 Job을 정리하지 않고 넘긴다 (daemon이 부른 주체의 게임으로)."""

    @classmethod
    def from_json(cls, data: Any) -> RunSpec:
        if not isinstance(data, dict):
            raise SpecError("실행 사양은 JSON 객체다")
        problems = check_shape(data, "rpc", ref="#/$defs/RunSpec")
        if problems:
            detail = "; ".join(f"{d.pointer or '/'} {d.message}" for d in problems[:5])
            raise SpecError(f"실행 사양 형식 오류: {detail}")
        spec: dict[str, Any] = data
        platform: dict[str, Any] = spec["platform"]
        control: dict[str, Any] = spec["control"]
        optional = {
            name: spec[name]
            for name in (
                "worker_cancel_grace_ms",
                "worker_start_timeout_ms",
                "shutdown_grace_ms",
                "self_kill_margin_ms",
                "capture_timeout_ms",
                "frame_budget_mib",
                "frame_output_refs",
            )
            if name in spec
        }
        return cls(
            run_id=spec["run_id"],
            run_dir=Path(spec["run_dir"]),
            workspace_root=Path(spec["workspace_root"]),
            graph=spec["graph"],
            control=ControlSpec(control["pipe"], bytes.fromhex(control["key"])),
            job_name=spec["job_name"],
            supervisor=ident_from_json(spec["supervisor"]),
            deadline_ms=spec["deadline_ms"],
            profile=spec["profile"],
            settings=dict(spec["settings"]),
            plugin_modules=tuple(spec["plugin_modules"]),
            platform=PlatformSpec(
                kind=platform["kind"],
                frames=tuple(platform.get("frames", ())),
                input_log=platform.get("input_log"),
                hooks={h: dict(n) for h, n in platform.get("hooks", {}).items()},
                scenario=platform.get("scenario"),
                state_file=platform.get("state_file"),
            ),
            breakpoints=Breakpoint.many(spec.get("breakpoints", ())),
            graph_value=spec.get("graph_value"),
            source=spec.get("source"),
            agent=spec.get("agent"),
            record_override=spec.get("record_override"),
            bound_window=(
                None
                if spec.get("bound_window") is None
                else BoundWindow.from_json(spec["bound_window"])
            ),
            unattended=bool(spec.get("unattended", False)),
            overlay=spec.get("overlay"),
            basis=spec.get("basis"),
            job=spec.get("job"),
            forbidden=(
                None if spec.get("forbidden") is None else tuple(dict(i) for i in spec["forbidden"])
            ),
            attach=None if spec.get("attach") is None else AttachSpec.from_json(spec["attach"]),
            games=tuple(KnownGame.from_json(g) for g in spec.get("games", ())),
            keep_game=bool(spec.get("keep_game", False)),
            **optional,
        )

    @classmethod
    def loads(cls, text: str | bytes) -> RunSpec:
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SpecError(f"실행 사양이 JSON이 아니다: {exc}") from exc
        return cls.from_json(data)

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_dir": str(self.run_dir),
            "workspace_root": str(self.workspace_root),
            "graph": self.graph,
            "control": {"pipe": self.control.pipe, "key": self.control.key.hex()},
            "job_name": self.job_name,
            "supervisor": ident_to_json(self.supervisor),
            "deadline_ms": self.deadline_ms,
            "profile": self.profile,
            "settings": dict(self.settings),
            "plugin_modules": list(self.plugin_modules),
            "platform": self.platform.to_json(),
            "worker_cancel_grace_ms": self.worker_cancel_grace_ms,
            "worker_start_timeout_ms": self.worker_start_timeout_ms,
            "shutdown_grace_ms": self.shutdown_grace_ms,
            "self_kill_margin_ms": self.self_kill_margin_ms,
            "capture_timeout_ms": self.capture_timeout_ms,
            "frame_budget_mib": self.frame_budget_mib,
            "frame_output_refs": self.frame_output_refs,
            "breakpoints": [bp.to_json() for bp in self.breakpoints],
            **({} if self.graph_value is None else {"graph_value": dict(self.graph_value)}),
            **({} if self.source is None else {"source": self.source}),
            **({} if self.agent is None else {"agent": dict(self.agent)}),
            **(
                {}
                if self.record_override is None
                else {"record_override": dict(self.record_override)}
            ),
            **({} if self.bound_window is None else {"bound_window": self.bound_window.to_json()}),
            **({"unattended": True} if self.unattended else {}),
            **(
                {}
                if self.overlay is None
                else {"overlay": {k: dict(v) for k, v in self.overlay.items()}}
            ),
            **({} if self.basis is None else {"basis": dict(self.basis)}),
            **({} if self.job is None else {"job": self.job}),
            **({} if self.forbidden is None else {"forbidden": [dict(i) for i in self.forbidden]}),
            **({} if self.attach is None else {"attach": self.attach.to_json()}),
            **({"games": [g.to_json() for g in self.games]} if self.games else {}),
            **({"keep_game": True} if self.keep_game else {}),
        }
