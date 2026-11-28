"""UX14 B — `test_account.create`(`kb_test_account_create`): Agent가 테스트 계정 값을 직접 만든다.

실제 daemon + 작업 토큰 연결 + 가짜 자격 증명 저장소(`Daemon.credential_store`).
- 키마다 새 값(접두어 + 날짜 + 무작위)을 저장하고 돌려준다. 이미 있으면 `exists`, `replace`면 바꿈
- 팀 정책을 끄면 `policy_denied`(사람에게 질문 안내)
- 만든 키를 묻는 열린 계정 질문은 Agent 답으로 닫힌다, 다른 질문은 그대로
- 활동 기록에 키 이름만 남는다(값 없음)
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from kb_testing.daemon import ThreadDaemon
from kb_testing.proc import wait_until
from kb_testing.sample_game import copy_example_workspace
from kookabug_core.agent_job import jobdir
from kookabug_core.workspace import ensure_workspace_id
from kookabug_daemon.client import DaemonClient, DaemonError
from kookabug_daemon.methods.accounts import make_value

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]


class FakeStore:
    """자격 증명 관리자 대역 (`keys`·`read`·`write`)."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def keys(self, workspace_id: str) -> list[str]:
        return sorted(k for (w, k) in self.values if w == workspace_id)

    def read(self, workspace_id: str, key: str) -> str | None:
        return self.values.get((workspace_id, key))

    def write(self, workspace_id: str, key: str, value: str) -> None:
        self.values[(workspace_id, key)] = value


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = copy_example_workspace(tmp_path)
    local = root / ".kookabug" / "local.json"
    local.parent.mkdir(exist_ok=True)
    local.write_text(
        json.dumps({"format": "kookabug.local/0", "permissions": {"preset": "curator"}}), "utf-8"
    )
    # 워크스페이스 ID는 사람 쪽(마법사·비밀값 등록)이 만든다 — Agent 도구는 만들지 않는다
    ensure_workspace_id(root)
    return root


@pytest.fixture
def daemon(ws: Path) -> Iterator[tuple[ThreadDaemon, FakeStore]]:
    store = FakeStore()
    with ThreadDaemon(ws) as d:
        d.daemon.credential_store = store
        yield d, store


