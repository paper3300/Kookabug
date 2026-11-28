"""실행 진행 요약과 주의 사건 (UX16 A1 — `run.status`의 `wait_ms`).

`kb_run_status`가 오래(최대 10분) 기다리다가 실행이 끝나거나 **주의 사건**이 생기면 바로 돌려준다.
돌려줄 때 지금 노드 제목·경과·마지막 주의 사건 몇 줄을 함께 줘서 `kb_run_events`를 따로 볼 일을
줄인다.

주의 사건 (Agent가 지금 판단할 것 — UX16 2라운드에서 좁힘):
- `step.end` status `error`
- `step.end` status `fail` 중 **처리되지 않은 것**(그 fail 출구에 다음 노드가 이어지지 않음 — 실행이
  실패로 끝난다)과 **재시도 끝 실패**(attempt > 1). 출구에 다음 노드를 이은 fail 갈래("캐릭터 없음 →
  생성" 같은 정상 갈래)는 주의 사건이 아니다
- `window.changed` — 대상 창이 바뀜
- `cancel.requested` · `control.lost`
- `foreign_game_process` — 같은 실행 파일의 낯선 프로세스(UX16 F1)

재시도 중간 시도(`attempt.end`)는 주의 사건이 아니다 — 재시도 뒤 성공하면 아무 일도 아니고, 끝내
실패하면 그 스텝의 `step.end`가 재시도 끝 실패로 남는다.

요약 글은 노드 제목·출구·오류 코드만 쓴다 (스텝 메시지 원문은 넣지 않는다 — 분류 가림은
`kb_run_events`가 한다).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from kookabug_core.record.index import ExitWiring, node_titles

__all__ = ["ATTENTION_KINDS", "ATTENTION_LIMIT", "attention_line", "is_attention", "progress"]

ATTENTION_LIMIT: Final = 3
ATTENTION_KINDS: Final = frozenset(
    {
        "step.end",
        "window.changed",
        "cancel.requested",
        "control.lost",
        "foreign_game_process",
    }
)


def _title(folder: Path, graph: str, event: Mapping[str, Any], starts: Mapping[str, Any]) -> str:
    start = starts.get(str(event.get("step")))
    source = start if start is not None else event
    path = source.get("path")
    if isinstance(path, list) and path:
        try:
            titles = node_titles(folder, graph, [str(p) for p in path])
        except Exception:  # 스냅샷을 못 읽으면 노드 ID로
            titles = [str(p) for p in path]
        return " > ".join(titles[-2:])
    node = source.get("node")
    return str(node) if node else str(event.get("step") or "?")


def is_attention(
    event: Mapping[str, Any], starts: Mapping[str, Any], wiring: ExitWiring | None
) -> bool:
    """주의 사건인가 (모듈 설명). `starts`는 스텝 ID → `step.start`(호출 경로), `wiring`은 출구 연결
    (없으면 fail을 모두 처리되지 않은 것으로 본다)."""
    kind = event.get("event")
    if kind not in ATTENTION_KINDS:
        return False
    if kind != "step.end":
        return True
    status = event.get("status")
    if status == "error":
        return True
    if status != "fail":
        return False
    attempt = event.get("attempt")
    if isinstance(attempt, int) and attempt > 1:
        return True  # 재시도 끝 실패
    exit_ = event.get("exit")
    start = starts.get(str(event.get("step")))
    path = start.get("path") if start is not None else event.get("path")
    if wiring is None or not isinstance(path, list) or not path:
        return True
    return (
        wiring.wired([str(p) for p in path], exit_ if isinstance(exit_, str) else None) is not True
    )


def attention_line(
    folder: Path, graph: str, event: Mapping[str, Any], starts: Mapping[str, Any]
) -> str | None:
    """주의 사건이면 한 줄, 아니면 None."""
    kind = event.get("event")
    if kind == "attempt.end":
        return f"재시도: {_title(folder, graph, event, starts)} (출구 {event.get('exit')})"
    if kind == "step.end":
        status = event.get("status")
        if status == "fail":
            attempt = event.get("attempt")
            label = (
                "재시도 끝 실패" if isinstance(attempt, int) and attempt > 1 else "처리 안 된 fail"
            )
            return f"{label}: {_title(folder, graph, event, starts)} (출구 {event.get('exit')})"
        if status == "error":
            error = event.get("error")
            code = error.get("code") if isinstance(error, Mapping) else None
            return f"오류: {_title(folder, graph, event, starts)} ({code or 'error'})"
        return None
    if kind == "window.changed":
        return f"대상 창이 바뀜 (PID {event.get('pid')})"
    if kind == "cancel.requested":
        return f"취소 요청 ({event.get('reason')})"
    if kind == "control.lost":
        return "제어 연결 끊김"
    if kind == "foreign_game_process":
        return (
            f"같은 실행 파일의 다른 프로세스 PID {event.get('pid')}가 {event.get('at')}에 떴다 "
            "— 바깥 원인일 수 있음"
        )
    return None


def _elapsed_ms(started_at: str | None) -> int | None:
    if not started_at:
        return None
    try:
        start = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return max(0, int((datetime.now(UTC) - start).total_seconds() * 1000))


def progress(
    folder: Path,
    graph: str,
    events: Iterable[Mapping[str, Any]],
    *,
    started_at: str | None,
    since_seq: int,
) -> dict[str, Any]:
    """진행 요약 `{node, elapsed_ms, attention, new_attention}`.

    `events`는 실행의 이벤트(앞부분이 잘렸을 수 있다). `attention`은 마지막 주의 사건 몇 줄,
    `new_attention`은 그중 `since_seq` 뒤에 생긴 수."""
    starts: dict[str, Mapping[str, Any]] = {}
    open_steps: dict[str, Mapping[str, Any]] = {}
    found: list[tuple[int, Mapping[str, Any]]] = []
    wiring = ExitWiring(folder, graph)
    for event in events:
        kind = event.get("event")
        step = event.get("step")
        if kind == "step.start" and isinstance(step, str):
            starts[step] = event
            open_steps[step] = event
        elif kind == "step.end" and isinstance(step, str):
            open_steps.pop(step, None)
        if kind in ATTENTION_KINDS and is_attention(event, starts, wiring):
            seq = event.get("seq")
            found.append((seq if isinstance(seq, int) else 0, event))
    node: str | None = None
    if open_steps:
        last = list(open_steps.values())[-1]
        node = _title(folder, graph, last, starts)
    # 제목(스냅샷 읽기)은 보여 줄 마지막 몇 줄만
    lines = [attention_line(folder, graph, e, starts) for _, e in found[-ATTENTION_LIMIT:]]
    return {
        "node": node,
        "elapsed_ms": _elapsed_ms(started_at),
        "attention": [line for line in lines if line is not None],
        "new_attention": sum(1 for seq, _ in found if seq > since_seq),
    }
