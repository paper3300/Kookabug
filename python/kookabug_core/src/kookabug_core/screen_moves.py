"""화면 이동 정리 규칙 (UX15 C·E) — 저장·자동 반영·지도 계산이 같이 쓴다.

- 점 클릭 = 요소 클릭 (C): 점 클릭 이동의 점이 같은 카드 요소 rect 안이고, 도착이 같은 그 요소의
  클릭 이동이 있으면 점 이동은 요소 이동에 합친다(요소 이동 하나만, 점 이동의 note는 요소 이동에
  note가 없을 때 옮긴다). 지켜야 할 이동(사람이 쓴 이동)은 `keep`으로 빼고 합치지 않는다
- 같은 입력 (E): 같은 요소, 그 요소 rect 안의 점, 같은 점은 같은 입력이다

이동은 화면 파일 모양 그대로의 dict(`{via, to, status, note?}`)다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

__all__ = ["collapse_points", "element_rects", "input_of", "inside"]

Rect = Sequence[float]


def inside(point: Sequence[float], rect: Rect) -> bool:
    """비율 점이 비율 rect `[x, y, 너비, 높이]` 안인가 (경계 포함)."""
    x, y = float(point[0]), float(point[1])
    rx, ry, rw, rh = (float(v) for v in rect)
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def element_rects(elements: Iterable[Any]) -> dict[str, Rect]:
    """요소 목록(dict 또는 `ScreenElement`) → 이름 → rect. 모양이 틀린 것은 뺀다."""
    out: dict[str, Rect] = {}
    for e in elements:
        name = e.get("name") if isinstance(e, Mapping) else getattr(e, "name", None)
        rect = e.get("rect") if isinstance(e, Mapping) else getattr(e, "rect", None)
        if isinstance(name, str) and isinstance(rect, list | tuple) and len(rect) == 4:  # pyright: ignore[reportUnknownArgumentType]
            out.setdefault(name, tuple(float(v) for v in rect))  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return out


def _click(via: Any) -> Mapping[str, Any] | None:
    if not isinstance(via, Mapping):
        return None
    click = via.get("click")  # pyright: ignore[reportUnknownMemberType]
    return click if isinstance(click, Mapping) else None  # pyright: ignore[reportUnknownVariableType]


def _point(via: Any) -> tuple[float, float] | None:
    click = _click(via)
    point = None if click is None else click.get("point")
    if isinstance(point, list | tuple) and len(point) == 2:  # pyright: ignore[reportUnknownArgumentType]
        return float(point[0]), float(point[1])  # pyright: ignore[reportUnknownArgumentType]
    return None


def _element(via: Any) -> str | None:
    click = _click(via)
    name = None if click is None else click.get("element")
    return name if isinstance(name, str) else None


def input_of(via: Any, rects: Mapping[str, Rect]) -> str | None:
    """같은 입력 열쇠 (E). 요소 클릭은 `element:<이름>`, 점 클릭은 그 점을 담은 가장 작은 요소가
    있으면 그 요소, 없으면 `point:<x>,<y>`, 키는 `key:<키>`. 저절로(wait)는 입력이 아니라 None."""
    if not isinstance(via, Mapping):
        return None
    element = _element(via)
    if element is not None:
        return f"element:{element}"
    point = _point(via)
    if point is not None:
        holders = [(r[2] * r[3], n) for n, r in rects.items() if inside(point, r)]
        if holders:
            return f"element:{min(holders)[1]}"
        return f"point:{point[0]:.4f},{point[1]:.4f}"
    key = via.get("key")  # pyright: ignore[reportUnknownMemberType]
    if isinstance(key, str):
        return f"key:{key}"
    return None


def collapse_points(
    moves: Sequence[Mapping[str, Any]],
    rects: Mapping[str, Rect],
    *,
    keep: Callable[[Mapping[str, Any]], bool] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, int]]:
    """점 클릭 이동을 같은 도착의 요소 클릭 이동에 합친다 (C). (새 목록, 남은 요소 이동 위치 → 합친
    점 이동 수). `keep(이동)`이 참인 점 이동은 그대로 둔다(사람이 쓴 이동). 요소 이동이 untried고 점
    이동이 tried면 요소 이동을 tried로, 요소 이동에 note가 없으면 점 이동의 note를 옮긴다 — 요소
    이동도 `keep`이면 바꾸지 않는다."""
    out = [dict(m) for m in moves]
    merged: dict[int, int] = {}
    drop: set[int] = set()
    for i, m in enumerate(out):
        point = _point(m.get("via"))
        if point is None or (keep is not None and keep(moves[i])):
            continue
        host = next(
            (
                j
                for j, o in enumerate(out)
                if j not in drop
                and o.get("to") == m.get("to")
                and (name := _element(o.get("via"))) is not None
                and name in rects
                and inside(point, rects[name])
            ),
            None,
        )
        if host is None:
            continue
        drop.add(i)
        merged[host] = merged.get(host, 0) + 1
        target = out[host]
        if keep is not None and keep(moves[host]):
            continue
        if m.get("status") == "tried":
            target["status"] = "tried"
        if m.get("note") is not None and target.get("note") is None:
            target["note"] = m["note"]
    kept: list[dict[str, Any]] = []
    index: dict[int, int] = {}
    for i, m in enumerate(out):
        if i in drop:
            continue
        index[i] = len(kept)
        kept.append(m)
    return kept, {index[j]: n for j, n in merged.items() if j in index}
