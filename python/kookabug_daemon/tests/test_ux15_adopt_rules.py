"""UX15 검수 1 반영 — 자동 반영 규칙 (daemon 없이):

- Mid 4: 글자 근거는 OCR `all` 조건이 모두 짝일 때만, 팝업은 늘 이미지 차이로 가른다
- Low 1: 판정기를 못 쓰면 기록 없이 미룬다 (새 화면을 만들지 않는다)
- Mid 3: 할 일 없는 지도 열기는 카드를 파싱하지 않고, 두 번째부터는 세션 폴더 stat만 본다
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kb_testing.daemon import make_workspace
from kookabug_core.screens import ScreenDef, parse_screen
from kookabug_daemon import screen_adopt
from kookabug_daemon.screen_adopt import adopt_backlog, adopt_session, same_rule


def screen(kind: str, *texts: tuple[list[float], str]) -> ScreenDef:
    doc = {
        "format": "kookabug.screen/1",
        "kind": kind,
        "detect": {"all": [{"ocr": {"rect": rect, "text": text}} for rect, text in texts]},
    }
    return parse_screen(doc, f"screens/{kind}.screen.json")


HEAD = [0.4, 0.3, 0.2, 0.05]
BODY = [0.3, 0.4, 0.4, 0.1]


def test_text_evidence_needs_every_condition_paired() -> None:
    # 배경이 움직이는 같은 화면: 같은 자리 글자가 서로 포함 → 이미지 차이가 커도 같은 화면
    a = screen("screen", (HEAD, "화면을 터치하여 월드에 접속하세요"))
    b = screen("screen", ([0.39, 0.3, 0.25, 0.05], "월드에 접속"))
    assert same_rule(a, b, 0.26)
    # 공용 글자 한 쌍만 맞고 다른 조건은 짝이 없다 → 이미지 차이로 가른다
    c = screen("screen", (HEAD, "알림"), (BODY, "상점"))
    d = screen("screen", (HEAD, "알림"), (BODY, "가방"))
    assert not same_rule(c, d, 0.02)
    assert same_rule(c, d, 0.004)


def test_popups_with_common_text_need_image_diff() -> None:
    """같은 틀·공용 글자(알림)만 판정 조건인 서로 다른 팝업은 합치지 않는다."""
    a = screen("popup", (HEAD, "알림"))
    b = screen("popup", (HEAD, "알림"))
    assert not same_rule(a, b, 0.008)  # 실측 서로 다른 팝업끼리 0.75~0.9%
    assert same_rule(a, b, 0.0)
    assert not same_rule(a, screen("screen", (HEAD, "알림")), 0.0)  # kind가 다르다


S = "20261117-050000-aaaa"
PNG = b"\x89PNG\r\n\x1a\n" + b"crop"


def _write(root: Path, rel: str, data: Any) -> Path:
    path = root.joinpath(*rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(body)
    return path


def _session(root: Path, sid: str, adopted: dict[str, Any] | None = None) -> None:
    doc: dict[str, Any] = {
        "format": "kookabug.explore/0",
        "id": sid,
        "title": "t",
        "agent": {"id": "a"},
        "started_at": "2026-11-17T05:00:00Z",
        "status": "ended",
        "steps": 1,
        "max_steps": 10,
        "promoted": {k: k for k in adopted or {}},
    }
    if adopted:
        doc["adopted"] = adopted
    _write(root, f"screens/_explored/{sid}/explore.json", doc)


def _card(root: Path, sid: str, key: str) -> str:
    rel = f"screens/_explored/{sid}"
    _write(
        root,
        f"{rel}/targets/{key}/1.target.json",
        {"format": "kookabug.target/0", "image": "1.png"},
    )
    _write(root, f"{rel}/targets/{key}/1.png", PNG)
    _write(root, f"{rel}/{key}.shot.png", PNG)
    path = _write(
        root,
        f"{rel}/{key}.screen.json",
        {
            "format": "kookabug.screen/1",
            "title": key,
            "detect": {"all": [{"$target": f"{rel}/targets/{key}/1.target.json"}]},
            "shot": {"image": f"{rel}/{key}.shot.png", "client_size": [100, 80], "scale": 1},
            "origin": {"kind": "explored", "session": sid},
        },
    )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_undecidable_is_deferred_without_record(tmp_path: Path) -> None:
    root = make_workspace(tmp_path / "ws")
    _session(root, S)
    _card(root, S, "title")
    daemon = SimpleNamespace(root=root)  # 판정기(OCR 엔진)가 없다
    done = adopt_session(daemon, S)
    assert [i["key"] for i in done] == ["title"] and "다음에 다시" in done[0]["error"]
    record = json.loads((root / "screens/_explored" / S / "explore.json").read_text("utf-8"))
    assert "adopted" not in record and record["promoted"] == {}
    assert not (root / "screens" / "title.screen.json").exists()


def test_idle_map_open_reads_no_cards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_workspace(tmp_path / "ws")
    sessions = [f"20261117-05{n:04d}-aaaa" for n in range(40)]
    for sid in sessions:
        adopted = {}
        for k in range(8):
            key = f"s{k}"
            adopted[key] = {"id": key, "mode": "new", "card_sha": _card(root, sid, key), "at": "x"}
        _session(root, sid, adopted)
    parsed: list[str] = []
    records: list[str] = []
    real_read, real_record = screen_adopt.read_screen_file, screen_adopt._record  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        screen_adopt, "read_screen_file", lambda p, r: parsed.append(r) or real_read(p, r)
    )
    monkeypatch.setattr(
        screen_adopt, "_record", lambda root, s: records.append(s) or real_record(root, s)
    )
    daemon = SimpleNamespace(root=root)
    started = time.perf_counter()
    assert adopt_backlog(daemon) == []
    first = time.perf_counter() - started
    assert parsed == [] and len(records) == len(sessions)  # 카드는 sha만, 파싱 없음
    records.clear()
    started = time.perf_counter()
    assert adopt_backlog(daemon) == []
    second = time.perf_counter() - started
    assert parsed == [] and records == []  # 두 번째: 세션 폴더 stat만
    assert second < max(first, 0.05) * 2  # 시간은 여유 크게 (측정값은 보고서)
    # 카드가 바뀐 세션만 다시 본다
    _write(root, f"screens/_explored/{sessions[3]}/s1.screen.json", {"format": "kookabug.screen/1"})
    adopt_backlog(daemon)
    assert set(records) == {sessions[3]}
