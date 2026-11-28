"""화면 자동 반영 (UX15 A) — 정책 `kookabug.json#automation.screens.auto_adopt`(기본 켬).

탐색 세션이 화면을 저장(이동 잇기·자동 기록 포함)할 때마다 그 세션의 바뀐 후보를 확정 화면으로
반영한다. 쓰기는 승격 거래(`screen_promote.adopt` — 같은 잠금·저널·복구) 하나뿐이다.

- 반영 대상: 후보 카드 바이트가 지난 반영(`explore.json` `adopted[키].card_sha`)과 다른 것
- 갈 곳: `of` 카드는 그 확정 화면에 합친다. 이미 반영한 키는 그 화면에 다시(그 뒤 아무도 안
  고쳤으면 제목·판정·스크린샷까지 그대로 — `update`, 아니면 더하기만 — `merge`). 처음이면 같은
  화면(`same_confirmed`)이 있으면 합치고, 없으면 새 확정 화면(ID = 키, 겹치면 `_2`… — 저장이 다른
  화면의 확정 ID 키를 막으므로 옛 세션·동시 세션에서만)
- 후보 원본은 지우지 않는다 (되돌릴 근거)
- 실패(검수 1 Mid 2): 내용 문제(판정 조건 없음·자기 판정 실패·형식)는 `adopted[키].error`와
  `failed_sha`로 남겨 같은 내용이면 다시 하지 않는다(다시 저장하면 다시). 파일·경쟁·일시적 문제는
  `error`만 남기고 다음 지도 열기 때 다시 한다. 같은 화면인지 판정할 수 없으면(판정기 없음·
  같은 화면 근거를 지난 상대에서 판정 None — Low 1) 기록 없이 미루고, 같은 내용이 `DEFER_LIMIT`번
  미뤄지면 `retry` 실패로 기록한다(재검수 2 High). 대표 스크린샷 비율이 다르거나 상대 스크린샷을
  못 읽으면 같은 화면이 아니다(미루지 않는다)
- 같은 화면 판정: 같은 kind + 서로의 대표 스크린샷에서 판정 조건이 맞음 + (축소 이미지 차이 ≤
  0.5%, 또는 화면(`kind: screen`)이고 두 화면의 OCR `all` 조건이 **모두** 같은 자리·서로 포함 글자로
  짝이 있음). 배경이 움직이는 게임은 이미지 차이가 크다(실측 같은 타이틀 26%) — 글자 조건이 그
  근거를 대신한다. 팝업은 늘 이미지 차이로 가른다(같은 틀·공용 글자의 다른 팝업 — UX12 검수 1
  High 1, UX15 검수 1 Mid 4)
- 지도 열기(A3)의 할 일 없는 경우는 세션 폴더 `stat`만 본다(검수 1 Mid 3): 지난번에 할 일이 없던
  세션 폴더의 파일 목록·크기·수정 시각이 그대로면 읽지 않는다
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from kookabug_core.canonical import loads_strict
from kookabug_core.screens import (
    EXPLORE_FILE,
    EXPLORED_DIR,
    SCREENS_DIR,
    SESSION_PATTERN,
    SUFFIX,
    ExploredCandidate,
    ScreenDef,
    ScreenFileError,
    is_screen_key,
    read_screen_file,
    screen_index,
)
from kookabug_core.workspace import Workspace

__all__ = [
    "adopt_backlog",
    "adopt_session",
    "enabled",
    "same_as",
    "same_confirmed",
    "same_rule",
]

log = logging.getLogger(__name__)

SAME_DIFF: Final = 0.005
"""축소 이미지 차이 기준 (UX12 `SAME_DIFF`와 같다)."""
CONTENT_CODES: Final = frozenset({"validation_failed"})
"""내용 문제인 승격 오류 코드 — 같은 내용이면 다시 해도 같다 (`failed_sha`로 막는다)."""


def enabled(root: Path) -> bool:
    """정책이 켜져 있는가 (기본 켬)."""
    try:
        policy = Workspace.open(root).automation()
    except Exception:
        return False
    return bool(policy.get("screens", {}).get("auto_adopt", True))


def _record(root: Path, session: str) -> dict[str, Any]:
    path = root / SCREENS_DIR / EXPLORED_DIR / session / EXPLORE_FILE
    try:
        data = loads_strict(path.read_text(encoding="utf-8"))
    except OSError, ValueError, UnicodeDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _order(c: ExploredCandidate) -> tuple[int, str, str]:
    """반영 순서: 판정 조건 있는 새 화면 먼저(같은 세션의 `of`·조건 없는 카드가 그 뒤 — 갈 곳이
    먼저 생기게), 그다음 저장 시각, 키."""
    screen = c.screen
    at = "" if screen is None or screen.origin is None else (screen.origin.at or "")
    late = screen is None or screen.of is not None or not screen.detect()
    return (1 if late else 0, at, c.key)


def _cards(root: Path, session: str) -> list[tuple[str, str, Path]]:
    """이 세션 폴더의 후보 카드 (키, 워크스페이스 기준 경로, 파일) — 다른 세션은 읽지 않는다."""
    folder = root / SCREENS_DIR / EXPLORED_DIR / session
    out: list[tuple[str, str, Path]] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return out
    for entry in entries:
        if not entry.name.endswith(SUFFIX) or not entry.is_file(follow_symlinks=False):
            continue
        key = entry.name[: -len(SUFFIX)]
        if is_screen_key(key):
            rel = f"{SCREENS_DIR}/{EXPLORED_DIR}/{session}/{entry.name}"
            out.append((key, rel, Path(entry.path)))
    return out


def _due(entry: Mapping[str, Any], sha: str, force: bool) -> bool:
    """이 카드를 반영할 차례인가."""
    if entry.get("card_sha") == sha and "error" not in entry:
        return False  # 반영한 그대로
    return force or entry.get("failed_sha") != sha  # 같은 내용의 내용 문제는 다시 저장할 때만


def adopt_session(daemon: Any, session: str, *, force: bool = False) -> list[dict[str, Any]]:
    """이 세션의 바뀐 후보를 반영한다. 결과 항목 `{session, key, id, mode, path}` 또는
    `{session, key, error}`. `force`면 지난번 같은 내용으로 실패한 것도 다시 한다(저장 때).
    이 세션 폴더만 읽고, 바뀐 카드가 없으면 카드를 파싱하지 않는다."""
    root: Path = daemon.root
    if SESSION_PATTERN.fullmatch(session) is None or not enabled(root):
        return []
    record = _record(root, session)
    adopted = record.get("adopted")
    adopted = adopted if isinstance(adopted, dict) else {}
    due: list[ExploredCandidate] = []
    for key, rel, path in _cards(root, session):
        sha = _sha(path)
        entry = adopted.get(key)
        if sha is None or not _due(entry if isinstance(entry, dict) else {}, sha, force):
            continue
        try:
            screen = read_screen_file(path, rel)
        except ScreenFileError:
            continue  # 형식이 틀린 카드: 사람·에이전트가 고칠 때까지 (지도에 문제로 보인다)
        due.append(ExploredCandidate(session, key, rel, screen))
    out: list[dict[str, Any]] = []
    for c in sorted(due, key=_order):
        record = _record(root, session)
        promoted = record.get("promoted")
        promoted = promoted if isinstance(promoted, dict) else {}
        sha = _sha(root.joinpath(*c.path.split("/")))
        if sha is None:
            continue
        item = _adopt_one(daemon, c, promoted, sha)
        if item is not None:
            out.append(item)
    if any("id" in i for i in out):
        # 실패만 있으면 알리지 않는다 (지도 열기 → 반영 실패 → 알림 → 다시 열기 고리를 막는다)
        notify = getattr(daemon, "screens_changed", None)
        if callable(notify):
            notify()
        explore = getattr(daemon, "explore", None)
        if explore is not None:
            explore.changed()
    return out


_quiet: dict[tuple[str, str], tuple[Any, ...]] = {}
"""(워크스페이스, 세션) → 지난 지도 열기 때 할 일이 없던 그 세션 폴더의 stat 도장 (메모리)."""
_quiet_lock = threading.Lock()


def _stamp(folder: Path) -> tuple[Any, ...] | None:
    """세션 폴더의 카드·explore.json 이름·크기·수정 시각 (stat만)."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return None
    marks: list[tuple[str, int, int]] = []
    for e in entries:
        if e.name == EXPLORE_FILE or e.name.endswith(SUFFIX):
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                return None
            marks.append((e.name, st.st_size, st.st_mtime_ns))
    return tuple(sorted(marks))


