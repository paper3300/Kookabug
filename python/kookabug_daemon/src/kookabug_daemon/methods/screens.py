"""`screens.list`·`screens.get` (M5 계획 3.3·3.5 H4): 화면 지도(`screens/**/*.screen.json`) 조회.

화면 지도는 screens 툴셋 도구(`kb_screen_list`·`kb_screen_get`)로만 판정한다. 에이전트 연결은
`workspace.tree`·`workspace.read`(kb_project_info로 판정)에서 `screens/`를 보지 못한다 —
screens를 막은 정책을 그 길로 돌아가지 않게. `screens/_explored/`(사람 확인 전 탐색 결과)도 목록에
넣는다(`explored: true`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from kookabug_core.canonical import loads_strict
from kookabug_core.screens import EXPLORED_DIR, SCREENS_DIR, SUFFIX, ScreenFileError, parse_screen
from kookabug_core.workspace import Workspace
from kookabug_daemon.documents import resolve_path
from kookabug_daemon.frames import EditorFrame
from kookabug_daemon.methods import Call, MethodSpec
from kookabug_daemon.protocol import InvalidParams, RequestFailed
from kookabug_daemon.targets import require_platform
from kookabug_daemon.watch import walk

__all__ = ["METHODS", "evaluator_of", "in_screens", "shot_diff"]

log = logging.getLogger(__name__)


def in_screens(rel: str) -> bool:
    """워크스페이스 기준 경로가 `screens/` 폴더이거나 그 아래인가 (대소문자 무시)."""
    first = rel.replace("\\", "/").strip("/").split("/", 1)[0]
    return first.casefold() == SCREENS_DIR


def _under(call: Call) -> str:
    under = call.params.get("under")
    if under is None:
        return SCREENS_DIR
    text = str(under).replace("\\", "/").strip("/")
    if not text:
        return SCREENS_DIR
    if not in_screens(text):
        text = f"{SCREENS_DIR}/{text}"
    return resolve_path(call.daemon.root, text).rel


def _entry(root: Path, rel: str) -> dict[str, Any]:
    parts = rel.split("/")
    entry: dict[str, Any] = {"path": rel, "id": parts[-1][: -len(SUFFIX)]}
    if len(parts) > 2 and parts[1] == EXPLORED_DIR:
        entry["explored"] = True
    try:
        data = loads_strict((root / rel).read_text(encoding="utf-8"))
        screen = parse_screen(data, rel)
    except (OSError, UnicodeDecodeError, ValueError, ScreenFileError) as exc:
        entry["problem"] = str(exc)
        return entry
    if screen.title is not None:
        entry["title"] = screen.title
    return entry


def _list(call: Call) -> dict[str, Any]:
    root = call.daemon.root
    under = _under(call).casefold().rstrip("/") + "/"
    screens = [
        _entry(root, item.rel)
        for item in walk(root)
        if not item.is_dir
        and in_screens(item.rel)
        and item.rel.casefold().endswith(SUFFIX)
        and item.rel.casefold().startswith(under)
    ]
    screens.sort(key=lambda e: e["path"])
    return {"screens": screens}


def _path_arg(call: Call) -> str:
    return resolve_path(call.daemon.root, str(call.params["path"])).rel


def _get(call: Call) -> dict[str, Any]:
    given = str(call.params["path"])
    where = resolve_path(call.daemon.root, given)
    if not (in_screens(where.given) and in_screens(where.rel) and where.rel.endswith(SUFFIX)):
        raise InvalidParams(f"'{given}'은(는) screens/ 아래 화면 지도 파일이 아니다", path=given)
    try:
        text = where.path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RequestFailed("not_found", f"'{given}'이(가) 없다", path=given) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise RequestFailed("io_error", str(exc), message=str(exc)) from exc
    result: dict[str, Any] = {"path": where.rel}
    try:
        value = loads_strict(text)
    except ValueError as exc:
        result["problem"] = str(exc)
        return result
    result["value"] = value
    try:
        parse_screen(value, where.rel)
    except ScreenFileError as exc:
        result["problem"] = str(exc)
    return result


async def _list_handler(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(_list, call)


async def _get_handler(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(_get, call)


def _list_arg(call: Call) -> str:
    return _under(call)


# ---------------------------------------------------------------- M7 저장·식별 (3.5·3.6)


def _frame(call: Call) -> EditorFrame:
    from kookabug_daemon.methods.target import (
        _agent_frame,  # pyright: ignore[reportPrivateUsage]
    )

    return _agent_frame(call, str(call.params["frame_id"]))


def _save(call: Call) -> dict[str, Any]:
    from kookabug_daemon.screen_adopt import adopt_session
    from kookabug_daemon.screen_save import add_moves, relocate, retarget, save

    if call.principal.kind != "agent":
        raise RequestFailed("agent_only", "화면 지도 저장은 에이전트 탐색 세션만 한다")
    session = call.daemon.explore.require(call.connection)
    key = str(call.params.get("key", ""))
    card = call.daemon.root / session.rel / f"{key}{SUFFIX}"
    existed = card.is_file()
    waiting = session.take_pending()  # 이 저장 전에 쌓인 대기 이동 (이 저장이 만든 것은 다음 몫)
    try:
        result = save(call, _frame(call), session)
    except BaseException:
        session.add_pending(waiting)
        raise
    # UX7 C: 새 후보를 저장했다 — 대기 이동의 도착 화면이다 (출발 카드에 tried로). 붙이지 못한
    # 이동은 버리지 않고(도착은 이 키로 정해 둔 채) 남기고 오류로 알린다 (검수 1 Mid 4)
    failed: list[tuple[tuple[str, str], dict[str, Any]]] = []
    later: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for source, move in waiting:
        to = move.get("to")
        if to is None and existed:
            later.append((source, move))  # 아직 도착 화면이 정해지지 않았다
            continue
        target = key if to is None else str(to)
        if source == ("explored", target):
            continue
        fixed = {**move, "to": target, "status": "tried"}
        try:
            card = add_moves(call.daemon, session, source, [fixed])
        except RequestFailed:
            card = None
        if card is None:
            failed.append((source, fixed))
    session.add_pending([*later, *failed])
    # UX15 E: 이 정지 화면에 도착한 최근 이동이 덜 구체적인 화면으로 잡혀 있으면 도착을 고친다
    try:
        retargeted = retarget(call.daemon, session, key, str(call.params["frame_id"]))
    except RequestFailed:
        retargeted = []
    if retargeted:
        result["retargeted"] = retargeted
    # UX12 1a: 이 화면(팝업 등)이 더 구체적이고 최근 이동의 입력 직전 프레임에서 맞으면, 그 입력은
    # 이 화면 위에서 한 것이다 — 배경 카드에 잘못 남은 이동을 이 카드로 옮긴다
    try:
        relocated, kept = relocate(call.daemon, session, key)
    except RequestFailed:
        relocated, kept = [], []
    if relocated:
        result["relocated"] = relocated
    if kept:
        result["relocate_kept"] = kept  # 사람이 고친(지운) 이동은 옮기지 않았다
    session.move_to(("explored", key))
    if session.first is None and call.params.get("of") is None:
        session.first = key  # 출발 화면 (UX11 A4 — 끊긴 화면 목록에서 뺀다)
    # UX15 A2: 저장하면 바로 확정 지도에 반영 (실패해도 저장은 성공 — 후보는 확인 전에 남는다)
    try:
        adopted = adopt_session(call.daemon, session.id, force=True)
    except Exception:
        log.exception("화면 자동 반영 실패 (저장은 됐다)")
        adopted = []
    if adopted:
        result["adopted"] = adopted
    _note_job_screen(call, session, key, result)
    call.daemon.explore.changed()
    if failed:
        sources = ", ".join(sorted({s[1] for s, _ in failed}))
        raise RequestFailed(
            "validation_failed",
            f"후보 '{key}'는 저장했지만 대기 이동 {len(failed)}개를 출발 카드({sources})에 붙이지 "
            "못했다 — 대기 이동은 남겼다(다음 저장 때 다시 붙인다). 출발 카드가 없어졌거나 이동 "
            "형식(요소 이름 등)이 그 카드에 맞지 않는다",
            diagnostics=[],
        )
    return result


def _note_job_screen(call: Call, session: Any, key: str, result: Mapping[str, Any]) -> None:
    """작업 연결이면 마지막 저장 화면을 작업 상태에 둔다 (UX7 E 보고함 머리). 스크린샷은 보호
    통과로 저장됐을 때만 경로를 둔다."""
    job = call.principal.job
    if job is None:
        return
    title = call.params.get("title")
    shot = f"{session.rel}/{key}.shot.png" if result.get("shot") == "saved" else None
    if shot is None:
        # 이번에 스크린샷을 만들지 않았어도 앞서 저장한 대표 스크린샷이 있으면 그것
        existing = call.daemon.root / session.rel / f"{key}.shot.png"
        shot = f"{session.rel}/{key}.shot.png" if existing.is_file() else None
    call.daemon.jobs.set_last_screen(
        job, {"key": key, "title": title if isinstance(title, str) else None, "shot": shot}
    )


def _identify(call: Call) -> dict[str, Any]:
    from kookabug_daemon.screen_save import identify

    session = call.daemon.explore.get(call.connection)
    found = identify(call.daemon, _frame(call), session)
    if session is not None and found["matches"]:
        # UX7 C: 지금 화면 (다음 kb_explore_step 이동의 출발점) — 가장 구체적인 화면 (UX11 A2)
        first = found["matches"][0]
        state = "confirmed" if first["state"] == "confirmed" else "explored"
        session.move_to((state, str(first.get("id") or first.get("key"))))
    return found


def _link(call: Call) -> dict[str, Any]:
    """`screens.link` (UX11 A3): 프레임 없이 이 탐색 세션 지도의 두 화면 사이에 이동을 더한다."""
    from kookabug_daemon.screen_save import link

    if call.principal.kind != "agent":
        raise RequestFailed("agent_only", "화면 지도 잇기는 에이전트 탐색 세션만 한다")
    # 끝낸 직후에도 (kb_explore_end가 알려 준 끊긴 화면을 잇게) 이 연결의 마지막 세션에 잇는다
    from kookabug_daemon.screen_adopt import adopt_session
    from kookabug_daemon.screen_save import disconnected

    session = call.daemon.explore.linkable(call.connection)
    result = link(call.daemon, session, call.params)
    try:
        adopt_session(call.daemon, session.id, force=True)  # UX15 A2: 이은 이동도 지도에 바로
    except Exception:
        log.exception("화면 자동 반영 실패 (잇기는 됐다)")
    call.daemon.explore.changed()
    result["disconnected"] = disconnected(call.daemon.root, session.id, session.first)
    return result


async def _save_handler(call: Call) -> dict[str, Any]:
    require_platform()
    return await asyncio.to_thread(_save, call)


async def _identify_handler(call: Call) -> dict[str, Any]:
    require_platform()
    return await asyncio.to_thread(_identify, call)


# ------------------------------------------------------- M7 B4 지도·확인·승격·버리기 (3.3·3.7)

THUMB_SIDE: Final = 320
"""썸네일 긴 변 (사람 화면 카드)."""


def _thumb(call: Call) -> Any:
    """대표 스크린샷 경로 → 편집기 캐시의 썸네일 이름 (사람 연결만, C8). 에이전트는 None."""
    if call.principal.kind == "agent":
        return None
    root: Path = call.daemon.root
    cache = call.daemon.image_cache

    def make(rel: str) -> str | None:
        import hashlib

        try:
            path = resolve_path(root, rel).path
            stat = path.stat()
        except RequestFailed, InvalidParams, OSError:
            return None
        stamp = f"{rel}|{stat.st_size}|{stat.st_mtime_ns}".encode()
        name = f"map_{hashlib.sha256(stamp).hexdigest()[:24]}.png"
        if cache.path_of(name).is_file():
            return name
        try:
            cache.put(name, _shrink(path.read_bytes()))
        except Exception:  # 깨진 PNG·캐시 쓰기 실패: 썸네일 없이
            return None
        return name

    return make


def _shrink(data: bytes) -> bytes:
    import cv2
    import numpy as np

    from kookabug_platform.frames import encode_png

    pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("PNG가 아니다")
    height, width = pixels.shape[:2]
    side = max(width, height)
    if side > THUMB_SIDE:
        scale = THUMB_SIDE / side
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    return encode_png(np.asarray(pixels, dtype=np.uint8))


def _map(call: Call) -> dict[str, Any]:
    from kookabug_core.screen_map import build_map
    from kookabug_daemon.screen_adopt import adopt_backlog

    root = call.daemon.root
    # UX15 A3: 정책이 켜진 워크스페이스의 아직 반영 안 된 후보(옛 세션 포함)를 세션 순서대로 반영
    try:
        adopt_backlog(call.daemon)
    except Exception:  # 반영 실패가 지도 보기를 막지 않는다
        log.exception("화면 자동 반영(쌓인 후보) 실패")
    sessions = call.daemon.explore.listing(Workspace.open(root))
    return build_map(root, sessions=sessions, thumb=_thumb(call))


def _request(call: Call) -> Any:
    from kookabug_core.screen_promote import PromoteRequest

    p = call.params
    return PromoteRequest(
        session=str(p["session"]),
        key=str(p["key"]),
        mode=p.get("mode", "new"),
        id=p.get("id"),
        title=p.get("title"),
        description=p.get("description"),
        folder=p.get("folder"),
        replace_shot=bool(p.get("replace_shot", False)),
        replace_detect=bool(p.get("replace_detect", False)),
        base_revisions=dict(p.get("base_revisions") or {}),
    )


def _failed(exc: Any) -> RequestFailed:
    return RequestFailed(exc.code, exc.message, **exc.fields)


def _check(call: Call) -> dict[str, Any]:
    from kookabug_core.screen_promote import PromoteError, check

    try:
        result = check(call.daemon.root, _request(call))
    except PromoteError as exc:
        raise _failed(exc) from exc
    if result["ok"]:
        _check_images(call, result)
        same = _same_screens(call, str(call.params["session"]), str(call.params["key"]))
        if same:
            result["same"] = same
    return result


def _evaluator(call: Call) -> Any:
    return evaluator_of(call.daemon)


def evaluator_of(daemon: Any) -> Any:
    """(화면, 대표 스크린샷 경로, 기록 크기) → 판정 상태(못 하면 None). 플랫폼이 없으면 예외."""
    from kookabug_core.screens import ScreenDef
    from kookabug_daemon.screen_save import _loader, _reader  # pyright: ignore[reportPrivateUsage]

    root: Path = daemon.root
    load, reader = _loader(root), _reader(daemon)

    def evaluate(screen: ScreenDef, shot_rel: str, size: tuple[int, int]) -> str | None:
        from kookabug_platform.screens import evaluate_screen
        from kookabug_platform.vision import FrameMeta, Vision

        try:
            pixels = _restore(resolve_path(root, shot_rel).path.read_bytes(), size)
            meta = FrameMeta(size, 96, backend="editor")
            return evaluate_screen(screen, load, pixels, meta, Vision(), ocr=reader).state
        except Exception:
            return None

    return evaluate


SAME_SIDE: Final = 160
"""같은 화면 제안의 대표 스크린샷 비교 폭 (축소 이미지)."""
SAME_DIFF: Final = 0.005
"""축소 이미지에서 다른 픽셀 비율이 이 이하일 때만 같은 화면 제안 (UX12 검수 1 High 1 — 같은 틀의
다른 팝업은 제목·본문 글자만큼 다르다. 예제 로그인 실패·점검 안내 ≈ 2%)."""
SAME_DELTA: Final = 24


def shot_diff(root: Path, a: str, b: str) -> float | None:
    return _shot_diff(root, a, b)


def _shot_diff(root: Path, a: str, b: str) -> float | None:
    """두 대표 스크린샷의 다른 픽셀 비율 (같은 비율로 `SAME_SIDE` 폭 축소). 못 읽으면 None."""
    import cv2
    import numpy as np

    pics: list[Any] = []
    for rel in (a, b):
        try:
            data = resolve_path(root, rel).path.read_bytes()
        except RequestFailed, InvalidParams, OSError:
            return None
        pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if pixels is None:
            return None
        pics.append(pixels)
    first, second = pics
    if first.shape[1] * second.shape[0] != second.shape[1] * first.shape[0]:
        return None  # 가로세로 비율이 다르면 같은 화면으로 보지 않는다
    height = max(1, round(SAME_SIDE * first.shape[0] / first.shape[1]))
    x, y = (
        np.asarray(cv2.resize(p, (SAME_SIDE, height), interpolation=cv2.INTER_AREA), np.int16)
        for p in pics
    )
    return float(np.mean(np.abs(x - y).max(axis=-1) > SAME_DELTA))


def _same_screens(call: Call, session: str, key: str) -> list[dict[str, Any]]:
    """같은 화면 **제안** (UX12 1b, 검수 1 High 1): 끝난 다른 탐색 세션의 후보 중 같은 `kind`이고,
    서로의 대표 스크린샷에서 판정 조건이 맞고, 대표 스크린샷 축소 이미지 차이가 `SAME_DIFF` 이하인
    것. 판정 조건 상호 일치만으로는 같은 틀의 다른 팝업을 가르지 못한다 — 근거가 부족하면 넣지
    않는다. 안내만 한다(검수 2 결정) — 합치기는 사람이 지도에서 기존 합치기로. 세션·키 순. 플랫폼이
    없으면 빈 목록."""
    from kookabug_core.screens import explored_candidates

    root: Path = call.daemon.root
    found = explored_candidates(Workspace.open(root))
    mine = next(
        (c.screen for c in found if c.session == session and c.key == key and c.screen), None
    )
    if mine is None or mine.of is not None or not mine.detect() or mine.shot is None:
        return []
    live = set(call.daemon.explore.live_ids())
    others = [
        c
        for c in found
        if c.placement == "session"
        and c.session is not None
        and c.session != session
        and c.session not in live
        and c.screen is not None
        and c.screen.of is None
        and c.screen.kind == mine.kind
        and c.screen.detect()
        and c.screen.shot is not None
    ]
    if not others:
        return []
    try:
        evaluate = _evaluator(call)
    except Exception:  # 플랫폼 없음: 찾지 않는다
        return []
    out: list[dict[str, Any]] = []
    for c in others:
        assert c.screen is not None and c.screen.shot is not None and c.session is not None
        diff = _shot_diff(root, mine.shot.image, c.screen.shot.image)
        if diff is None or diff > SAME_DIFF:
            continue
        if evaluate(c.screen, mine.shot.image, mine.shot.client_size) != "matched":
            continue
        if evaluate(mine, c.screen.shot.image, c.screen.shot.client_size) != "matched":
            continue
        out.append({"session": c.session, "key": c.key, "title": c.screen.title})
    return out


def _check_images(call: Call, result: dict[str, Any]) -> None:
    """후보 판정 조건을 그 대표 스크린샷(기록 크기로 되돌림)에서 평가 — 맞아야 한다. 스크린샷 있는
    확정 화면에서도 평가해 맞으면 경고 (같은 화면일 수 있다)."""
    from kookabug_core.screens import ScreenFileError, read_screen_file, screen_index

    root: Path = call.daemon.root
    session, key = str(call.params["session"]), str(call.params["key"])
    rel = f"{SCREENS_DIR}/{EXPLORED_DIR}/{session}/{key}{SUFFIX}"
    try:
        candidate = read_screen_file(resolve_path(root, rel).path, rel)
    except ScreenFileError, RequestFailed, InvalidParams:
        return
    if not candidate.detect():
        result["shot"] = "none"
        return
    try:
        evaluate = _evaluator(call)
    except Exception as exc:  # 플랫폼 없음: 이미지 확인 없이
        result["warnings"].append(
            f"판정 조건을 스크린샷에서 확인하지 못했다 ({type(exc).__name__})"
        )
        return

    if candidate.shot is None:
        result["shot"] = "none"
        result["warnings"].append("대표 스크린샷이 없어 판정 조건을 확인하지 못했다")
    else:
        state = evaluate(candidate, candidate.shot.image, candidate.shot.client_size)
        result["shot"] = state or "unknown"
        if state == "not_matched":
            result["ok"] = False
            result["problems"].append("후보 판정 조건이 자기 대표 스크린샷에서 맞지 않는다")
        elif state != "matched":
            result["warnings"].append("후보 판정 조건을 자기 대표 스크린샷에서 확인하지 못했다")
    for sid, paths in sorted(screen_index(Workspace.open(root)).items()):
        if len(paths) != 1:
            continue
        try:
            other = read_screen_file(resolve_path(root, paths[0]).path, paths[0])
        except ScreenFileError, RequestFailed, InvalidParams:
            continue
        if other.shot is None or (sid == result.get("id") and call.params.get("mode") == "merge"):
            continue
        if evaluate(candidate, other.shot.image, other.shot.client_size) == "matched":
            result["warnings"].append(f"후보 판정 조건이 확정 화면 '{sid}'의 스크린샷에서도 맞는다")


def _restore(data: bytes, size: tuple[int, int]) -> Any:
    import cv2
    import numpy as np

    pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("PNG가 아니다")
    if (pixels.shape[1], pixels.shape[0]) != size:
        pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_LINEAR)
    return np.asarray(pixels, dtype=np.uint8)


def _promote(call: Call) -> dict[str, Any]:
    from kookabug_core.screen_promote import PromoteError, promote

    try:
        result = promote(call.daemon.root, _request(call))
    except PromoteError as exc:
        raise _failed(exc) from exc
    call.daemon.explore.changed()
    call.daemon.screens_changed()
    return result


def _discard(call: Call) -> dict[str, Any]:
    from kookabug_core.screen_promote import PromoteError, discard

    key = call.params.get("key")
    try:
        removed = discard(
            call.daemon.root,
            str(call.params["session"]),
            None if key is None else str(key),
            active=call.daemon.explore.live_ids(),
        )
    except PromoteError as exc:
        raise _failed(exc) from exc
    call.daemon.explore.changed()
    call.daemon.screens_changed()
    return {"removed": removed}


# ------------------------------------------------------- M7 B5 카드 배치 (3.8, 사람만)

LAYOUT_FILE: Final = (".kookabug", "screen-map.json")
LAYOUT_FORMAT: Final = "kookabug.screen-map/0"
LAYOUT_MAX_BYTES: Final = 1024 * 1024


def _layout_revision(data: bytes | None) -> str | None:
    import hashlib

    return None if data is None else hashlib.sha256(data).hexdigest()[:16]


def _layout_read(root: Path) -> tuple[dict[str, Any], bytes | None]:
    path = root.joinpath(*LAYOUT_FILE)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        raise RequestFailed("io_error", str(exc), message=str(exc)) from exc
    try:
        value = loads_strict(data.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return (
            {},
            data,
        )  # 깨진 배치는 빈 배치로 본다 (다음 저장이 덮는다 — revision은 그대로 맞춘다)
    layout = value.get("layout") if isinstance(value, dict) else None
    return (layout if isinstance(layout, dict) else {}), data


def _check_layout(layout: Any) -> dict[str, Any]:
    """카드 자리 `{positions: {노드: [x, y]}, zoom?}`만 받는다."""
    if not isinstance(layout, dict) or set(layout) - {"positions", "zoom"}:
        raise InvalidParams("layout은 {positions, zoom?}이다")
    positions = layout.get("positions", {})
    if not isinstance(positions, dict):
        raise InvalidParams("layout.positions는 노드 → [x, y]다")
    for node, xy in positions.items():
        ok = (
            isinstance(node, str)
            and 0 < len(node) <= 200
            and isinstance(xy, list)
            and len(xy) == 2
            and all(
                isinstance(v, int | float) and not isinstance(v, bool) and abs(v) < 1e6 for v in xy
            )
        )
        if not ok:
            raise InvalidParams(f"layout.positions[{node!r}]는 [x, y] 숫자다")
    zoom = layout.get("zoom")
    if zoom is not None and (
        isinstance(zoom, bool) or not isinstance(zoom, int | float) or not 0.1 <= zoom <= 4
    ):
        raise InvalidParams("layout.zoom은 0.1~4다")
    return {"positions": positions, **({"zoom": zoom} if zoom is not None else {})}


def _layout_get(call: Call) -> dict[str, Any]:
    layout, data = _layout_read(call.daemon.root)
    return {"layout": layout, "revision": _layout_revision(data)}


def _layout_set(call: Call) -> dict[str, Any]:
    import json

    from kookabug_core.documents import DocumentError, write_atomic

    root: Path = call.daemon.root
    layout = _check_layout(call.params["layout"])
    body = json.dumps({"format": LAYOUT_FORMAT, "layout": layout}, ensure_ascii=False).encode(
        "utf-8"
    )
    if len(body) > LAYOUT_MAX_BYTES:
        raise InvalidParams("화면 지도 배치가 너무 크다")
    path = root.joinpath(*LAYOUT_FILE)
    _, current = _layout_read(root)
    base = call.params.get("base_revision")
    if base != _layout_revision(current):
        raise RequestFailed(
            "revision_conflict",
            "화면 지도 배치가 다른 곳에서 바뀌었다",
            revision=_layout_revision(current),
        )
    path.parent.mkdir(parents=True, exist_ok=True)

    def unchanged() -> None:
        now = path.read_bytes() if path.exists() else None
        if _layout_revision(now) != _layout_revision(current):
            raise RequestFailed("revision_conflict", "화면 지도 배치가 다른 곳에서 바뀌었다")

    try:
        write_atomic(path, body, before_replace=unchanged)
    except DocumentError as exc:
        raise RequestFailed("io_error", str(exc), message=str(exc)) from exc
    return {"layout": layout, "revision": _layout_revision(body)}


def _threaded(fn: Any) -> Any:
    async def handler(call: Call) -> dict[str, Any]:
        return await asyncio.to_thread(fn, call)

    return handler


METHODS: Final = {
    "screens.list": MethodSpec(_list_handler, _list_arg),
    "screens.get": MethodSpec(_get_handler, _path_arg),
    "screens.save": MethodSpec(_save_handler),
    "screens.identify": MethodSpec(_identify_handler),
    "screens.link": MethodSpec(_threaded(_link)),
    "screens.map": MethodSpec(_threaded(_map)),
    "screens.check": MethodSpec(_threaded(_check)),
    "screens.promote": MethodSpec(_threaded(_promote)),
    "screens.discard": MethodSpec(_threaded(_discard)),
    "screens.layout_get": MethodSpec(_threaded(_layout_get)),
    "screens.layout_set": MethodSpec(_threaded(_layout_set)),
}
