"""UX15 재검수 2 High — 같은 화면 판정을 미루는 길 (daemon 없이, 판정기만 가짜):

- 같은 kind 확정 화면의 대표 스크린샷 비율이 다르거나 파일이 없으면 그 화면과는 같은 화면이 아니다
  (미루지 않는다) — 다른 화면 후보는 새 화면으로 반영된다 (검수 재현 `review_UX15_2_probe` 이전)
- 판정이 계속 None이면 `DEFER_LIMIT`번째부터 `retry` 실패로 기록해 지도 카드에 이유가 보인다
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from kb_testing.daemon import make_workspace
from kookabug_core.screen_map import build_map
from kookabug_daemon import screen_adopt

S1 = "20261117-050000-aaaa"
REL = f"screens/_explored/{S1}"


def png(root: Path, rel: str, w: int, h: int, value: int) -> None:
    path = root.joinpath(*rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, data = cv2.imencode(".png", np.full((h, w, 3), value, np.uint8))
    assert ok
    path.write_bytes(data.tobytes())


def write(root: Path, rel: str, doc: Any) -> None:
    path = root.joinpath(*rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def screen_doc(text: str, shot: str, size: list[int], session: str | None = None) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format": "kookabug.screen/1",
        "title": text,
        "kind": "screen",
        "detect": {"all": [{"ocr": {"rect": [0, 0, 0.2, 0.2], "text": text}}]},
        "shot": {"image": shot, "client_size": size, "scale": 1.0},
    }
    if session:
        doc["origin"] = {"kind": "explored", "session": session, "agent": "a",
                         "at": "2026-11-17T05:00:00Z"}  # fmt: skip
    return doc


def setup(root: Path, lobby_size: tuple[int, int] | None, shop_text: str = "상점") -> None:
    """확정 `lobby` + 끝난 세션의 후보 `shop`(64x36)."""
    if lobby_size is not None:
        png(root, "screens/lobby.shot.png", *lobby_size, 10)
    write(root, "screens/lobby.screen.json", screen_doc("로비", "screens/lobby.shot.png", [64, 40]))
    write(root, f"{REL}/explore.json", {
        "format": "kookabug.explore/0", "id": S1, "title": "t", "agent": {"id": "a"},
        "started_at": "2026-11-17T05:00:00Z", "ended_at": "2026-11-17T05:01:00Z", "status": "ended",
        "steps": 1, "max_steps": 10, "approvals": [], "promoted": {},
    })  # fmt: skip
    png(root, f"{REL}/shop.shot.png", 64, 36, 200)
    write(
        root, f"{REL}/shop.screen.json", screen_doc(shop_text, f"{REL}/shop.shot.png", [64, 36], S1)
    )


def own_shot_only(_daemon: Any) -> Any:
    """자기 대표 스크린샷이면 matched, 아니면 not_matched (실제 OCR이어도 비율이 다르면 그 전에
    갈린다)."""

    def evaluate(screen: Any, shot: str, size: Any) -> str:
        return "matched" if screen.shot is not None and screen.shot.image == shot else "not_matched"

    return evaluate


@pytest.mark.parametrize("lobby_size", [(64, 40), None], ids=["other_ratio", "shot_missing"])
def test_other_ratio_or_missing_shot_is_not_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lobby_size: tuple[int, int] | None
) -> None:
    root = make_workspace(tmp_path / "ws")
    setup(root, lobby_size)
    monkeypatch.setattr(screen_adopt, "_evaluator", own_shot_only)
    done = screen_adopt.adopt_backlog(SimpleNamespace(root=root))
    assert done == [{"session": S1, "key": "shop", "id": "shop", "mode": "new",
                     "path": "screens/shop.screen.json"}]  # fmt: skip
    assert (root / "screens" / "shop.screen.json").is_file()


def test_repeated_defer_shows_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """판정이 계속 None(OCR 실패 등)이면 처음엔 기록 없이 미루고, `DEFER_LIMIT`번째부터 카드에
    이유."""
    root = make_workspace(tmp_path / "ws")
    setup(root, (64, 36))  # 같은 비율: 판정까지 간다
    monkeypatch.setattr(screen_adopt, "_evaluator", lambda _d: lambda *_a: None)
    daemon = SimpleNamespace(root=root)
    record = root / REL / "explore.json"
    for n in range(1, screen_adopt.DEFER_LIMIT):
        assert screen_adopt.adopt_backlog(daemon)[0]["error"].endswith("다음에 다시 한다")
        assert "adopted" not in json.loads(record.read_text(encoding="utf-8")), n
    screen_adopt.adopt_backlog(daemon)
    entry = json.loads(record.read_text(encoding="utf-8"))["adopted"]["shop"]
    assert entry["error_kind"] == "retry" and "failed_sha" not in entry
    card = next(s for s in build_map(root, use_cache=False)["screens"] if s.get("key") == "shop")
    assert card["adopt_error_kind"] == "retry" and "다음에 다시" in card["adopt_error"]
    # retry라 다음 지도 열기에도 다시 한다 — 판정기가 돌아오면 반영된다
    monkeypatch.setattr(screen_adopt, "_evaluator", own_shot_only)
    assert screen_adopt.adopt_backlog(daemon)[0]["id"] == "shop"
    entry = json.loads(record.read_text(encoding="utf-8"))["adopted"]["shop"]
    assert "error" not in entry and entry["mode"] == "new"