def adopt_backlog(daemon: Any) -> list[dict[str, Any]]:
    """이미 쌓인 후보를 한 번 반영한다 (A3 — 지도 열기 때). 세션 시간 순서(첫 세션이 기준
    화면이 되게). 진행 중인 세션도 그 세션 저장과 같은 길로 반영한다. 지난번에 할 일이 없던 세션은
    폴더 stat 도장이 같으면 건너뛴다."""
    root: Path = daemon.root
    if not enabled(root):
        return []
    base = root / SCREENS_DIR / EXPLORED_DIR
    try:
        folders = sorted(
            (e for e in os.scandir(base) if SESSION_PATTERN.fullmatch(e.name) is not None),
            key=lambda e: e.name,
        )
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for entry in folders:
        if not entry.is_dir(follow_symlinks=False):
            continue
        folder = Path(entry.path)
        mark = (str(root), entry.name)
        before = _stamp(folder)
        with _quiet_lock:
            if before is not None and _quiet.get(mark) == before:
                continue
        done = adopt_session(daemon, entry.name)
        out += done
        after = _stamp(folder)
        with _quiet_lock:
            # 실패가 남았으면(다음 열기에 다시 할 것) 도장을 두지 않는다
            if after is not None and not any("error" in i for i in done):
                _quiet[mark] = after
            else:
                _quiet.pop(mark, None)
    return out


