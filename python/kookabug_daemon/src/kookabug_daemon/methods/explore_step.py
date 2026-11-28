"""`explore.step` (`kb_explore_step`, UX7 C): 탐색 한 걸음.

입력 하나(점·target 클릭, 키, 글자·비밀값, 또는 없음) → 화면이 바뀌고 멈추기를 기다림 → 캡처 →
화면 판별 → 탐색 세션이 열려 있으면 이동 자동 기록. 입력은 `kb_input_*`와 **같은 제어 실행 경로**
(`control.send_input` — 권한·금지 동작·입력 임대권·비밀값 보호 기록·탐색 스텝 예산)다. 캡처는
`kb_screen_capture`와 같은 보호 판정을 지난 축소 이미지만, 판별은 `kb_screen_identify`와 같다.

- 기다림: 입력 직전 프레임과 비교해 바뀐 뒤 0.5초 동안 차이가 작으면 끝. 바뀐 뒤 3초가 지나도 계속
  움직이면(배경 애니메이션 등) 그때 끝. 상한 `wait_ms`(입력이 있으면 기본 10초, 없으면 0, 최대
  60초). 안 바뀌면 그대로 캡처하고 `changed: false`
- 이동 기록: 출발 = 입력 직전 프레임의 판별(UX16 검수 1 High — 세션이 기억한 지금 화면과 다르면
  판별 쪽, 맞는 화면이 없으면 이 걸음의 이동은 기록하지 않음. 판정 조건 없는 카드·확인 못 한
  화면이 기억이고 화면이 직전 걸음과 그대로면 세션 기억 그대로), 입력 없는 걸음은 세션의 지금
  화면(직전 판별·저장). `kb_input_*` 뒤에는 세션의 지금 화면이 모름이 된다. 도착 = 이번
  판별에서 가장 구체적인 화면 (`screen_save.arrival` — 팝업 먼저, 조건 많은 것, UX11 A2).
  점 클릭·키 입력·입력 없음(via `wait` — 로딩·컷신처럼 저절로 바뀜, UX11 A1)만 기록한다
  (target 클릭·글자 입력은 via가 없다). 도착이 처음 보는 화면이면 대기 이동으로 두고
  `new_screen: true` — 에이전트가 `kb_screen_save`(key)로 저장하면 그 키로 `to`를 채운다
- 창은 정확히 하나로 정해져야 한다(제목 또는 `@game`). 결과의 `window`는 준 이름(`@game`이면
  `@game`만 — 실제 제목은 권한 판정에만 쓴다)
- `@game` (UX8 A): 창이 아직 없으면 `wait_ms` 안에서 생기기를 기다린다(0.5초마다). 기다리는 중
  잡은 창이 사라지면 같은 프로세스에서 주 창을 다시 골라 남은 시간 동안 이어 기다린다 — 프로세스가
  끝났을 때만 실패. 쓴 창이 바뀌었으면 `window_changed: true`
- 클릭+입력 한 걸음 (UX8 C): `point`·`target` 클릭과 `text`·`secret`을 함께 주면 클릭 → (선택
  `select_all`이면 ctrl+a) → 입력을 한 요청에서 한다(사람 확인 한 번). 클릭 위치가 칸 상자 근거다
  (비밀값은 point 클릭만)
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import Mapping
from typing import Any, Final

from kookabug_daemon.explore import ExploreSession, RecordedMove
from kookabug_daemon.game_window import GAME, is_game
from kookabug_daemon.methods import Call, MethodSpec
from kookabug_daemon.methods.control import (
    InputTarget,
    click_then_type,
    game_target,
    graph_for,
    refuse_if_denied,
    remember_target,
    resolve_target,
    send_input,
    split_click_type,
)
from kookabug_daemon.methods.explore import open_implicit
from kookabug_daemon.protocol import InvalidParams, RequestFailed
from kookabug_daemon.screen_source import Grab, WindowBinding
from kookabug_daemon.targets import require_platform

__all__ = ["METHODS", "frame_change"]

DEFAULT_WAIT_MS: Final = 10_000
MAX_WAIT_MS: Final = 60_000
POLL_S: Final = 0.15
STABLE_S: Final = 0.5
SETTLE_CAP_S: Final = 3.0
"""바뀐 뒤 이만큼 지나도 멈추지 않으면(계속 움직이는 배경) 그대로 끝낸다."""
CHANGED: Final = 0.002
"""입력 직전 프레임과 다른 픽셀 비율이 이보다 크면 바뀌었다."""
STILL: Final = 0.003
"""연달은 두 프레임의 다른 픽셀 비율이 이보다 작으면 멈췄다."""
PIXEL_DELTA: Final = 24
WINDOW_POLL_S: Final = 0.5
"""`@game` 창이 없을 때 다시 찾는 간격 (UX8 A)."""


def frame_change(a: Any, b: Any) -> float:
    """두 프레임의 다른 픽셀 비율 (0~1, 크기가 다르면 1). 4픽셀마다 하나만 본다."""
    import numpy as np

    if a.shape != b.shape:
        return 1.0
    x = np.asarray(a[::4, ::4], dtype=np.int16)
    y = np.asarray(b[::4, ::4], dtype=np.int16)
    diff = np.abs(x - y)
    moved = diff.max(axis=-1) > PIXEL_DELTA if diff.ndim == 3 else diff > PIXEL_DELTA
    return float(np.mean(moved)) if moved.size else 0.0


def _input_of(params: Mapping[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """입력 종류(`control.*`)와 그 인자. 둘 이상이면 `invalid_params` — 클릭+입력(UX8 C)은
    `split_click_type`이 먼저 본다."""
    if params.get("select_all") is True and "text" not in params and "secret" not in params:
        raise InvalidParams("select_all은 text·secret과 함께 준다")
    kinds: list[tuple[str, dict[str, Any]]] = []
    if "point" in params or "target" in params:
        kinds.append(
            (
                "control.click",
                {k: params[k] for k in ("point", "target", "button", "count") if k in params},
            )
        )
    if "keys" in params:
        kinds.append(("control.key", {"keys": params["keys"]}))
    if "text" in params or "secret" in params:
        typed = ("text", "secret", "method")
        kinds.append(("control.type", {k: params[k] for k in typed if k in params}))
    if len(kinds) > 1:
        raise InvalidParams(
            "입력은 하나만 준다 (point·target 클릭, keys, text·secret 중 하나 — 클릭과 "
            "text·secret을 함께 주는 클릭+입력 한 걸음만 예외)"
        )
    if not kinds:
        if "button" in params or "count" in params:
            raise InvalidParams("button·count는 point·target 클릭과 함께 준다")
        return None, {}
    return kinds[0]


WAIT_VIA: Final = {"wait": {}}
"""입력 없는 걸음의 이동 via (UX11 A1 — 로딩·컷신처럼 저절로 바뀜)."""


def _via(
    method: str | None, params: Mapping[str, Any], size: tuple[int, int]
) -> dict[str, Any] | None:
    """이동 기록의 via (점 클릭·키·입력 없음). 점은 프레임 비율로."""
    if method is None:
        return dict(WAIT_VIA)
    if method == "control.key":
        return {"key": str(params["keys"])}
    if method == "control.click" and params.get("point") is not None:
        x, y = (int(v) for v in params["point"])
        width, height = size
        if not (0 <= x < width and 0 <= y < height):
            return None
        return {"click": {"point": [round(x / width, 4), round(y / height, 4)]}}
    return None


def _ref_of(match: Mapping[str, Any]) -> tuple[str, str]:
    state = "confirmed" if match["state"] == "confirmed" else "explored"
    return state, str(match.get("id") or match.get("key"))


GAME_GONE: Final = "@game: 게임 프로세스가 끝났다 — kb_app_launch로 다시 띄운다"
NO_GAME_WINDOW: Final = "@game: 실행한 게임의 창이 없다 (닫혔거나 아직 뜨지 않았다)"


class _Watch:
    """기다리며 캡처할 창. `@game`이면 잡은 창이 사라졌을 때 같은 프로세스에서 주 창을 다시
    고른다 (UX8 A — 로딩 중 시작 화면 창을 닫고 본 창을 새로 만드는 게임). 프로세스까지 끝났을 때만
    실패한다. 제목으로 준 창은 지금 그대로(사라지면 캡처 오류)."""

    def __init__(self, call: Call, binding: WindowBinding, game: bool) -> None:
        self.call = call
        self.binding = binding
        self.title = ""
        """바뀐 창의 지금 제목 (판정 인자로만 — 결과·기록에는 `@game`)."""
        self.game = game
        self.changed = False

    async def capture_as(self, binding: WindowBinding) -> Grab | None:
        """그 바인딩의 창 한 장 — 캡처한 창의 바인딩(HWND·PID·프로세스 생성 시각)이 기대와 같을
        때만 (UX8 검수 1 High 1: 그 사이 HWND가 다른 프로세스에 재사용됐거나 식별할 수 없으면 그
        픽셀은 버린다 — 비교·판별·캐시·결과에 넘기지 않는다). 창이 없으면 캡처 오류 그대로."""
        grab = await asyncio.to_thread(self.call.daemon.screen_source.capture, binding.hwnd)
        return grab if grab.binding == binding else None

    async def grab(self) -> Grab | None:
        """지금 창 한 장. `@game`에서 창이 사라졌거나(또는 다른 프로세스의 창이 됐거나) 새 창이
        아직 없으면 None."""
        source = self.call.daemon.screen_source
        if not self.game:
            return await asyncio.to_thread(source.capture, self.binding.hwnd)
        try:
            found = await self.capture_as(self.binding)
        except RequestFailed:
            if await asyncio.to_thread(source.alive, self.binding):
                raise
            found = None
        return found if found is not None else await self.follow()

    async def follow(self) -> Grab | None:
        """같은 게임 프로세스에서 주 창을 다시 골라 한 장. 바인딩이 맞는 프레임을 얻은 뒤에만 그
        창으로 바꾼다. 프로세스가 끝났으면 `window_not_found`."""
        game = self.call.daemon.game
        found = await asyncio.to_thread(game.find, self.call.principal)
        if found is None:
            if not await asyncio.to_thread(game.alive, self.call.principal):
                raise RequestFailed("window_not_found", GAME_GONE)
            return None
        binding, title = found
        if binding != self.binding:
            # 새 창의 제목으로도 거부 정책이면 보지 않는다 (사람에게 묻지는 않는다)
            await refuse_if_denied(self.call, title)
        try:
            grab = await self.capture_as(binding)
        except RequestFailed:
            return None  # 막 사라진 창 — 다음 회차에 다시 고른다
        if grab is None:
            return None  # 다른 프로세스·식별 불능 프레임은 버린다
        if binding != self.binding:
            self.binding, self.title, self.changed = binding, title, True
        return grab


async def _first_frame(watch: _Watch, deadline: float) -> Grab:
    """첫 유효 프레임 (UX8 검수 1 Mid 3): 고른 창이 첫 캡처 전에 닫혀도 같은 재탐색을 기한까지
    한다. 프로세스가 끝나면(`follow`) 또는 기한이 지나면 `window_not_found`."""
    loop = asyncio.get_running_loop()
    while True:
        found = await watch.grab()
        if found is not None:
            return found
        left = deadline - loop.time()
        if left <= 0:
            raise RequestFailed("window_not_found", NO_GAME_WINDOW)
        await asyncio.sleep(min(WINDOW_POLL_S, left))


async def _game_target(call: Call, deadline: float) -> InputTarget:
    """`@game` 창 (UX8 A): 아직 창이 없으면 기한까지 0.5초마다 다시 찾는다. 기억이 없으면 바로,
    프로세스가 끝났으면 `window_not_found`. 실패는 판정을 먼저 본다(거부 정책이면
    `permission_denied`)."""
    game = call.daemon.game
    loop = asyncio.get_running_loop()
    while True:
        try:
            found = await asyncio.to_thread(game.find, call.principal)
        except RequestFailed:
            await refuse_if_denied(call, GAME)
            raise
        if found is not None:
            return game_target(*found)
        text = None
        if not await asyncio.to_thread(game.alive, call.principal):
            text = GAME_GONE
        elif loop.time() >= deadline:
            text = NO_GAME_WINDOW
        if text is not None:
            await refuse_if_denied(call, GAME)
            raise RequestFailed("window_not_found", text)
        await asyncio.sleep(min(WINDOW_POLL_S, max(0.0, deadline - loop.time())))


async def _wait(watch: _Watch, before: Grab, deadline: float) -> tuple[Grab, bool]:
    """바뀌고 멈출 때까지 (또는 기한). (마지막 프레임, 바뀌었나). `@game` 창이 바뀌면 바뀐 것으로
    보고 새 창에서 이어 기다린다. 기한까지 지금 창의 유효 프레임(바인딩 일치)을 못 얻으면
    `window_not_found` — 옛 프레임은 판별·이동·저장·결과에 넘기지 않는다 (UX8 검수 2 High: 닫힌 창의
    보호 기록은 지워지므로 옛 픽셀을 나중에 프레임으로 만들면 보호 없이 나간다)."""
    loop = asyncio.get_running_loop()
    last = before
    changed = False
    changed_at = 0.0
    still_since = 0.0
    missing = False
    while True:
        if loop.time() >= deadline:
            if missing:
                raise RequestFailed("window_not_found", NO_GAME_WINDOW)
            break
        await asyncio.sleep(POLL_S)
        found = await watch.grab()
        if found is None:
            # 잡은 창이 닫혔거나 다른 프로세스 창이 됐고 새 창이 아직 없다: 남은 시간 동안 다시
            # 찾는다
            missing = True
            await asyncio.sleep(max(0.0, min(WINDOW_POLL_S - POLL_S, deadline - loop.time())))
            continue
        missing = False
        grab = found
        now = loop.time()
        if not changed:
            if watch.changed or frame_change(before.pixels, grab.pixels) > CHANGED:
                changed, changed_at, still_since = True, now, now
        elif frame_change(last.pixels, grab.pixels) > STILL:
            still_since = now
        last = grab
        if changed and (now - still_since >= STABLE_S or now - changed_at >= SETTLE_CAP_S):
            break
    return last, changed


async def _step(call: Call) -> dict[str, Any]:
    from kookabug_daemon.methods.target import frame_result, new_frame
    from kookabug_daemon.screen_save import add_moves, arrival, identify, specificity

    if call.principal.kind != "agent":
        raise RequestFailed("agent_only", "탐색 한 걸음은 에이전트 연결만 쓴다")
    require_platform()
    params = call.params
    window = str(params["window"])
    root = call.daemon.root
    # 인자가 틀리면 판정 전에 거부 (아무것도 묻지 않음)
    both = split_click_type(params)
    typed: tuple[dict[str, Any], dict[str, Any]] | None = None
    if both is not None:
        # 클릭+입력 한 걸음 (UX8 C): 클릭 위치가 곧 칸 상자 근거
        method, given = "control.click", both[0]
        typed = (both[1], graph_for(root, "control.type", both[1], window))
    else:
        method, given = _input_of(params)
    value = None if method is None else graph_for(root, method, given, window)
    wait_ms = min(int(params.get("wait_ms", DEFAULT_WAIT_MS if method else 0)), MAX_WAIT_MS)
    loop = asyncio.get_running_loop()
    started = loop.time()
    game = is_game(window)
    # `@game`은 창이 아직 없으면 wait_ms 안에서 생기기를 기다린다 (UX8 A)
    target = (
        await _game_target(call, started + wait_ms / 1000)
        if game
        else await resolve_target(call, window)
    )
    bindings = target.bindings or []
    if len(bindings) != 1:
        # 판정이 먼저다 (거부 정책이면 창 유무와 관계없이 permission_denied)
        await refuse_if_denied(call, target.title)
        raise RequestFailed(
            "window_not_found",
            f"창 {window!r}이(가) 없거나 여럿이다 (정확히 같은 제목의 창 하나, 또는 @game)",
        )
    watch = _Watch(call, bindings[0], game)
    # 고른 창이 첫 캡처 전에 닫혀도 같은 재탐색을 요청 기한까지 (UX8 검수 1 Mid 3)
    before = await _first_frame(watch, started + wait_ms / 1000)
    if watch.changed:
        target = game_target(watch.binding, watch.title)
    # 창을 기다리고 남은 기다림 (입력 뒤 바뀌고 멈추기를 기다리는 상한)
    left_s = max(0.0, wait_ms / 1000 - (loop.time() - started)) if game else wait_ms / 1000
    done: dict[str, Any] | None = None
    opened = False
    grant: list[Any] | None = None
    held: tuple[str, str] | None = None  # 입력 직전 세션이 기억한 지금 화면 (출발 판별 기준)
    if method is not None and value is not None:
        existing, closed = await asyncio.to_thread(call.daemon.explore.reusable, call.connection)
        if existing is None and call.principal.kind == "agent":
            # UX16 D1: 탐색 세션 없이 입력하는 걸음 — 자동 기록 세션을 열어 자유 조작도 화면
            # 지도에 남긴다. 판정(거부 정책·사람 확인) **뒤에** 연다 (검수 1 Low — 거부면 세션
            # 폴더가 생기지 않는다). 그 판정을 입력에 그대로 쓴다 (사람 확인 한 번)
            manager = call.daemon.run_manager
            manager.refuse_dev_modules(call.principal)
            manager.refuse_job_bypass(call.principal)
            grant = [await call.daemon.approvals.authorize(call, target.title)]
            auto, opened = await asyncio.to_thread(open_implicit, call, window, closed)
            if opened and auto is not None:
                # 연 세션의 출발 화면은 입력 직전 프레임으로 정한다
                await _start_here(call, auto, before)
        current = call.daemon.explore.get(call.connection)
        held = None if current is None else current.where()
    try:
        if typed is not None and value is not None:
            done = await click_then_type(call, target, (given, value), typed, grant=grant)
        elif method is not None and value is not None:
            done = await send_input(call, method, given, target, value, grant=grant)
    except BaseException:
        if opened:
            # 이 걸음이 연 자동 세션은 입력이 거부·실패하면 닫는다 (빈 세션을 남겨 두지 않음)
            await asyncio.to_thread(call.daemon.explore.end_implicit, call.connection, "ended")
        raise
    if method is None or value is None:
        # 입력 없이 기다림·캡처만도 이 도구의 판정을 지난다 (거부 정책이면 화면도 보지 않는다).
        # 판정이 허용된 뒤에만 이 창을 이 주체의 게임으로 기억한다 (입력이 있으면 send_input이)
        await call.daemon.approvals.authorize(call, target.title)
        remember_target(call, target)
    session = call.daemon.explore.get(call.connection)
    if session is not None:
        session.touch()
    waited_s = wait_ms / 1000 - left_s  # 창을 기다린 시간
    settle_from = loop.time()
    judge: asyncio.Task[tuple[str, str] | None] | None = None
    if (
        session is not None
        and method is not None
        and not opened  # 이 걸음이 연 세션은 `_start_here`가 같은 프레임을 이미 판별했다
        and done is not None
        and done.get("verdict") == "pass"
    ):
        # 입력 직전 프레임의 판별로 출발을 정한다 (UX16 검수 1 High) — 화면이 멈추기를 기다리는
        # 동안 함께 한다
        judge = asyncio.create_task(_origin_here(call, session, before, held, session.last_frame))
    try:
        if done is not None and done.get("verdict") != "pass":
            # 입력이 들어가지 않았다: 이동은 기록하지 않는다. 화면은 지금 한 장(옛 프레임을 쓰지
            # 않는다 — 그 사이 창이 닫혔으면 window_not_found)
            last, changed = await _first_frame(watch, loop.time()), False
        elif left_s > 0:
            last, changed = await _wait(watch, before, settle_from + left_s)
            waited_s += loop.time() - settle_from
        else:
            # 지금 창의 유효 프레임이 없으면(창이 막 닫힘·다른 프로세스 창) window_not_found
            last = await _first_frame(watch, loop.time())
            changed = watch.changed or frame_change(before.pixels, last.pixels) > CHANGED
        start_at = held if judge is None else await judge
    finally:
        if judge is not None and not judge.done():
            judge.cancel()
    waited = int(waited_s * 1000)
    frame = await asyncio.to_thread(
        new_frame, call, last.pixels, last.client_size, last.dpi, grab=last
    )
    shown = await asyncio.to_thread(frame_result, call, frame)
    found = await asyncio.to_thread(identify, call.daemon, frame, session)
    matches = found["matches"]
    new_screen = not matches and not found["unknown"]
    move: dict[str, Any] | None = None
    if session is not None and (done is None or done.get("verdict") == "pass"):
        # 클릭+입력 한 걸음은 화면 카드 via 형식이 없다 (글자 입력과 같다)
        via = None if typed is not None else _via(method, given, (frame.width, frame.height))
        # 입력 걸음의 출발은 입력 직전 프레임의 판별, 입력 없는 걸음은 세션의 지금 화면
        origin = session.where() if method is None or opened else start_at
        arrived: tuple[str, str] | None = None
        # 겹친 화면(반투명 팝업 뒤 화면 글자 등)은 더 구체적인 화면, 출발 화면과 같은 정도로
        # 구체적인 다른 화면도 맞으면 그 화면에 도착한 것으로 본다 (UX11 A2)
        first = arrival(matches, origin)
        if first is not None:
            state = "confirmed" if first["state"] == "confirmed" else "explored"
            arrived = (state, str(first.get("id") or first.get("key")))
        if method is None and not changed and arrived is not None and arrived != origin:
            # 입력도 변화도 없는데 출발과 같은 정도로 구체적인 다른 화면이면(겹친 카드 동률) 출발
            # 그대로 — 겹친 카드 사이를 오가지 않게. 더 구체적인 화면(걸음 사이에 뜬 팝업·로그인된
            # 화면)이면 그 도착을 둔다 (UX11 검수 1 Mid 2)
            here = next((m for m in matches if _ref_of(m) == origin), None)
            if here is not None and first is not None and specificity(first) >= specificity(here):
                arrived = origin
        # 입력 없는 걸음의 이동은 화면이 실제로 바뀌었을 때만: 이번 기다림 동안, 또는 걸음 사이(직전
        # 걸음 프레임과 비교 — UX11 검수 1 Mid 3). 조건 없는 카드처럼 같은 화면을 다른 카드로
        # 식별하는 잡음은 이 픽셀 비교가 막는다
        moved = (
            method is not None
            or changed
            or (
                session.last_frame is not None
                and frame_change(session.last_frame, last.pixels) > CHANGED
            )
        )
        if method is not None:
            session.wait_for([])  # 새 걸음: 지난 대기 이동은 버린다
        if via is not None and origin is not None and moved:
            if arrived is not None and arrived != origin:
                recorded = {"via": via, "to": arrived[1]}
                fresh: list[bool] = []
                card = await asyncio.to_thread(
                    functools.partial(
                        add_moves, call.daemon, session, origin, [recorded], fresh=fresh
                    )
                )
                if card is not None:
                    move = {"from": origin[1], "to": arrived[1], "status": "recorded", "card": card}
                    if fresh and fresh[0]:
                        await asyncio.to_thread(_adopt, call, session.id)
                    if method is not None:
                        # 입력 직전 프레임을 기억한다 — 뒤에 저장한 더 구체적인 화면(팝업)이 이
                        # 프레임에서 맞으면 이 이동을 그 카드로 옮긴다 (UX12 1a)
                        session.note_move(
                            RecordedMove(
                                origin,
                                card,
                                {**recorded, "status": "tried"},  # add_moves가 쓴 그대로
                                before.pixels,
                                before.client_size,
                                before.dpi,
                                bool(fresh and fresh[0]),
                                arrival=frame.frame_id,
                            )
                        )
            elif arrived is None and new_screen and (changed or method is None):
                pending = [(origin, {"via": via, "status": "tried"})]
                if method is None:
                    # 입력 없는 걸음은 지난 대기 이동(저장에서 온 것 등)을 지우지 않는다
                    session.add_pending(pending)
                else:
                    session.wait_for(pending)
                move = {"from": origin[1], "to": None, "status": "pending"}
        if arrived is not None:
            session.move_to(arrived)
        elif changed or new_screen:
            session.move_to(None)  # 처음 보는(또는 확인 못 한) 화면 — 저장하면 그 키가 된다
        session.last_frame = last.pixels
    out: dict[str, Any] = {
        "frame": shown,
        "changed": changed,
        "waited_ms": waited,
        "window": target.label,
        "input": done,
        "identify": found,
        "new_screen": new_screen,
        "move": move,
    }
    if watch.changed:
        out["window_changed"] = True  # 실제로 쓴 창이 바뀌었다 (`@game` 시작 화면 → 본 창)
    if session is not None:
        out["explore_session"] = {"id": session.id, "implicit": session.implicit, "opened": opened}
        if opened and session.replaced is not None:
            # 예산을 다 썼거나 한동안 걸음이 없어 닫은 지난 자동 세션 (UX16 검수 1 Mid)
            out["explore_session"]["replaced"] = dict(session.replaced)
    if not matches:
        out["unknown_screen"] = True  # UX16 D2: 맞는 화면 없음 — kb_screen_save로 지도에
    return out


async def _start_here(call: Call, session: ExploreSession, before: Grab) -> None:
    """자동으로 연 세션의 출발 화면 = 입력 직전 프레임의 판별 (UX16 D1 — 첫 이동도 기록)."""
    from kookabug_daemon.methods.target import new_frame
    from kookabug_daemon.screen_save import arrival, identify

    try:
        frame = await asyncio.to_thread(
            new_frame, call, before.pixels, before.client_size, before.dpi, grab=before
        )
        found = await asyncio.to_thread(identify, call.daemon, frame, session)
    except RequestFailed:
        return  # 판별 못 함: 출발 없이 시작 (다음 걸음부터 기록)
    first = arrival(found["matches"], None)
    if first is not None:
        session.move_to(_ref_of(first))
    session.last_frame = before.pixels


async def _origin_here(
    call: Call,
    session: ExploreSession,
    before: Grab,
    held: tuple[str, str] | None,
    previous: Any = None,
) -> tuple[str, str] | None:
    """입력 걸음의 출발 화면 (UX16 검수 1 High): 입력 직전 프레임(`before`)을 판별한다 —
    `_start_here`와 같은 판별. 맞는 화면이 없으면 None(이 걸음의 이동은 기록하지 않는다).

    - 세션 기억(`held`)을 판별할 수 있으면: 맞는 화면 중 가장 구체적인 것과 같은 정도로 맞으면 그
      기억, 아니면 가장 구체적인 화면(더 구체적인 팝업 등)
    - 판별할 수 없는 기억(판정 조건 없는 카드, 또는 이 프레임에서 확인 못 한 `unknown` 카드 — 맞는
      화면 목록에 나올 수 없다): 입력 직전 프레임이 직전 걸음 프레임(`previous`)과 같으면 **맞는
      화면이 있어도 기억 그대로**(조건 없이 저장한 팝업 뒤 화면이 맞아도 출발을 뺏지 않는다 — UX16
      검수 2 Mid 1). 프레임이 바뀌었으면 판별 결과."""
    from kookabug_daemon.methods.target import new_frame
    from kookabug_daemon.screen_save import identify, judgeable, specificity

    try:
        frame = await asyncio.to_thread(
            new_frame, call, before.pixels, before.client_size, before.dpi, grab=before
        )
        found = await asyncio.to_thread(identify, call.daemon, frame, session)
    except RequestFailed:
        return None  # 판별 못 함: 출발을 모른다 — 이동을 기록하지 않는다
    matches = sorted(found["matches"], key=specificity)
    top = specificity(matches[0]) if matches else None
    if held is not None:
        if any(_ref_of(m) == held and specificity(m) == top for m in matches):
            return held
        if all(_ref_of(m) != held for m in matches):
            unjudgeable = any(_ref_of(m) == held for m in found["unknown"]) or not (
                await asyncio.to_thread(judgeable, call.daemon, session, held)
            )
            same = previous is not None and frame_change(previous, before.pixels) <= CHANGED
            if unjudgeable and same:
                return held  # 판별로 확인할 수 없는 기억, 화면은 그대로 — 기억 그대로
    return _ref_of(matches[0]) if matches else None


def _adopt(call: Call, session_id: str) -> None:
    """자동 기록한 새 이동도 지도에 바로 (UX15 A2). 실패는 걸음을 막지 않는다."""
    from kookabug_daemon.screen_adopt import adopt_session

    with contextlib.suppress(Exception):
        adopt_session(call.daemon, session_id)


def _window_arg(call: Call) -> str:
    return str(call.params["window"])


METHODS: Final = {"explore.step": MethodSpec(_step, _window_arg, self_authorized=True)}
