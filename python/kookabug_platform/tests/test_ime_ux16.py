"""UX16 2라운드 B: `method: keys` 직전 대상 창 입력기 상태 읽기 (가짜 응답 — 바꾸지 않는다)."""

from __future__ import annotations

from kookabug_platform.ime import HANGUL_WARNING, hangul_mode, keys_warning

GETCONVERSIONMODE = 0x0001
GETOPENSTATUS = 0x0005


class FakeIme:
    """IME 창 조회와 `WM_IME_CONTROL` 답 (명령 → 답, None이면 시간 초과·실패)."""

    def __init__(self, ime: int | None, answers: dict[int, int | None]) -> None:
        self.ime = ime
        self.answers = answers
        self.asked: list[tuple[int, int, int]] = []

    def ime_window(self, hwnd: int) -> int | None:
        return self.ime

    def ime_query(self, ime_hwnd: int, command: int, timeout_ms: int) -> int | None:
        self.asked.append((ime_hwnd, command, timeout_ms))
        return self.answers.get(command)


def test_hangul_mode_warns() -> None:
    api = FakeIme(0x55, {GETOPENSTATUS: 1, GETCONVERSIONMODE: 0x0001 | 0x0008})
    assert hangul_mode(0x10, api) is True
    assert keys_warning(0x10, api) == HANGUL_WARNING
    assert "한글 모드" in HANGUL_WARNING and "화면 확인" in HANGUL_WARNING
    # 읽기만: 묻는 것은 열림 상태·변환 모드 두 가지뿐 (상태를 바꾸는 명령 없음), 짧은 시간 제한
    assert {c for _, c, _ in api.asked} <= {GETOPENSTATUS, GETCONVERSIONMODE}
    assert all(ime == 0x55 and 0 < t <= 500 for ime, _, t in api.asked)


def test_english_or_closed_is_quiet() -> None:
    assert hangul_mode(1, FakeIme(2, {GETOPENSTATUS: 1, GETCONVERSIONMODE: 0})) is False
    closed = FakeIme(2, {GETOPENSTATUS: 0, GETCONVERSIONMODE: 1})
    assert hangul_mode(1, closed) is False
    assert keys_warning(1, closed) is None


def test_unreadable_is_quiet() -> None:
    assert hangul_mode(1, FakeIme(None, {})) is None  # 입력기 창 없음
    assert hangul_mode(1, FakeIme(2, {GETOPENSTATUS: 1, GETCONVERSIONMODE: None})) is None
    assert keys_warning(1, FakeIme(2, {})) is None  # 응답 없음 (시간 초과)

    class Broken(FakeIme):
        def ime_window(self, hwnd: int) -> int | None:
            raise OSError("지원 안 됨")

    assert keys_warning(1, Broken(None, {})) is None