class _Skip(Exception):
    """내용 문제 — 같은 내용이면 다시 해도 같다."""


class _Defer(Exception):
    """같은 화면인지 지금은 판정할 수 없다 — 기록 없이 다음에 다시 (`DEFER_LIMIT`번부터는 기록)."""


DEFER_LIMIT: Final = 3
"""같은 카드 내용이 이만큼 미뤄지면 `retry` 실패로 기록해 카드에 이유를 보인다 (재검수 2 High)."""
_defers: dict[tuple[str, str, str], tuple[str, int]] = {}
"""(워크스페이스, 세션, 키) → (카드 sha, 미룬 횟수) (메모리 — daemon을 다시 켜면 처음부터)."""


def _deferred(root: Path, session: str, key: str, sha: str) -> int:
    """미룬 횟수를 하나 올려 돌려준다 (카드 내용이 바뀌면 처음부터)."""
    mark = (str(root), session, key)
    with _quiet_lock:
        old_sha, count = _defers.get(mark, (sha, 0))
        count = count + 1 if old_sha == sha else 1
        _defers[mark] = (sha, count)
        return count


def _adopt_one(
    daemon: Any, c: ExploredCandidate, promoted: Mapping[str, Any], sha: str
) -> dict[str, Any] | None:
    from kookabug_core.screen_promote import PromoteError, PromoteRequest, adopt, note_failure

    root: Path = daemon.root
    screen = c.screen
    assert screen is not None and c.session is not None
    item: dict[str, Any] = {"session": c.session, "key": c.key}
    try:
        if screen.of is not None:
            request = PromoteRequest(c.session, c.key, mode="merge", id=screen.of, auto=True)
        elif isinstance(promoted.get(c.key), str):
            request = PromoteRequest(
                c.session, c.key, mode="merge", id=str(promoted[c.key]), auto=True
            )
        else:
            if not screen.detect():
                raise _Skip(
                    "판정 조건이 없어 자동 반영하지 않았다 (판정 조건을 더해 다시 저장한다)"
                )
            _self_check(daemon, screen)
            same = same_confirmed(daemon, screen)
            if same is not None:
                request = PromoteRequest(c.session, c.key, mode="merge", id=same, auto=True)
            else:
                request = PromoteRequest(
                    c.session, c.key, mode="new", id=_free_id(root, c.key), auto=True
                )
        result = adopt(root, request)
    except _Defer as exc:
        text = str(exc)
        if _deferred(root, c.session, c.key, sha) >= DEFER_LIMIT:
            # 계속 미뤄진다: 카드에 이유가 보이게 (retry — 다음 지도 열기·저장 때 계속 다시 한다)
            note_failure(root, c.session, c.key, text, None, content=False)
        log.info("자동 반영 미룸 %s/%s: %s", c.session, c.key, text)
        return {**item, "error": text}
    except (_Skip, PromoteError) as exc:
        content = isinstance(exc, _Skip) or exc.code in CONTENT_CODES
        text = str(exc) if isinstance(exc, _Skip) else exc.message
        note_failure(root, c.session, c.key, text, sha if content else None, content=content)
        log.info("자동 반영 못 함 %s/%s: %s", c.session, c.key, text)
        return {**item, "error": text}
    except Exception as exc:  # 파일 문제 등: 저장은 성공, 다음 지도 열기·저장 때 다시
        text = f"{type(exc).__name__}: {exc}"
        note_failure(root, c.session, c.key, text, None, content=False)
        log.warning("자동 반영 실패 %s/%s: %s", c.session, c.key, text)
        return {**item, "error": text}
    mode = str(result.get("mode", request.mode))
    word = {"new": "자동 추가", "merge": "합침", "update": "고침"}.get(mode, mode)
    log.info("%s %s/%s → %s", word, c.session, c.key, result["path"])
    for warning in result.get("warnings") or []:
        log.warning("자동 반영 %s/%s: %s", c.session, c.key, warning)
    return {**item, "id": result["id"], "mode": mode, "path": result["path"]}


