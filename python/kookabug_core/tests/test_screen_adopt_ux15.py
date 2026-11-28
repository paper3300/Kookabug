"""UX15 — 화면 자동 반영 거래(`screen_promote.adopt`)와 지도 계산(B 시작점·C 점=요소·E 도착 여럿).

daemon 없이 파일로 본다 (같은 화면 판정·저장 흐름은 daemon 검사 `test_ux15_map.py`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from helpers.graphs import make_workspace, write_json

from kookabug_core.screen_map import build_map
from kookabug_core.screen_promote import PromoteRequest, adopt

S1 = "20261117-050000-aaaa"
S2 = "20261117-060000-bbbb"
PNG = b"\x89PNG\r\n\x1a\n" + b"crop"


def at(n: int) -> str:
    return f"2026-11-17T05:{n:02d}:00Z"


def session(root: Path, sid: str) -> None:
    write_json(
        root,
        f"screens/_explored/{sid}/explore.json",
        {
            "format": "kookabug.explore/0",
            "id": sid,
            "title": "탐색",
            "agent": {"id": "a"},
            "started_at": at(0),
            "ended_at": at(1),
            "status": "ended",
            "steps": 1,
            "max_steps": 10,
            "approvals": [],
            "promoted": {},
        },
    )


def candidate(root: Path, sid: str, key: str, **body: Any) -> None:
    rel = f"screens/_explored/{sid}"
    target = f"{rel}/targets/{key}/1.target.json"
    write_json(root, target, {"format": "kookabug.target/0", "image": "1.png"})
    (root / rel / "targets" / key / "1.png").write_bytes(PNG)
    doc = {
        "format": "kookabug.screen/1",
        "title": key,
        "kind": "screen",
        "detect": {"all": [{"$target": target}]},
        "origin": {"kind": "explored", "session": sid, "agent": "a", "at": at(2)},
        **body,
    }
    write_json(root, f"{rel}/{key}.screen.json", doc)


def confirmed(root: Path, sid: str) -> dict[str, Any]:
    return json.loads((root / "screens" / f"{sid}.screen.json").read_text(encoding="utf-8"))


def record(root: Path, sid: str) -> dict[str, Any]:
    path = root / "screens" / "_explored" / sid / "explore.json"
    return json.loads(path.read_text(encoding="utf-8"))


def go(root: Path, sid: str, key: str, mode: str = "new", id: str | None = None) -> dict[str, Any]:
    return adopt(root, PromoteRequest(sid, key, mode=mode, id=id, auto=True))  # type: ignore[arg-type]


START = {"name": "start", "kind": "button", "rect": [0.4, 0.6, 0.2, 0.1]}
UNTRIED_START = {"via": {"click": {"element": "start"}}, "to": None, "status": "untried"}
HUMAN = {"via": {"key": "escape"}, "to": None, "status": "untried", "note": "사람이 씀"}


def test_adopt_new_keeps_candidate_and_records(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    candidate(root, S1, "title", elements=[START], moves=[UNTRIED_START])
    result = go(root, S1, "title")
    assert result["id"] == "title" and result["mode"] == "new"
    assert result["path"] == "screens/title.screen.json"
    # 후보 원본은 남는다 (되돌릴 근거)
    assert (root / "screens" / "_explored" / S1 / "title.screen.json").is_file()
    assert (root / "targets" / "screens" / "title" / "1.target.json").is_file()
    rec = record(root, S1)
    assert rec["promoted"] == {"title": "title"}
    assert rec["adopted"]["title"]["mode"] == "new" and rec["adopted"]["title"]["id"] == "title"
    # 지도: 후보 카드는 그리지 않고 확정 카드에 자동 반영 표시
    built = build_map(root, use_cache=False)
    assert [s["node"] for s in built["screens"]] == ["title"]
    assert built["screens"][0]["auto"] == [{"session": S1, "key": "title", "mode": "new"}]
    # 바뀐 것이 없으면 다시 해도 같은 바이트
    before = (root / "screens" / "title.screen.json").read_bytes()
    assert go(root, S1, "title", "merge", "title")["mode"] == "update"
    assert (root / "screens" / "title.screen.json").read_bytes() == before


def test_merge_adds_only_and_keeps_human_moves(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    session(root, S2)
    candidate(root, S1, "title", elements=[START], moves=[UNTRIED_START])
    go(root, S1, "title")
    # 사람이 확정 화면에 이동을 더하고 제목을 고쳤다
    doc = confirmed(root, "title")
    doc["moves"].append(HUMAN)
    doc["title"] = "사람 제목"
    write_json(root, "screens/title.screen.json", doc)
    # 다른 세션의 같은 화면: 그 길을 가 봤다 (도착은 그 세션 키)
    candidate(
        root,
        S2,
        "title_b",
        title="다른 제목",
        elements=[START, {"name": "logo", "kind": "text", "rect": [0, 0, 0.1, 0.1]}],
        moves=[{"via": {"click": {"element": "start"}}, "to": "login", "status": "tried"}],
    )
    candidate(
        root, S2, "login", moves=[{"via": {"key": "esc"}, "to": "title_b", "status": "tried"}]
    )
    assert go(root, S2, "title_b", "merge", "title")["mode"] == "merge"
    doc = confirmed(root, "title")
    assert doc["title"] == "사람 제목"  # 확정 화면 값 유지
    assert [e["name"] for e in doc["elements"]] == ["start", "logo"]  # 요소 합집합
    assert HUMAN in doc["moves"]  # 사람이 쓴 이동은 그대로
    assert UNTRIED_START not in doc["moves"]  # 가 본 길이 생긴 도착 없는 untried는 없앤다
    assert {"via": {"click": {"element": "start"}}, "to": "login", "status": "tried"} in doc[
        "moves"
    ]
    # 그 세션 로그인을 반영하면 출발 키 title_b는 title로 풀린다
    go(root, S2, "login")
    assert confirmed(root, "login")["moves"] == [
        {"via": {"key": "esc"}, "to": "title", "status": "tried"}
    ]
    # 첫 세션 후보를 다시 반영해도 untried가 되살아나지 않는다 (가 본 길이 이긴다)
    candidate(root, S1, "title", elements=[START], moves=[UNTRIED_START], description="다시")
    assert go(root, S1, "title", "merge", "title")["mode"] == "merge"  # 다른 세션이 고쳐 owner 아님
    doc = confirmed(root, "title")
    assert UNTRIED_START not in doc["moves"] and HUMAN in doc["moves"]
    assert doc.get("description") == "다시"  # 비어 있던 것만 채운다


def test_owner_update_and_withdrawn_moves(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    moved = {"via": {"key": "f1"}, "to": "shop", "status": "tried"}
    candidate(
        root, S1, "lobby", moves=[moved, {"via": {"key": "f2"}, "to": "bag", "status": "tried"}]
    )
    go(root, S1, "lobby")
    # 같은 세션이 같은 키를 다시 저장: 제목을 고치고 f1 이동을 다른 카드로 옮겼다
    candidate(
        root,
        S1,
        "lobby",
        title="로비",
        moves=[{"via": {"key": "f2"}, "to": "bag", "status": "tried"}],
    )
    assert go(root, S1, "lobby", "merge", "lobby")["mode"] == "update"
    doc = confirmed(root, "lobby")
    assert doc["title"] == "로비"
    assert moved not in doc["moves"]  # 후보에서 빠진 이동은 확정 화면에서도 뺀다


def test_point_click_folds_into_element_click(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    confirm = {"name": "confirm", "kind": "button", "rect": [0.5, 0.55, 0.13, 0.04]}
    candidate(
        root,
        S1,
        "popup",
        kind="popup",
        elements=[confirm],
        moves=[
            {"via": {"click": {"point": [0.5678, 0.5703]}}, "to": "logged", "status": "tried"},
            {
                "via": {"click": {"element": "confirm"}},
                "to": "logged",
                "status": "tried",
                "note": "로그인",
            },
        ],
    )
    go(root, S1, "popup")
    assert confirmed(root, "popup")["moves"] == [
        {
            "via": {"click": {"element": "confirm"}},
            "to": "logged",
            "status": "tried",
            "note": "로그인",
        }
    ]


# ---------------------------------------------------------------- 지도 계산


def screen(root: Path, sid: str, n: int, moves: list[Any], elements: list[Any] = ()) -> None:  # type: ignore[assignment]
    write_json(
        root,
        f"screens/{sid}.screen.json",
        {
            "format": "kookabug.screen/1",
            "title": sid,
            "detect": {"all": [{"ocr": {"rect": [0, 0, 0.1, 0.1], "text": sid}}]},
            "elements": list(elements),
            "moves": moves,
            "origin": {"kind": "explored", "session": S1, "at": at(n)},
        },
    )


def test_map_start_point_folding_and_branches(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    confirm = {"name": "confirm", "kind": "button", "rect": [0.5, 0.55, 0.13, 0.04]}
    point = [0.5678, 0.5703]
    # 고립 카드(가장 이르다)·인트로 → 타이틀 → 팝업 → (같은 입력이 두 곳)
    screen(root, "lonely", 1, [])
    screen(root, "intro", 2, [{"via": {"wait": {}}, "to": "title", "status": "tried"}])
    screen(root, "title", 3, [{"via": {"key": "enter"}, "to": "popup", "status": "tried"}])
    screen(
        root,
        "popup",
        4,
        [
            {"via": {"click": {"element": "confirm"}}, "to": "logged", "status": "tried"},
            {"via": {"click": {"point": point}}, "to": "logged", "status": "tried"},
            {"via": {"click": {"point": point}}, "to": "title", "status": "tried"},
        ],
        [confirm],
    )
    screen(root, "logged", 5, [])
    built = build_map(root, use_cache=False)
    assert built["start"] == "intro"  # B: 들어오는 tried 없고 나가는 tried 있는 가장 이른 카드
    out = [e for e in built["edges"] if e["from"] == "popup"]
    # C: 점(요소 안) → logged는 요소 이동에 합친다
    assert sorted((e["label"], e["to"], e.get("merged")) for e in out) == [
        ("confirm", "logged", 1),
        ("점 클릭", "title", None),
    ]
    # E: 같은 입력(요소 안 점)이 두 곳으로 — 설명 없는 갈래
    assert {e["branch"] for e in out} == {"unexplained"}
    cards = {s["node"]: s for s in built["screens"]}
    assert cards["popup"]["branches"] == 1 and "branches" not in cards["title"]


def test_map_branch_with_notes_is_weak(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    screen(
        root,
        "logged",
        1,
        [
            {
                "via": {"click": {"element": "touch"}},
                "to": "select",
                "status": "tried",
                "note": "캐릭터가 있는 계정",
            },
            {
                "via": {"click": {"element": "touch"}},
                "to": "create",
                "status": "tried",
                "note": "캐릭터가 없는 계정",
            },
        ],
        [{"name": "touch", "kind": "button", "rect": [0.2, 0.4, 0.4, 0.3]}],
    )
    screen(root, "select", 2, [])
    screen(root, "create", 3, [])
    built = build_map(root, use_cache=False)
    assert {e["branch"] for e in built["edges"]} == {"noted"}
    assert all("branches" not in s for s in built["screens"])


def test_map_start_with_candidates_only(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws").root
    session(root, S1)
    candidate(root, S1, "lonely")
    candidate(root, S1, "intro", moves=[{"via": {"wait": {}}, "to": "title", "status": "tried"}])
    candidate(root, S1, "title")
    built = build_map(root, use_cache=False)
    assert built["start"] == f"x:{S1}/intro"
