"""화면 지도 저장·식별 (M7 계획 3.5·3.6, 10장 R4) — `screens.save`(`kb_screen_save`)·
`screens.identify`(`kb_screen_identify`).

저장은 에이전트의 자기 탐색 세션 폴더(`screens/_explored/<세션>/`)에만 쓴다. 경로는 daemon이
조합한다(키는 `^[a-z][a-z0-9_]{0,63}$`). 잠금 순서는 `screens.lock` → 세션 잠금.

정지 화면 보호(3.5a): 프레임 판정(`FrameGuard.effective`)이 `clear`일 때만 대표 스크린샷·이미지 조건
crop·OCR 조건 확인을 한다. 아니면 `detect`에 조건이 있으면 `frame_protected`로 거부하고, 조건이
없으면(이동·요소·제목만) 스크린샷 없이 저장한다. 판정 조건이 없는 새 후보는 `incomplete`다.
쓰기 전에 모든 글자 필드를 3.5b 검사(`explore.check_texts`)로 본다 — 값은 어디에도 쓰지 않는다.

식별은 확정 화면 + 자기 세션 후보의 `detect`를 그 프레임에서 평가한다. 프레임이 `clear`가 아니면
OCR 조건은 평가하지 않는다(`unknown` — 비밀값 추측 통로 차단). 읽은 글자는 결과에 넣지 않는다.
판정 조건 없는 후보·`of`만 있는 후보는 `matches`에 넣지 않는다.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

from kookabug_core.canonical import loads_strict
from kookabug_core.documents import DocumentError, write_atomic
from kookabug_core.screens import (
    EXPLORE_FILE,
    EXPLORED_DIR,
    SCREENS_DIR,
    SUFFIX,
    ScreenDef,
    ScreenFileError,
    candidate_ref,
    explored_candidates,
    is_screen_key,
    parse_screen,
    read_screen_file,
    screen_index,
)
from kookabug_core.workspace import Workspace
from kookabug_daemon.explore import (
    ExploreSession,
    RecordedMove,
    check_texts,
    job_secrets,
    plain_path,
    write_lock,
)
from kookabug_daemon.protocol import InvalidParams, RequestFailed

if TYPE_CHECKING:
    from kookabug_daemon.frame_guard import FrameGuard
    from kookabug_daemon.frames import EditorFrame
    from kookabug_sdk.types import Target

__all__ = [
    "SHOT_SIDE",
    "add_moves",
    "adopted_ids",
    "arrival",
    "disconnected",
    "identify",
    "judgeable",
    "link",
    "relocate",
    "retarget",
    "save",
    "specificity",
]

SHOT_SIDE: Final = 1280
"""대표 스크린샷 긴 변 (U7)."""
_LIMITS: Final = {"title": 200, "description": 2000, "element": 100, "note": 256, "ocr": 100}


def _bad(text: str) -> InvalidParams:
    return InvalidParams(text)


def _length(name: str, value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _bad(f"{name}은(는) 빈 글자가 아닌 문자열이어야 한다")
    if len(value) > limit:
        raise _bad(f"{name}은(는) {limit}자 이하여야 한다")
    return value


def _rect_px(value: Any, frame: EditorFrame, name: str) -> tuple[int, int, int, int]:
    if not isinstance(value, list) or len(cast(list[Any], value)) != 4:
        raise _bad(f"{name}은(는) [x, y, 너비, 높이]다")
    x, y, w, h = (int(v) for v in cast(list[Any], value))
    if w < 1 or h < 1 or x < 0 or y < 0 or x + w > frame.width or y + h > frame.height:
        raise _bad(f"{name} {[x, y, w, h]}이(가) 정지 화면({frame.width}x{frame.height}) 밖이다")
    return x, y, w, h


def _norm(rect: tuple[int, int, int, int], frame: EditorFrame) -> list[float]:
    x, y, w, h = rect
    fw, fh = frame.width, frame.height
    return [round(x / fw, 4), round(y / fh, 4), round(w / fw, 4), round(h / fh, 4)]


def _point_norm(value: Any, frame: EditorFrame) -> list[float]:
    if not isinstance(value, list) or len(cast(list[Any], value)) != 2:
        raise _bad("click.point는 [x, y]다")
    x, y = (int(v) for v in cast(list[Any], value))
    if not (0 <= x < frame.width and 0 <= y < frame.height):
        raise _bad(f"click.point {[x, y]}이(가) 정지 화면 밖이다")
    return [round(x / frame.width, 4), round(y / frame.height, 4)]


def _loader(root: Path) -> Callable[[str], Target]:
    from kookabug_platform.vision import load_target_file
    from kookabug_sdk.types import Target

    cache: dict[str, Target] = {}

    def load(rel: str) -> Target:
        if rel not in cache:
            path = Workspace.resolve_from("", rel)
            if path is None:
                raise ValueError(f"target 경로 '{rel}'이(가) 워크스페이스 밖이다")
            found = load_target_file(root.joinpath(*path.split("/")))
            cache[rel] = Target(name=rel, path=found.path, spec=found.spec)
        return cache[rel]

    return load


def _reader(daemon: Any) -> Any:
    from kookabug_platform.ocr.engine import Ocr

    return Ocr(daemon.targets.ocr())


# ---------------------------------------------------------------- 식별


def adopted_ids(root: Path, session_id: str) -> dict[str, str]:
    """이 세션에서 자동 반영한 후보 키 → 확정 화면 ID (UX15 — 후보 원본이 남아 있는 것)."""
    path = root / SCREENS_DIR / EXPLORED_DIR / session_id / EXPLORE_FILE
    data = _read_json(path) or {}
    promoted = data.get("promoted")
    adopted = data.get("adopted")
    if not isinstance(promoted, dict) or not isinstance(adopted, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in cast(dict[str, Any], promoted).items()
        if isinstance(v, str) and k in adopted
    }


def _key_free(root: Path, session: ExploreSession, key: str) -> bool:
    """확정 화면 ID와 같은 후보 키를 확인 없이 저장해도 되는가: 이 세션이 그 키를 그 ID로 자동
    반영했거나, 자동 반영이 켜져 있고 이 세션에 그 키 후보가 이미 있다(그때 받아들인 것 — 반영이 갈
    곳을 정한다). 정책 끔은 옛 규칙."""
    from kookabug_daemon.screen_adopt import enabled

    if adopted_ids(root, session.id).get(key) == key:
        return True
    card = root / SCREENS_DIR / EXPLORED_DIR / session.id / f"{key}{SUFFIX}"
    return card.is_file() and enabled(root)


def _same_key_refused(key: str) -> RequestFailed:
    return RequestFailed(
        "screen_exists",
        f"확정 화면 '{key}'이(가) 이미 있다 — 같은 화면이 아니거나 같은지 판정하지 못했다. 다른 "
        "화면이면 다른 키를 쓴다(같은 화면이면 그 화면의 판정 조건이 보이는 정지 화면으로 "
        "저장한다)",
    )


def _same_as_staged(
    daemon: Any,
    session: ExploreSession,
    key: str,
    params: Mapping[str, Any],
    detect: Mapping[str, Any],
    staging: Path,
    shot: Mapping[str, Any] | None,
) -> bool:
    """저장하려는 후보(스테이징 파일)가 다른 세션 확정 화면 `key`와 같은 화면인가 (UX15 검수 1
    High — 같으면 자동 반영이 합치고, 아니면 키를 막아 `_2`·모호한 `to`가 생기지 않게)."""
    from kookabug_daemon.screen_adopt import same_as

    if shot is None or not detect:
        return False
    root: Path = daemon.root
    staged = staging.relative_to(root).as_posix()
    final = f"{session.rel}/targets/{key}/"
    temp: dict[str, Any] = {}
    for group, items in detect.items():
        temp[group] = [
            {"$target": f"{staged}/{item['$target'][len(final) :]}"}
            if isinstance(item.get("$target"), str) and item["$target"].startswith(final)
            else dict(item)
            for item in cast(list[dict[str, Any]], items)
        ]
    doc: dict[str, Any] = {
        "format": "kookabug.screen/1",
        "kind": params.get("kind") or "screen",
        "detect": temp,
        "shot": {**shot, "image": f"{staged}/{key}.shot.png"},
    }
    try:
        screen = parse_screen(doc, f"{staged}/{key}{SUFFIX}")
    except ScreenFileError:
        return False
    return same_as(daemon, screen, key) is True


def _candidates_for(
    workspace: Workspace, session: ExploreSession | None
) -> list[tuple[str, str, str, ScreenDef]]:
    """(node, id 또는 key, state, 화면) — 확정 화면 + 자기 세션 후보. 이 세션이 자동 반영한 확정
    화면은 빼고 그 후보로 본다 (UX15 — 세션은 자기 후보 키로 이어 간다, 반영은 저장 때 따라간다)."""
    out: list[tuple[str, str, str, ScreenDef]] = []
    mine = (
        [
            c
            for c in explored_candidates(workspace)
            if c.session == session.id and c.placement == "session" and c.screen is not None
        ]
        if session is not None
        else []
    )
    ids = adopted_ids(workspace.root, session.id) if session is not None else {}
    # `of` 카드(확정 화면에서 나가는 이동만)는 판정 조건이 없다 — 그 확정 화면은 그대로 본다
    mirrored = {
        ids[c.key]
        for c in mine
        if c.key in ids and c.screen and c.screen.of is None and c.screen.detect()
    }
    for sid, paths in sorted(screen_index(workspace).items()):
        if len(paths) != 1 or sid in mirrored:
            continue
        path = workspace.resolve(paths[0])
        if path is None:
            continue
        try:
            out.append((sid, sid, "confirmed", read_screen_file(path, paths[0])))
        except ScreenFileError:
            continue
    for c in mine:
        assert c.screen is not None
        out.append((f"x:{c.session}/{c.key}", c.key, "explored", c.screen))
    return out


def identify(
    daemon: Any,
    frame: EditorFrame,
    session: ExploreSession | None,
    *,
    exclude: str | None = None,
) -> dict[str, Any]:
    """그 정지 화면에 맞는 화면들. `exclude`는 뺄 node (저장한 자기 자신)."""
    from kookabug_platform.screens import evaluate_screen
    from kookabug_platform.vision import Vision

    workspace = Workspace.open(daemon.root)
    guard: FrameGuard = daemon.guard
    clear = guard.effective(frame).clear
    reader = _reader(daemon) if clear else None
    load = _loader(daemon.root)
    matches: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    checked = 0
    for node, name, state, screen in _candidates_for(workspace, session):
        if node == exclude or not screen.detect():
            continue  # 판정 조건 없는 후보·of만 있는 후보는 판정하지 않는다
        checked += 1
        entry: dict[str, Any] = {
            "node": node,
            "state": state,
            "title": screen.title,
            "kind": screen.kind,
            "conditions": len(screen.detect()),
        }
        entry["id" if state == "confirmed" else "key"] = name
        try:
            result = evaluate_screen(screen, load, frame.pixels, frame.meta(), Vision(), ocr=reader)
        except Exception as exc:  # target 깨짐·OCR 실패: 그 화면만 문제로
            problems.append({"node": node, "problem": type(exc).__name__})
            continue
        if result.state == "matched":
            matches.append(entry)
        elif result.state == "unknown":
            unknown.append(entry)
    matches.sort(key=specificity)  # 안정 정렬 — 같으면 지금 순서 (UX11 A2)
    return {"matches": matches, "unknown": unknown, "checked": checked, "problems": problems}


def judgeable(daemon: Any, session: ExploreSession | None, ref: tuple[str, str]) -> bool:
    """그 화면(`(confirmed|explored, id|key)`)이 판별 대상인가 — 판정 조건이 있는 카드 (UX16 검수
    1 High: 조건 없는 카드는 프레임에서 확인할 수 없으므로 판별이 없다고 출발을 버리지 않는다).
    못 찾으면 False."""
    workspace = Workspace.open(daemon.root)
    for _, name, state, screen in _candidates_for(workspace, session):
        if (state, name) == ref:
            return bool(screen.detect())
    return False


def specificity(match: Mapping[str, Any]) -> tuple[int, int]:
    """식별 결과 정렬 열쇠 (작을수록 구체적, UX11 A2): 팝업 먼저, 그다음 판정 조건이 많은 것.
    반투명 팝업은 뒤 화면 글자가 보여 뒤 화면 조건도 맞는다 — 더 구체적인 쪽이 지금 화면이다."""
    return (0 if match.get("kind") == "popup" else 1, -int(match.get("conditions") or 0))


def arrival(
    matches: Sequence[Mapping[str, Any]], origin: tuple[str, str] | None
) -> Mapping[str, Any] | None:
    """도착 화면 (UX11 A2): 가장 구체적인 화면. 그것이 출발 화면이고 같은 정도로 구체적인 다른
    화면도 맞으면 그 다른 화면에 도착한 것으로 본다. 맞는 화면이 없으면 None."""
    if not matches:
        return None
    ranked = sorted(matches, key=specificity)
    first = ranked[0]
    if origin is None or _ref(first) != origin:
        return first
    other = next(
        (m for m in ranked[1:] if _ref(m) != origin and specificity(m) == specificity(first)),
        None,
    )
    return first if other is None else other


def _ref(match: Mapping[str, Any]) -> tuple[str, str]:
    state = "confirmed" if match.get("state") == "confirmed" else "explored"
    return state, str(match.get("id") or match.get("key"))


# ---------------------------------------------------------------- 저장


def _conditions(
    params: Mapping[str, Any], frame: EditorFrame
) -> list[tuple[str, str, tuple[int, int, int, int], str | None]]:
    """(그룹, 종류 image|ocr, 프레임 px 상자, OCR 글자)."""
    detect = params.get("detect")
    if detect is None:
        return []
    if not isinstance(detect, dict):
        raise _bad("detect는 {all?, none?}이다")
    out: list[tuple[str, str, tuple[int, int, int, int], str | None]] = []
    for group in ("all", "none"):
        for i, cond in enumerate(cast(list[Any], cast(dict[str, Any], detect).get(group) or [])):
            if not isinstance(cond, dict):
                raise _bad(f"detect.{group}[{i}]은(는) 객체다")
            item = cast(dict[str, Any], cond)
            if "image" in item:
                out.append((group, "image", _rect_px(item["image"], frame, "image"), None))
            elif "ocr" in item:
                text = _length("ocr text", item.get("text"), _LIMITS["ocr"])
                out.append((group, "ocr", _rect_px(item["ocr"], frame, "ocr"), text))
            else:
                raise _bad(f"detect.{group}[{i}]은(는) image 또는 ocr이다")
    return out


def _texts(params: Mapping[str, Any]) -> list[tuple[str, str]]:
    """3.5b 표의 글자 필드 전부 (필드 이름, 글자)."""
    out: list[tuple[str, str]] = [("key", str(params.get("key", "")))]
    for name in ("title", "description", "of"):
        if isinstance(params.get(name), str):
            out.append((name, params[name]))
    for i, e in enumerate(cast(list[Any], params.get("elements") or [])):
        if isinstance(e, dict) and isinstance(cast(dict[str, Any], e).get("name"), str):
            out.append((f"elements[{i}].name", cast(dict[str, Any], e)["name"]))
    for i, m in enumerate(cast(list[Any], params.get("moves") or [])):
        if not isinstance(m, dict):
            continue
        move = cast(dict[str, Any], m)
        for name in ("to", "note"):
            if isinstance(move.get(name), str):
                out.append((f"moves[{i}].{name}", move[name]))
        via = move.get("via")
        if isinstance(via, dict):
            via_map = cast(dict[str, Any], via)
            click = via_map.get("click")
            if isinstance(click, dict) and isinstance(
                cast(dict[str, Any], click).get("element"), str
            ):
                out.append(
                    (f"moves[{i}].via.click.element", cast(dict[str, Any], click)["element"])
                )
            if isinstance(via_map.get("key"), str):
                out.append((f"moves[{i}].via.key", via_map["key"]))
    detect = params.get("detect")
    if isinstance(detect, dict):
        for group in ("all", "none"):
            for j, cond in enumerate(
                cast(list[Any], cast(dict[str, Any], detect).get(group) or [])
            ):
                if isinstance(cond, dict) and isinstance(
                    cast(dict[str, Any], cond).get("text"), str
                ):
                    out.append((f"detect.{group}[{j}].text", cast(dict[str, Any], cond)["text"]))
    return out


def _moves(
    params: Mapping[str, Any], frame: EditorFrame, confirmed: Mapping[str, Any]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, m in enumerate(cast(list[Any], params.get("moves") or [])):
        if not isinstance(m, dict):
            raise _bad(f"moves[{i}]은(는) 객체다")
        move = cast(dict[str, Any], m)
        via = move.get("via")
        if not isinstance(via, dict):
            raise _bad(f"moves[{i}].via가 없다")
        via_map = cast(dict[str, Any], via)
        click = via_map.get("click")
        if "wait" in via_map:
            shaped: dict[str, Any] = {"wait": {}}  # 입력 없이 저절로 (UX11 A1)
        elif isinstance(click, dict) and "point" in cast(dict[str, Any], click):
            shaped = {"click": {"point": _point_norm(cast(dict[str, Any], click)["point"], frame)}}
        elif isinstance(click, dict):
            shaped = {"click": {"element": cast(dict[str, Any], click).get("element")}}
        else:
            shaped = {"key": via_map.get("key")}
        to = move.get("to")
        # 새 후보 키(같은 세션)이거나 이미 있는 확정 화면 ID (기존 ID는 파일 이름 그대로)
        if to is not None and (
            not isinstance(to, str) or not (is_screen_key(to) or to in confirmed)
        ):
            raise _bad(f"moves[{i}].to {to!r}은(는) 후보 키 규칙도 확정 화면 ID도 아니다")
        entry: dict[str, Any] = {"via": shaped, "to": to, "status": move.get("status")}
        if move.get("note") is not None:
            entry["note"] = _length(f"moves[{i}].note", move["note"], _LIMITS["note"])
        out.append(entry)
    return out


def _collapse(doc: dict[str, Any]) -> None:
    """점 클릭 = 요소 클릭 (UX15 C): 점이 요소 rect 안이고 도착이 같은 요소 클릭 이동이 있으면 점
    이동을 그 요소 이동에 합친다 (후보 카드 — 에이전트가 쓴 것)."""
    from kookabug_core.screen_moves import collapse_points, element_rects

    moves = [m for m in cast(list[Any], doc.get("moves") or []) if isinstance(m, dict)]
    if not moves:
        return
    rects = element_rects(cast(list[Any], doc.get("elements") or []))
    kept, _ = collapse_points(cast(list[dict[str, Any]], moves), rects)
    doc["moves"] = kept


def _merge_moves(old: Sequence[Any], new: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = [dict(cast(dict[str, Any], m)) for m in old if isinstance(m, dict)]
    for move in new:
        same = next(
            (m for m in merged if m.get("via") == move["via"] and m.get("to") == move["to"]), None
        )
        if same is None:
            merged.append(move)
        else:
            same.update(move)
    return merged


def _split_pending(
    moves: list[dict[str, Any]], key: str
) -> tuple[list[dict[str, Any]], list[tuple[tuple[str, str], dict[str, Any]]]]:
    """`to` 없는 `tried` 이동은 카드에 쓰지 않고 대기 이동으로 돌린다 (UX7 C): 다음에 새 후보를
    저장하면 그 키로 `to`를 채운다 — "가 본 이동에는 to가 있어야 한다"를 에이전트가 맞추지 않게.
    `moves`는 `_moves()`가 프레임 기준으로 검증·정규화(픽셀→비율)한 것이다 — note 등 속성도 그대로
    (UX7 검수 1 Mid 4)."""
    kept: list[dict[str, Any]] = []
    pending: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for move in moves:
        if move.get("status") == "tried" and move.get("to") is None:
            pending.append((("explored", key), {k: v for k, v in move.items() if k != "to"}))
        else:
            kept.append(move)
    return kept, pending


def save(call: Any, frame: EditorFrame, session: ExploreSession) -> dict[str, Any]:
    """`screens.save` 본체 (막히는 호출). 판정·세션 확인은 처리기가 했다."""
    daemon = call.daemon
    params: Mapping[str, Any] = call.params
    root: Path = daemon.root
    key = params.get("key")
    if not isinstance(key, str) or not is_screen_key(key):
        raise _bad("key는 ^[a-z][a-z0-9_]{0,63}$ 규칙의 후보 키다")
    rel = f"{session.rel}/{key}{SUFFIX}"
    assert candidate_ref(rel) == (session.id, key)
    title = params.get("title")
    if title is not None:
        _length("title", title, _LIMITS["title"])
    if params.get("description") is not None:
        _length("description", params["description"], _LIMITS["description"])
    elements_in = cast(list[Any], params.get("elements") or [])
    for i, e in enumerate(elements_in):
        if not isinstance(e, dict):
            raise _bad(f"elements[{i}]은(는) 객체다")
        _length(f"elements[{i}].name", cast(dict[str, Any], e).get("name"), _LIMITS["element"])
    # 3.5b: 글자 필드 전부 비밀값 검사 — 아무것도 쓰기 전에
    check_texts(_texts(params), job_secrets(daemon))

    workspace = Workspace.open(root)
    confirmed = screen_index(workspace)
    of = params.get("of")
    if of is not None and (not isinstance(of, str) or of not in confirmed):
        raise _bad(_of_message(of))
    conditions = _conditions(params, frame)
    # 다른 세션 확정 화면 ID와 같은 키 (UX15 검수 1 High): 자동 반영이 켜져 있고 그 화면과 같은
    # 화면일 때만 받는다(반영이 합친다). 다른 화면·판정 못 함·정책 끔은 옛 규칙(다른 키를 쓴다)
    must_match = False
    if key in confirmed and not _key_free(root, session, key):
        from kookabug_daemon.screen_adopt import enabled

        if not enabled(root) or not conditions:
            raise _same_key_refused(key)
        must_match = True
    guard: FrameGuard = daemon.guard
    verdict = guard.effective(frame)
    if conditions and not verdict.clear:
        info = verdict.to_json()
        raise RequestFailed(
            "frame_protected",
            f"보호 중인 정지 화면이라 판정 조건·스크린샷을 만들지 않는다 ({info['hint']})",
            reason=info["reason"],
            message=info["hint"],
        )
    elements = [
        {
            "name": cast(dict[str, Any], e)["name"],
            "kind": cast(dict[str, Any], e).get("kind"),
            "rect": _norm(
                _rect_px(cast(dict[str, Any], e).get("rect"), frame, "element rect"), frame
            ),
        }
        for e in elements_in
    ]
    moves, pending = _split_pending(_moves(params, frame, confirmed), key)

    # 1) 준비 (잠금 밖): crop 확인·OCR·스크린샷은 스테이징 폴더에 만든다 — 느린 판정이 화면 지도
    #    잠금을 쥐지 않게 (B4 승격·CLI가 기다리지 않게)
    session_parts = (SCREENS_DIR, EXPLORED_DIR, session.id)
    folder = plain_path(root, session_parts)
    staging = Path(tempfile.mkdtemp(prefix=".save-", dir=folder))
    try:
        detect, publish = (
            _detect(daemon, call, frame, session, key, conditions, staging)
            if conditions
            else ({}, [])
        )
        shot: dict[str, Any] | None = None
        # 대표 스크린샷: 보호 통과한 프레임이고 이번에 판정 조건을 주었을 때만 (그 조건이 맞는 이
        # 화면의 프레임이다 — 이동·제목만 고치는 저장은 다른 화면의 프레임일 수 있다)
        if verdict.clear and conditions:
            staged_shot = staging / f"{key}.shot.png"
            staged_shot.write_bytes(_shot_png(frame))
            publish.append((staged_shot, (f"{key}.shot.png",)))
            shot = {
                "image": f"{session.rel}/{key}.shot.png",
                "client_size": [frame.width, frame.height],
                "scale": round(min(1.0, SHOT_SIDE / max(frame.width, frame.height)), 4),
            }
        if must_match and not _same_as_staged(daemon, session, key, params, detect, staging, shot):
            raise _same_key_refused(key)
        # 2) 게시 (screens.lock → 세션 잠금): 기존 파일 읽기·합치기·게시만
        with write_lock(root, session):
            parsed = _commit(
                params,
                session,
                key,
                rel,
                detect,
                shot,
                elements,
                moves,
                publish,
                root,
                same_checked=must_match,
            )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    # 3) 잠금 뒤: 같은 화면일 수 있는 후보·확정 화면
    node = f"x:{session.id}/{key}"
    also = identify(daemon, frame, session, exclude=node)["matches"]
    result: dict[str, Any] = {
        "path": rel,
        "key": key,
        "revision": _revision(root.joinpath(*rel.split("/"))),
        "also_matches": [{"node": m["node"], "title": m.get("title")} for m in also],
        "shot": "saved" if shot is not None else "omitted",
    }
    if shot is None and not verdict.clear:
        result["reason"] = verdict.to_json()["reason"]
    if parsed.incomplete:
        result["incomplete"] = True
    if pending:
        session.add_pending(pending)
    return result


def _of_message(of: object) -> str:
    """`of` 오류 (UX7 F): 고칠 방법을 쓴다."""
    return (
        f"of {of!r}은(는) 확정 화면 ID가 아니다 — 이 세션 후보면 그 키를 key로(같은 키로 "
        "다시 저장해 고친다), 확정 화면이면 kb_screen_list의 id를 쓴다. 같은 화면 표시가 아니면 "
        "of를 뺀다"
    )


def _of_key(screen_id: str) -> str | None:
    """확정 화면에서 나가는 이동을 담을 후보 키 (`of` 카드). 규칙에 맞게 못 만들면 None."""
    import re

    base = re.sub(r"[^a-z0-9_]+", "_", screen_id.casefold()).strip("_")
    key = f"of_{base}"[:64]
    return key if is_screen_key(key) else None


def add_moves(
    daemon: Any,
    session: ExploreSession,
    source: tuple[str, str],
    moves: Sequence[Mapping[str, Any]],
    *,
    fresh: list[bool] | None = None,
) -> str | None:
    """출발 화면 카드에 이동을 더한다 (UX7 C 자동 기록). 출발이 이 세션 후보면 그 카드, 확정
    화면이면 그 화면을 가리키는 `of` 후보 카드(`of_<id>`). 쓴 카드 키, 쓸 수 없으면(후보가
    없어졌거나 형식이 맞지 않음) None. 글자는 3.5b 검사를 지난다. `fresh`를 주면 이동마다 새로
    더했는지(같은 via·to가 없었는지)를 채운다."""
    root: Path = daemon.root
    state, name = source
    of: str | None = None
    if state == "explored":
        key: str | None = name
    else:
        key, of = _of_key(name), name
    if key is None:
        return None
    shaped: list[dict[str, Any]] = []
    for m in moves:
        entry: dict[str, Any] = {
            "via": dict(cast(Mapping[str, Any], m["via"])),
            "to": m.get("to"),
            "status": m.get("status", "tried"),
        }
        if m.get("note") is not None:
            entry["note"] = m["note"]  # 이동 속성 보존 (UX7 검수 1 Mid 4)
        shaped.append(entry)
    texts: list[tuple[str, str]] = []
    for i, m in enumerate(shaped):
        if isinstance(m["to"], str):
            texts.append((f"moves[{i}].to", m["to"]))
        if isinstance(m["via"].get("key"), str):
            texts.append((f"moves[{i}].via.key", m["via"]["key"]))
        if isinstance(m.get("note"), str):
            texts.append((f"moves[{i}].note", m["note"]))
    check_texts(texts, job_secrets(daemon))
    rel = f"{session.rel}/{key}{SUFFIX}"
    session_parts = (SCREENS_DIR, EXPLORED_DIR, session.id)
    from kookabug_core.screen_promote import PromoteError, ensure_clear

    with write_lock(root, session):
        try:
            ensure_clear(root)
        except PromoteError:
            return None
        folder = plain_path(root, session_parts)
        path = plain_path(root, (*session_parts, f"{key}{SUFFIX}"), within=folder)
        if path.is_file():
            try:
                loaded = loads_strict(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                return None
            doc = dict(cast(dict[str, Any], loaded)) if isinstance(loaded, dict) else {}
        elif of is None:
            return None  # 출발 후보 카드가 없어졌다
        else:
            if of not in screen_index(Workspace.open(root)):
                return None
            doc = {
                "format": "kookabug.screen/1",
                "of": of,
                "origin": {
                    "kind": "explored",
                    "session": session.id,
                    "agent": session.agent_id,
                    "at": _stamp(),
                },
            }
        old_moves = cast(list[Any], doc.get("moves") or [])
        added = [
            not any(
                isinstance(o, dict)
                and cast(dict[str, Any], o).get("via") == m["via"]
                and cast(dict[str, Any], o).get("to") == m["to"]
                for o in old_moves
            )
            for m in shaped
        ]
        doc["moves"] = _merge_moves(old_moves, shaped)
        _collapse(doc)
        try:
            parse_screen(doc, rel)
        except ScreenFileError:
            return None
        try:
            write_atomic(path, json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
        except DocumentError:
            return None
    daemon.explore.changed()
    if fresh is not None:
        fresh[:] = added
    return key


def _take_move(
    daemon: Any,
    session: ExploreSession,
    card: str,
    expected: Mapping[str, Any],
    *,
    remove: bool,
    target: str | None = None,
) -> str:
    """이 세션 카드에서 자동 기록한 이동이 기록 그대로인지 본다 (UX12 검수 1 High 3). 같은 via·to
    이동이 없으면 `missing`, 있는데 내용(note·status 등)이 기록과 다르면 `changed`(사람이 고침 —
    빼지 않는다), 같으면 `same`이고 `remove`면 그 쓰기 잠금 안에서 뺀다. 읽기·쓰기 실패는
    `failed`(다시 할 수 있다).

    `target`(옮겨 간 카드 키)을 주면 빼기 전에 같은 잠금 안에서 그 카드(승격됐으면 승격된 확정
    화면)에 같은 이동이 아직 있는지 본다 — 없으면(버려짐·고쳐짐) `target_gone`이고 빼지 않는다
    (검수 2 High 2: 원본과 사본이 함께 사라지지 않게)."""
    root: Path = daemon.root
    session_parts = (SCREENS_DIR, EXPLORED_DIR, session.id)
    rel = f"{session.rel}/{card}{SUFFIX}"
    from kookabug_core.screen_promote import PromoteError, ensure_clear

    with write_lock(root, session):
        try:
            ensure_clear(root)
        except PromoteError:
            return "failed"
        if target is not None and not _target_has(root, session, target, expected):
            return "target_gone"
        folder = plain_path(root, session_parts)
        path = plain_path(root, (*session_parts, f"{card}{SUFFIX}"), within=folder)
        if not path.is_file():
            return "missing"
        try:
            loaded = loads_strict(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return "failed"
        if not isinstance(loaded, dict):
            return "failed"
        doc = dict(cast(dict[str, Any], loaded))
        moves = [m for m in cast(list[Any], doc.get("moves") or []) if isinstance(m, dict)]
        index = next(
            (
                i
                for i, m in enumerate(moves)
                if cast(dict[str, Any], m).get("via") == expected.get("via")
                and cast(dict[str, Any], m).get("to") == expected.get("to")
            ),
            None,
        )
        if index is None:
            return "missing"
        if moves[index] != dict(expected):
            return "changed"
        if not remove:
            return "same"
        del moves[index]
        if moves:
            doc["moves"] = moves
        else:
            doc.pop("moves", None)
        try:
            parse_screen(doc, rel)
            write_atomic(path, json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
        except ScreenFileError, DocumentError:
            return "failed"
    daemon.explore.changed()
    return "same"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        loaded = loads_strict(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return cast(dict[str, Any], loaded) if isinstance(loaded, dict) else None


def _target_has(root: Path, session: ExploreSession, target: str, move: Mapping[str, Any]) -> bool:
    """옮겨 간 카드 `target`에 그 이동이 그대로 있는가 (`write_lock` 안에서 부른다). 후보 카드가
    있으면 그 카드에서 이동 전체가 같아야 한다. 후보가 승격됐으면(`explore.json` `promoted`) 승격된
    확정 화면에서 via·status가 같고 `to`가 같거나 승격된 ID인 이동. 둘 다 없으면 False."""
    folder = plain_path(root, (SCREENS_DIR, EXPLORED_DIR, session.id))
    doc = _read_json(folder / f"{target}{SUFFIX}")
    if doc is not None:
        return any(m == dict(move) for m in cast(list[Any], doc.get("moves") or []))
    record = _read_json(folder / EXPLORE_FILE) or {}
    promoted = record.get("promoted")
    if not isinstance(promoted, dict):
        return False
    mapping = {str(k): str(v) for k, v in cast(dict[str, Any], promoted).items()}
    screen_id = mapping.get(target)
    paths = [] if screen_id is None else screen_index(Workspace.open(root)).get(screen_id, [])
    if len(paths) != 1:
        return False
    confirmed = _read_json(root.joinpath(*paths[0].split("/")))
    if confirmed is None:
        return False
    to = move.get("to")
    wanted = {to, mapping.get(str(to))} - {None}
    return any(
        isinstance(m, dict)
        and cast(dict[str, Any], m).get("via") == move.get("via")
        and cast(dict[str, Any], m).get("status") == move.get("status")
        and cast(dict[str, Any], m).get("to") in wanted
        for m in cast(list[Any], confirmed.get("moves") or [])
    )


def _screen_of(
    workspace: Workspace, session: ExploreSession, ref: tuple[str, str]
) -> ScreenDef | None:
    """(state, 이름) → 화면 카드 (이 세션 후보 또는 확정 화면). 못 읽으면 None."""
    state, name = ref
    if state == "explored":
        rel = f"{session.rel}/{name}{SUFFIX}"
    else:
        paths = screen_index(workspace).get(name, [])
        if len(paths) != 1:
            return None
        rel = paths[0]
    path = workspace.resolve(rel)
    if path is None:
        return None
    try:
        return read_screen_file(path, rel)
    except ScreenFileError:
        return None


def _relocated(rec: RecordedMove, removed: bool) -> dict[str, Any]:
    assert rec.target is not None
    return {"from": rec.origin[1], "to": rec.move.get("to"), "now_from": rec.target,
            "removed": removed}  # fmt: skip


def relocate(
    daemon: Any, session: ExploreSession, key: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """잘못 남은 이동 옮기기 (UX12 1a): 방금 저장한 후보 `key`가 판정 조건이 있고, 최근 자동 기록
    이동의 출발 화면보다 더 구체적(팝업 먼저, 조건 많은 것 — `specificity`)이며, 그 이동의 입력
    직전 프레임에서 맞으면, 그 입력은 이 화면 위에서 한 것이다. (옮긴 것, 남긴 것).

    검수 1 High 3: 출발 카드의 이동이 자동 기록 그대로일 때만 옮긴다 — 사람이 고쳤거나 지웠으면
    손대지 않고 "남긴 것"(`changed`·`missing`)으로 알린다. 순서는 새 카드에 더하기 → 출발 카드에서
    빼기(같은 쓰기 잠금 안에서 출발 이동이 그대로이고 옮겨 간 카드에 그 이동이 있는지 다시 확인).
    빼기가 실패하면 기록을 남겨 다음 저장 때 빼기만 다시 한다 — 그때 옮겨 간 카드가 버려졌거나
    이동이 고쳐졌으면 출발 이동을 남기고 `target_gone`으로 알린다(검수 2 High 2). 출발 카드에
    원래 같은 이동이 있었으면 빼지 않는다."""
    from kookabug_platform.screens import evaluate_screen
    from kookabug_platform.vision import FrameMeta, Vision

    records = session.recorded_moves()
    if not records:
        return [], []
    out: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    # 지난번에 새 카드에 더했지만 빼지 못한 것: 빼기만 다시 — 옮겨 간 카드에 그 이동이 아직
    # 있을 때만 (검수 2 High 2: 그 카드가 버려졌거나 이동이 고쳐졌으면 출발 이동을 남긴다)
    for rec in [r for r in records if r.target is not None]:
        state = _take_move(daemon, session, rec.card, rec.move, remove=True, target=rec.target)
        if state == "failed":
            continue
        session.forget_move(rec)
        if state == "target_gone":
            kept.append(_kept(rec, state))
        else:
            out.append(_relocated(rec, state == "same"))
    records = [r for r in records if r.target is None]
    workspace = Workspace.open(daemon.root)
    card = _screen_of(workspace, session, ("explored", key))
    if card is None or card.of is not None or not card.detect():
        return out, kept
    mine = specificity({"kind": card.kind, "conditions": len(card.detect())})
    load = _loader(daemon.root)
    reader: Any = None
    for rec in records:
        if rec.origin == ("explored", key) or rec.move.get("to") == key:
            continue
        origin = _screen_of(workspace, session, rec.origin)
        if origin is None:
            continue
        if mine >= specificity({"kind": origin.kind, "conditions": len(origin.detect())}):
            continue  # 출발 화면보다 구체적이지 않다 — 그 화면 위의 입력으로 볼 근거가 없다
        if reader is None:
            reader = _reader(daemon)
        try:
            state = evaluate_screen(
                card,
                load,
                rec.pixels,
                FrameMeta(rec.size, rec.dpi, backend="editor"),
                Vision(),
                ocr=reader,
            ).state
        except Exception:  # target 깨짐·OCR 실패: 옮기지 않는다
            continue
        if state != "matched":
            continue
        if rec.fresh:
            now = _take_move(daemon, session, rec.card, rec.move, remove=False)
            if now == "failed":
                continue  # 다음 저장 때 다시
            if now != "same":
                session.forget_move(rec)
                kept.append(_kept(rec, now))
                continue
        moved = add_moves(daemon, session, ("explored", key), [rec.move])
        if moved is None:
            continue  # 아무것도 바꾸지 않았다 — 다음 저장 때 다시
        rec.target = key
        removed = False
        if rec.fresh:
            now = _take_move(daemon, session, rec.card, rec.move, remove=True, target=key)
            if now == "failed":
                continue  # 새 카드에는 더했다 — 빼기만 다음 저장 때 다시
            if now == "target_gone":
                session.forget_move(rec)
                kept.append(_kept(rec, now))
                continue
            removed = now == "same"
        session.forget_move(rec)
        out.append(_relocated(rec, removed))
    return out, kept


def retarget(daemon: Any, session: ExploreSession, key: str, frame_id: str) -> list[dict[str, Any]]:
    """도착 고치기 (UX15 E): 방금 `frame_id` 정지 화면으로 저장한 후보 `key`가, 그 정지 화면에
    도착한 최근 자동 기록 이동의 도착 화면보다 더 구체적이면 그 이동의 도착을 `key`로 고친다.
    도착할 때 이 화면 카드가 아직 없어 덜 구체적인 화면(로그인 전 타이틀 등)으로 잡힌 것이다
    (실측: 로그인 팝업 [확인] → 로그인된 타이틀이 타이틀로 남음). 카드의 이동이 기록 그대로일
    때만 고친다(사람이 고친 이동은 그대로)."""
    workspace = Workspace.open(daemon.root)
    card = _screen_of(workspace, session, ("explored", key))
    if card is None or card.of is not None or not card.detect():
        return []
    mine = specificity({"kind": card.kind, "conditions": len(card.detect())})
    out: list[dict[str, Any]] = []
    for rec in session.recorded_moves():
        old = rec.move.get("to")
        if rec.arrival != frame_id or not isinstance(old, str) or old == key:
            continue
        if rec.origin == ("explored", key):
            continue
        prior = _screen_of(workspace, session, ("explored", old)) or _screen_of(
            workspace, session, ("confirmed", old)
        )
        if prior is None or mine >= specificity(
            {"kind": prior.kind, "conditions": len(prior.detect())}
        ):
            continue  # 옛 도착 카드를 못 읽으면 비교 근거가 없다 (검수 1 Low 3)
        fixed = {**rec.move, "to": key}
        if _swap_move(daemon, session, rec.card, rec.move, fixed):
            rec.move = fixed
            out.append({"from": rec.origin[1], "old": old, "to": key})
    return out


def _swap_move(
    daemon: Any,
    session: ExploreSession,
    card: str,
    expected: Mapping[str, Any],
    fixed: Mapping[str, Any],
) -> bool:
    """카드의 이동 `expected`(그대로일 때만)를 `fixed`로 바꾼다. 같은 이동이 이미 있으면 빼기만."""
    root: Path = daemon.root
    session_parts = (SCREENS_DIR, EXPLORED_DIR, session.id)
    rel = f"{session.rel}/{card}{SUFFIX}"
    from kookabug_core.screen_promote import PromoteError, ensure_clear

    with write_lock(root, session):
        try:
            ensure_clear(root)
        except PromoteError:
            return False
        folder = plain_path(root, session_parts)
        path = plain_path(root, (*session_parts, f"{card}{SUFFIX}"), within=folder)
        doc = _read_json(path)
        if doc is None:
            return False
        moves = [dict(m) for m in cast(list[Any], doc.get("moves") or []) if isinstance(m, dict)]
        index = next((i for i, m in enumerate(moves) if m == dict(expected)), None)
        if index is None:
            return False
        if any(m.get("via") == fixed.get("via") and m.get("to") == fixed.get("to") for m in moves):
            del moves[index]
        else:
            moves[index] = dict(fixed)
        doc["moves"] = moves
        try:
            parse_screen(doc, rel)
            write_atomic(path, json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
        except ScreenFileError, DocumentError:
            return False
    daemon.explore.changed()
    return True


def _kept(rec: RecordedMove, reason: str) -> dict[str, Any]:
    return {"from": rec.origin[1], "to": rec.move.get("to"), "reason": reason}


def _link_ref(root: Path, session: ExploreSession, name: Any, field_name: str) -> tuple[str, str]:
    """`screens.link`의 from·to → (state, 이름). 이 세션 후보 키(카드 파일이 있음)가 먼저, 아니면
    확정 화면 ID. 둘 다 아니면 `invalid_params`."""
    if not isinstance(name, str) or not name:
        raise _bad(f"{field_name}는 이 세션 후보 키 또는 확정 화면 ID다")
    if is_screen_key(name):
        card = plain_path(root, (SCREENS_DIR, EXPLORED_DIR, session.id, f"{name}{SUFFIX}"))
        if card.is_file():
            return "explored", name
    if name in screen_index(Workspace.open(root)):
        return "confirmed", name
    raise _bad(
        f"{field_name} {name!r}은(는) 이 탐색 세션의 후보 키도 확정 화면 ID도 아니다 "
        "(먼저 kb_screen_save로 저장하거나 kb_screen_list의 id를 쓴다)"
    )


def _link_via(value: Any) -> dict[str, Any]:
    """이을 이동의 via (프레임이 없으므로 점은 0~1 비율)."""
    if not isinstance(value, dict):
        raise _bad("via는 {wait: {}}·{key}·{click: {element}}·{click: {point: [x, y] 비율}}다")
    via = cast(dict[str, Any], value)
    if "wait" in via:
        return {"wait": {}}
    if isinstance(via.get("key"), str) and via["key"]:
        return {"key": via["key"]}
    click = via.get("click")
    if isinstance(click, dict):
        item = cast(dict[str, Any], click)
        if isinstance(item.get("element"), str) and item["element"]:
            return {"click": {"element": item["element"]}}
        point = item.get("point")
        if isinstance(point, list) and len(cast(list[Any], point)) == 2:
            x, y = (float(v) for v in cast(list[Any], point))
            if 0 <= x <= 1 and 0 <= y <= 1:
                return {"click": {"point": [round(x, 4), round(y, 4)]}}
            raise _bad("via.click.point는 프레임 비율 [x, y] (0~1)다")
    raise _bad("via는 {wait: {}}·{key}·{click: {element}}·{click: {point: [x, y] 비율}}다")


def link(daemon: Any, session: ExploreSession, params: Mapping[str, Any]) -> dict[str, Any]:
    """`screens.link` (UX11 A3): 프레임 없이 이 세션 지도의 두 화면 사이에 이동 하나를 더한다
    (`add_moves`와 같은 길 — 출발이 확정 화면이면 `of_<id>` 카드, 같은 이동은 합친다)."""
    root: Path = daemon.root
    source = _link_ref(root, session, params.get("from"), "from")
    target = _link_ref(root, session, params.get("to"), "to")
    if source == target:
        raise _bad("from과 to가 같은 화면이다")
    move: dict[str, Any] = {
        "via": _link_via(params.get("via")),
        "to": target[1],
        "status": params.get("status", "tried"),
    }
    if move["status"] not in ("tried", "untried"):
        raise _bad("status는 tried·untried다")
    if params.get("note") is not None:
        move["note"] = _length("note", params["note"], _LIMITS["note"])
    card = add_moves(daemon, session, source, [move])
    if card is None:
        raise RequestFailed(
            "validation_failed",
            f"이동을 '{source[1]}' 카드에 붙이지 못했다 — 요소 이름이 그 카드 elements에 없거나 "
            "키 이름을 모르거나, 화면 지도 정리(승격)가 끝나지 않았다",
            diagnostics=[],
        )
    return {"card": card, "from": source[1], "to": target[1]}


def disconnected(root: Path, session_id: str, first: str | None) -> list[dict[str, Any]]:
    """끊긴 화면 (UX11 A4): 이 세션 후보(of 카드 제외) 중 처음 저장한 것(`first`) 말고 들어오는
    이동이 없는 것 (키 순). 들어오는 이동은 이 세션 카드(of 카드 포함)의 `to`로 센다."""
    workspace = Workspace.open(root)
    mine = [
        c
        for c in explored_candidates(workspace)
        if c.session == session_id and c.placement == "session" and c.screen is not None
    ]
    incoming = {m.to for c in mine if c.screen is not None for m in c.screen.moves if m.to}
    return [
        {"key": c.key, "title": c.screen.title}
        for c in mine
        if c.screen is not None and c.screen.of is None and c.key != first and c.key not in incoming
    ]


def _commit(
    params: Mapping[str, Any],
    session: ExploreSession,
    key: str,
    rel: str,
    detect: Mapping[str, Any],
    shot: Mapping[str, Any] | None,
    elements: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    publish: list[tuple[Path, tuple[str, ...]]],
    root: Path,
    *,
    same_checked: bool = False,
) -> ScreenDef:
    """잠금 안: 기존 카드를 읽어 합치고, 준비한 파일을 게시하고, 카드를 원자 교체한다. 쓰는 경로는
    모두 세션 폴더 실경로 아래이고 경로 조각에 링크·정션이 없어야 한다 (B2b Mid 1). `same_checked`면
    잠금 밖에서 같은 키 확정 화면과 같은 화면임을 확인했다."""
    session_parts = (SCREENS_DIR, EXPLORED_DIR, session.id)
    folder = plain_path(root, session_parts)
    path = plain_path(root, (*session_parts, f"{key}{SUFFIX}"), within=folder)
    # 끝나지 않은 승격 저널이 있으면 쓰지 않는다 (B4 검수 High 1 — 승격·버리기와 같은 확인)
    from kookabug_core.screen_promote import PromoteError, ensure_clear

    try:
        ensure_clear(root)
    except PromoteError as exc:
        raise RequestFailed(exc.code, exc.message, **exc.fields) from exc
    # 잠금 밖 준비 동안 사람이 같은 키를 확정 화면으로 승격했을 수 있다 (CLI·daemon 승격, R4):
    # 잠금 안에서 다시 본다
    confirmed = screen_index(Workspace.open(root))
    if key in confirmed and not same_checked and not _key_free(root, session, key):
        raise _same_key_refused(key)
    of = params.get("of")
    if of is not None and of not in confirmed:
        raise _bad(_of_message(of))
    old: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = loads_strict(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RequestFailed("io_error", f"후보 파일을 읽을 수 없다: {exc}") from exc
        old = cast(dict[str, Any], loaded) if isinstance(loaded, dict) else {}
    doc: dict[str, Any] = dict(old) or {"format": "kookabug.screen/1"}
    doc["format"] = "kookabug.screen/1"
    for name in ("title", "description", "kind", "of"):
        if params.get(name) is not None:
            doc[name] = params[name]
    if "elements" in params:
        doc["elements"] = elements
    if moves:
        doc["moves"] = _merge_moves(cast(list[Any], doc.get("moves") or []), moves)
    if moves or "elements" in params:
        _collapse(doc)
    if detect:
        doc["detect"] = dict(detect)
    if shot is not None:
        doc["shot"] = dict(shot)
    doc["origin"] = {
        "kind": "explored",
        "session": session.id,
        "agent": session.agent_id,
        "at": _stamp(),
    }
    try:
        parsed = parse_screen(doc, rel)
    except ScreenFileError as exc:
        raise _bad(str(exc)) from exc
    for source, parts in publish:
        target = plain_path(root, (*session_parts, *parts), within=folder)
        target.parent.mkdir(parents=True, exist_ok=True)
        # 만든 폴더도 다시 본다 (그 사이 링크로 바뀌지 않았는지)
        target = plain_path(root, (*session_parts, *parts), within=folder)
        os.replace(source, target)
    body = json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8")
    try:
        write_atomic(path, body)
    except DocumentError as exc:
        raise RequestFailed("io_error", str(exc)) from exc
    return parsed


def _detect(
    daemon: Any,
    call: Any,
    frame: EditorFrame,
    session: ExploreSession,
    key: str,
    conditions: Iterable[tuple[str, str, tuple[int, int, int, int], str | None]],
    staging: Path,
) -> tuple[dict[str, Any], list[tuple[Path, tuple[str, ...]]]]:
    """조건 → `detect`. 이미지 조건은 잘라 target으로(같은 프레임에서 찾아야), OCR 조건은 그 영역에
    글자가 있어야 한다. 쓸 파일은 `staging`에 두고 (원본, 세션 폴더 기준 게시 경로 조각)으로
    돌려준다."""
    from kookabug_daemon.methods.target import (
        _guard_crop,  # pyright: ignore[reportPrivateUsage]
    )
    from kookabug_platform.frames import encode_png
    from kookabug_platform.screens import normalize_text
    from kookabug_platform.vision import Vision, load_target_file

    detect: dict[str, list[dict[str, Any]]] = {}
    publish: list[tuple[Path, tuple[str, ...]]] = []
    reader = None
    for n, (group, kind, box, text) in enumerate(conditions, start=1):
        x, y, w, h = box
        if kind == "image":
            _guard_crop(call, frame, list(box))
            crop = frame.pixels[y : y + h, x : x + w].copy()
            png = staging / f"{n}.png"
            spec = staging / f"{n}.target.json"
            png.write_bytes(encode_png(crop))
            spec.write_text(
                json.dumps({"format": "kookabug.target/0", "image": f"{n}.png"}), encoding="utf-8"
            )
            found = Vision().find(frame.pixels, frame.meta(), load_target_file(spec))
            if not found.found:
                raise RequestFailed(
                    "detect_not_matching",
                    f"이미지 조건 {n}({list(box)})을(를) 같은 정지 화면에서 찾지 못했다",
                )
            publish += [
                (png, ("targets", key, png.name)),
                (spec, ("targets", key, spec.name)),
            ]
            item: dict[str, Any] = {"$target": f"{session.rel}/targets/{key}/{n}.target.json"}
        else:
            assert text is not None
            if reader is None:
                reader = _reader(daemon)
            read = reader.read(frame.pixels, region=box).text
            if normalize_text(text) not in normalize_text(read):
                raise RequestFailed(
                    "detect_not_matching",
                    f"OCR 조건 {n}의 글자를 그 영역({list(box)})에서 읽지 못했다",
                )
            item = {"ocr": {"rect": _norm(box, frame), "text": text}}
        detect.setdefault(group, []).append(item)
    return detect, publish


def _shot_png(frame: EditorFrame) -> bytes:
    import cv2
    import numpy as np

    from kookabug_platform.frames import encode_png

    side = max(frame.width, frame.height)
    pixels = frame.pixels
    if side > SHOT_SIDE:
        scale = SHOT_SIDE / side
        size = (max(1, round(frame.width * scale)), max(1, round(frame.height * scale)))
        pixels = np.asarray(cv2.resize(pixels, size, interpolation=cv2.INTER_AREA), dtype=np.uint8)
    return encode_png(pixels)


def _revision(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _stamp() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