def _free_id(root: Path, key: str) -> str:
    index = screen_index(Workspace.open(root))
    if key not in index:
        return key
    n = 2
    while True:
        suffix = f"_{n}"
        candidate = f"{key[: 64 - len(suffix)]}{suffix}"
        if candidate not in index and is_screen_key(candidate):
            return candidate
        n += 1


def _evaluator(daemon: Any) -> Any:
    from kookabug_daemon.methods.screens import evaluator_of

    return evaluator_of(daemon)


def _self_check(daemon: Any, screen: ScreenDef) -> None:
    """새로 반영할 후보: 판정 조건이 자기 대표 스크린샷에서 맞아야 한다(맞지 않으면 실패). 판정기가
    없거나 판정할 수 없으면 미룬다. 스크린샷이 없으면 확인 없이 반영한다."""
    if screen.shot is None:
        return
    try:
        evaluate = _evaluator(daemon)
    except Exception as exc:
        raise _Defer(f"판정기를 쓸 수 없어 다음에 다시 한다 ({type(exc).__name__})") from exc
    state = evaluate(screen, screen.shot.image, screen.shot.client_size)
    if state is None:
        raise _Defer("자기 대표 스크린샷에서 판정하지 못해 다음에 다시 한다")
    if state == "not_matched":
        raise _Skip("판정 조건이 자기 대표 스크린샷에서 맞지 않아 자동 반영하지 않았다")


def _norm(text: str) -> str:
    return "".join(text.split()).casefold()


def _ocr_all(screen: ScreenDef) -> list[Any]:
    return [c.ocr for c in screen.detect() if c.group == "all" and c.ocr is not None]


def _pairs(x: Any, y: Any) -> bool:
    ax, ay, aw, ah = x.rect
    bx, by, bw, bh = y.rect
    if ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay:
        return False
    ta, tb = _norm(x.text), _norm(y.text)
    return bool(ta and tb and (ta in tb or tb in ta))


