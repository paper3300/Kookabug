"""UX15 검수 1 반영 — 자동 반영 거래(`screen_promote.adopt`): 다른 ID로 반영된 키의 `to` 고치기가
사람·다른 세션 이동을 건드리지 않는다(High b), 같은 키 재저장이 사람이 고친 target·스크린샷을 덮지
않는다(Mid 1), 실패 종류별 기록(Mid 2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from helpers.graphs import make_workspace, write_json
from test_screen_adopt_ux15 import S1, S2, candidate, confirmed, go, record, session

from kookabug_core.screen_map import build_map
from kookabug_core.screen_promote import note_failure

CANCEL = {"click": {"element": "cancel"}}
CANCEL_EL = {"name": "cancel", "kind": "button", "rect": [0.3, 0.6, 0.1, 0.05]}


def test_auto_rename_keeps_human_and_other_session_moves(tmp_path: Path) -> None:
    """검수 1 재현(review_UX15_1_probe) 이전: 다른 세션이 확정 ID와 같은 키(title)로 다른 화면을
    `title_2`로 반영해도, 합친 확정 화면의 사람 이동·다른 세션도 낸 이동은 그대로이고, 그 세션만 낸
    `to: title` 이동은 고치지 않고 `to: title_2` 이동을 더한다."""
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    session(root, S2)
    enter = {"via": {"key": "enter"}, "to": "title", "status": "tried"}
    esc = {"via": {"key": "esc"}, "to": "title", "status": "tried"}
    candidate(root, S1, "title")
    candidate(
        root,
        S1,
        "login_popup",
        kind="popup",
        elements=[CANCEL_EL],
        moves=[{"via": CANCEL, "to": "title", "status": "tried"}, enter],
    )
    go(root, S1, "title")
    go(root, S1, "login_popup")
    # 사람이 확정 팝업의 취소 이동에 설명을 붙였다 (사람이 고친 이동)
    doc = confirmed(root, "login_popup")
    human = {"via": CANCEL, "to": "title", "status": "tried", "note": "사람: 취소는 타이틀로"}
    doc["moves"] = [human, enter]
    write_json(root, "screens/login_popup.screen.json", doc)
    # 둘째 세션: 같은 팝업(합치기, 이 세션만 낸 esc 이동) + 'title' 키로 다른 화면
    candidate(
        root,
        S2,
        "login_popup_b",
        kind="popup",
        elements=[CANCEL_EL],
        moves=[{"via": CANCEL, "to": "title", "status": "tried"}, enter, esc],
    )
    candidate(root, S2, "title", title="로그인 뒤 타이틀")
    go(root, S2, "login_popup_b", "merge", "login_popup")
    go(root, S2, "title", "new", "title_2")  # 옛·동시 세션에서만 남는 갈래 (저장은 이제 막는다)
    moves = confirmed(root, "login_popup")["moves"]
    assert human in moves, moves  # 사람 이동 그대로
    assert enter in moves and {**enter, "to": "title_2"} not in moves  # 첫 세션도 낸 이동 그대로
    assert esc in moves and {**esc, "to": "title_2"} in moves  # 이 세션만 낸 이동: 더한다
    assert not any(m["via"] == CANCEL and m["to"] == "title_2" for m in moves)
    # 같은 입력(esc)이 두 도착 — 지도의 갈래 표시로 보인다
    built = build_map(root, use_cache=False)
    branches = {e["to"]: e.get("branch") for e in built["edges"] if e["label"] == "키 esc"}
    assert branches == {"title": "unexplained", "title_2": "unexplained"}


def _png(root: Path, sid: str, key: str, data: bytes) -> None:
    (root / "screens" / "_explored" / sid / "targets" / key / "1.png").write_bytes(data)


def test_update_keeps_human_edited_target_files(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    candidate(root, S1, "lobby")
    go(root, S1, "lobby")
    files = record(root, S1)["adopted"]["lobby"]["files"]
    target = "targets/screens/lobby/1.target.json"
    image = "targets/screens/lobby/1.png"
    assert set(files) == {target, image}
    # 사람이 target 편집기로 판정 영역·임계값을 고쳤다
    human = {"format": "kookabug.target/0", "image": "1.png", "threshold": 0.95}
    write_json(root, target, human)
    # 같은 세션이 같은 키를 다시 저장: 제목과 crop이 바뀌었다
    candidate(root, S1, "lobby", title="로비")
    _png(root, S1, "lobby", b"\x89PNG\r\n\x1a\n" + b"new-crop")
    result = go(root, S1, "lobby", "merge", "lobby")
    assert result["mode"] == "update"
    assert confirmed(root, "lobby")["title"] == "로비"
    assert json.loads((root / target).read_text(encoding="utf-8")) == human  # 사람 수정본 그대로
    assert (
        (root / image).read_bytes().endswith(b"new-crop")
    )  # 자동 반영이 쓴 그대로였던 파일은 바꿈
    assert any("덮지 않았다" in w for w in result["warnings"])
    # 다음 재저장도 그 파일은 덮지 않는다 (기록은 옛 sha 그대로)
    candidate(root, S1, "lobby", title="로비 2")
    go(root, S1, "lobby", "merge", "lobby")
    assert json.loads((root / target).read_text(encoding="utf-8")) == human


def test_note_failure_kinds(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    note_failure(root, S1, "shop", "판정 조건이 없다", "aaa", content=True)
    entry: dict[str, Any] = record(root, S1)["adopted"]["shop"]
    assert (entry["error_kind"], entry["failed_sha"]) == ("content", "aaa")
    note_failure(root, S1, "shop", "잠김", "bbb", content=False)
    entry = record(root, S1)["adopted"]["shop"]
    assert entry["error_kind"] == "retry" and "failed_sha" not in entry
    # 지도: 카드에 실패 종류
    candidate(root, S1, "shop")
    card = next(s for s in build_map(root, use_cache=False)["screens"] if s.get("key") == "shop")
    assert (card["adopt_error"], card["adopt_error_kind"]) == ("잠김", "retry")