def _job(d: ThreadDaemon, ws: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    job = d.begin_job({"playbook": "entry"})
    (ws / jobdir.JOBS_DIR / job["job"]).mkdir(parents=True, exist_ok=True)
    agent = {
        "kind": "agent",
        "name": "mcp",
        "version": "0",
        "id": job["agent_id"],
        "job_token": job["token"],
    }
    return job, agent


def _ask(conn: DaemonClient, rid: str, item: dict[str, Any]) -> str:
    doc = conn.call("knowledge.get", {"file": "unknowns"}).get("doc") or {}
    op = {
        "op": "add",
        "file": "unknowns",
        "base_revision": int(doc.get("revision", 0)),
        "item": item,
    }
    conn.call("knowledge.apply", {"request_id": rid, "ops": [op]}, timeout=60)
    return str(conn.call("knowledge.get", {"file": "unknowns"})["doc"]["unknowns"][-1]["id"])


def _refused(conn: DaemonClient, params: dict[str, Any]) -> DaemonError:
    with pytest.raises(DaemonError) as caught:
        conn.call("test_account.create", params, timeout=60)
    return caught.value


LOGIN = {
    "question": "로그인 팝업에서 테스트 계정이 필요해요",
    "human_only": True,
    "blocks": [],
    "how": "등록",
    "kind": "credential",
    "secret_keys": ["login.id", "login.password"],
    "optional_keys": ["login.password"],
}


def test_make_value_shape() -> None:
    today = datetime(2026, 11, 17)
    value = make_value({}, today)
    assert re.fullmatch(r"kb1117[a-z0-9]{8}", value)
    assert make_value({}, today) != value  # 무작위
    short = make_value({"max_length": 6}, today)
    assert len(short) == 6 and re.fullmatch(r"[a-z0-9]{6}", short)
    digits = make_value({"charset": "digits", "max_length": 10}, today)
    assert re.fullmatch(r"1117\d{6}", digits)
    letters = make_value({"charset": "lower", "prefix": "QA-x"}, today)
    assert re.fullmatch(r"x[a-z]{8}", letters)  # 글자 종류에 없는 접두어 글자는 뺀다, 날짜 없음


def test_create_stores_values_and_closes_question(
    daemon: tuple[ThreadDaemon, FakeStore], ws: Path
) -> None:
    d, store = daemon
    job, agent = _job(d, ws)
    with d.client(agent) as conn, d.client() as ui:
        uid = _ask(conn, "q1", LOGIN)
        other = _ask(conn, "q2", {**LOGIN, "secret_keys": ["admin.id"], "optional_keys": []})
        made = conn.call(
            "test_account.create",
            {"keys": [{"key": "login.id", "max_length": 12}]},
            call=1,
            timeout=60,
        )
        (account,) = made["accounts"]
        assert account["key"] == "login.id" and account["replaced"] is False
        assert len(account["value"]) == 12 and account["value"].startswith("kb")
        wid = json.loads((ws / "kookabug.json").read_text("utf-8"))["id"]
        assert store.read(wid, "login.id") == account["value"]
        # 열린 계정 질문(아이디 필수·비밀번호 선택)이 Agent 답으로 닫혔다, 다른 키 질문은 그대로
        assert made["answered"] == [uid]
        item = ui.call("knowledge.get", {"file": "unknowns", "id": uid})["item"]
        assert item["state"] == "answered" and item["answer"]["by"] == "agent"
        assert account["value"] not in json.dumps(item)
        rest = ui.call("knowledge.get", {"file": "unknowns", "id": other})["item"]
        assert rest["state"] == "open"
        # 이미 있으면 exists (아무것도 바꾸지 않음), replace면 새 값
        assert _refused(conn, {"keys": [{"key": "login.id"}]}).kind == "exists"
        assert store.read(wid, "login.id") == account["value"]
        again = conn.call(
            "test_account.create", {"keys": [{"key": "login.id"}], "replace": True}, call=2
        )
        assert again["accounts"][0]["replaced"] is True
        assert store.read(wid, "login.id") == again["accounts"][0]["value"] != account["value"]

        # 활동 기록: 키 이름만, 바꾼 것은 "(바꿈)" (값은 없다)
        def rows() -> list[dict[str, Any]]:
            entries = ui.call("jobs.activity", {"job": job["job"]})["entries"]
            return [e for e in entries if e["tool"] == "kb_test_account_create"]

        wait_until(lambda: len(rows()) == 3, timeout=15)
        assert [(r["result"], r["target"]) for r in rows()] == [
            ("ok", "login.id"),
            ("exists", "login.id"),
            ("ok", "login.id (바꿈)"),
        ]
    activity = (ws / jobdir.JOBS_DIR / job["job"] / "activity.jsonl").read_text("utf-8")
    assert account["value"] not in activity and again["accounts"][0]["value"] not in activity


def test_policy_off_refuses(daemon: tuple[ThreadDaemon, FakeStore], ws: Path) -> None:
    d, store = daemon
    config = json.loads((ws / "kookabug.json").read_text("utf-8"))
    config["automation"] = {
        "format": "kookabug.automation/0",
        "test_accounts": {"self_create": False},
    }
    (ws / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")
    _, agent = _job(d, ws)
    with d.client(agent) as conn:
        info = conn.call("project.qa_info", {})
        assert info["automation"]["test_accounts"] == {"self_create": False}
        error = _refused(conn, {"keys": [{"key": "login.id"}]})
        assert error.kind == "policy_denied" and "계정 질문" in error.message
    assert store.values == {}


def test_no_workspace_id_refuses_without_touching_policy(
    daemon: tuple[ThreadDaemon, FakeStore], ws: Path
) -> None:
    """검수 1 Low: ID가 없으면 Agent 도구는 `kookabug.json`에 쓰지 않고 거부한다."""
    d, store = daemon
    config = json.loads((ws / "kookabug.json").read_text("utf-8"))
    config.pop("id")
    (ws / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")
    before = (ws / "kookabug.json").read_bytes()
    _, agent = _job(d, ws)
    with d.client(agent) as conn:
        error = _refused(conn, {"keys": [{"key": "login.id"}]})
        assert error.kind == "policy_denied" and "ID" in error.message
    assert (ws / "kookabug.json").read_bytes() == before
    assert store.values == {}


def test_policy_shown_on_by_default(daemon: tuple[ThreadDaemon, FakeStore], ws: Path) -> None:
    d, _ = daemon
    _, agent = _job(d, ws)
    with d.client(agent) as conn:
        info = conn.call("project.qa_info", {})
        assert info["automation"]["test_accounts"] == {"self_create": True}