def _text_evidence(a: ScreenDef, b: ScreenDef) -> bool:
    """두 화면의 OCR `all` 조건이 **모두** 상대 쪽에 짝(겹치는 rect + 서로 포함 글자)이 있는가
    (검수 1 Mid 4 — 공용 글자 한 쌍만으로는 근거가 아니다). OCR 조건이 없으면 거짓."""
    xs, ys = _ocr_all(a), _ocr_all(b)
    if not xs or not ys:
        return False
    return all(any(_pairs(x, y) for y in ys) for x in xs) and all(
        any(_pairs(x, y) for x in xs) for y in ys
    )


def same_rule(a: ScreenDef, b: ScreenDef, diff: float) -> bool:
    """판정 조건 상호 일치 말고 같은 화면 근거: 이미지 차이 ≤ `SAME_DIFF`, 또는 둘 다 화면(팝업
    아님)이고 OCR 글자 조건이 모두 짝."""
    if a.kind != b.kind:
        return False
    if diff <= SAME_DIFF:
        return True
    return a.kind == "screen" and _text_evidence(a, b)


def _compare(daemon: Any, screen: ScreenDef, others: Sequence[tuple[str, ScreenDef]]) -> Any:
    """(같은 화면 [(차이, ID)], 판정 못 한 것이 있었나)."""
    from kookabug_daemon.methods.screens import shot_diff

    root: Path = daemon.root
    assert screen.shot is not None
    try:
        evaluate = _evaluator(daemon)
    except Exception as exc:
        raise _Defer(f"판정기를 쓸 수 없어 다음에 다시 한다 ({type(exc).__name__})") from exc
    found: list[tuple[float, str]] = []
    undecided = False
    for sid, other in others:
        if other.shot is None or other.kind != screen.kind or not other.detect():
            continue
        diff = shot_diff(root, screen.shot.image, other.shot.image)
        if diff is None:
            # 가로세로 비율이 다르거나 상대 스크린샷을 못 읽는다 — 그 상대와는 같은 화면이 아니다
            # (미루면 그 kind의 새 화면이 영영 반영되지 않는다, 재검수 2 High)
            continue
        if not same_rule(screen, other, diff):
            continue
        there = evaluate(other, screen.shot.image, screen.shot.client_size)
        back = evaluate(screen, other.shot.image, other.shot.client_size)
        if there is None or back is None:
            undecided = True
            continue
        if there == "matched" and back == "matched":
            found.append((diff, sid))
    return found, undecided


def _confirmed(root: Path, only: str | None = None) -> list[tuple[str, ScreenDef]]:
    out: list[tuple[str, ScreenDef]] = []
    for sid, paths in sorted(screen_index(Workspace.open(root)).items()):
        if len(paths) != 1 or (only is not None and sid != only):
            continue
        try:
            out.append((sid, read_screen_file(root.joinpath(*paths[0].split("/")), paths[0])))
        except ScreenFileError:
            continue
    return out


def same_confirmed(daemon: Any, screen: ScreenDef) -> str | None:
    """이 후보와 같은 확정 화면 ID (없으면 None). 여럿이면 이미지 차이가 가장 작은 것, 같으면 ID
    순서 — 가장 비슷한 화면에 합친다. 같은 것이 없는데 판정하지 못한 확정 화면이 있으면 미룬다
    (`_Defer` — 판정 못 해 새 화면을 만들면 중복 카드가 굳는다, 검수 1 Low 1). 스크린샷이 없으면
    비교할 수 없어 None(새 화면)."""
    if screen.shot is None or not screen.detect():
        return None
    found, undecided = _compare(daemon, screen, _confirmed(daemon.root))
    if found:
        return min(found)[1]
    if undecided:
        raise _Defer("같은 화면인지 판정하지 못해 다음에 다시 한다")
    return None


def same_as(daemon: Any, screen: ScreenDef, screen_id: str) -> bool | None:
    """이 후보가 확정 화면 `screen_id`와 같은 화면인가 (저장 때 키 확인, 검수 1 High). 판정할 수
    없으면 None."""
    if screen.shot is None or not screen.detect():
        return None
    others = _confirmed(daemon.root, only=screen_id)
    if not others:
        return None
    try:
        found, undecided = _compare(daemon, screen, others)
    except _Defer:
        return None
    if found:
        return True
    return None if undecided else False
