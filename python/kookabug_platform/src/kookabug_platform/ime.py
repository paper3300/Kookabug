"""대상 창 입력기 상태 읽기 (UX16 2라운드 B — `method: keys` 글자 입력 직전).

가상 키로 글자를 보낼 때 대상 창의 입력기가 한글(native) 모드면 글자가 한글로 조합될 수 있다.
그 상태를 **읽기만** 한다 — 다른 프로세스 창이므로 그 창의 기본 IME 창에 `WM_IME_CONTROL`
(`IMC_GETOPENSTATUS`·`IMC_GETCONVERSIONMODE`)을 짧은 시간 제한의 `SendMessageTimeoutW`로 묻는다.
입력기 상태는 바꾸지 않는다. 읽지 못하면(입력기 없음·응답 없음·지원 안 됨) None — 호출자는 조용히
넘어간다.
"""

from __future__ import annotations

import sys
from typing import Final, Protocol

__all__ = ["HANGUL_WARNING", "ImeApi", "hangul_mode", "keys_warning"]

HANGUL_WARNING: Final = "대상 창 입력기가 한글 모드 — 글자가 한글로 들어갔을 수 있다. 화면 확인"
QUERY_TIMEOUT_MS: Final = 100
_IMC_GETCONVERSIONMODE: Final = 0x0001
_IMC_GETOPENSTATUS: Final = 0x0005
_IME_CMODE_NATIVE: Final = 0x0001


class ImeApi(Protocol):
    """입력기 조회 (검사가 대역으로 바꾼다)."""

    def ime_window(self, hwnd: int) -> int | None:
        """그 창 스레드의 기본 IME 창 (없으면 None)."""
        ...

    def ime_query(self, ime_hwnd: int, command: int, timeout_ms: int) -> int | None:
        """`WM_IME_CONTROL(command)`의 답 (시간 초과·실패면 None)."""
        ...


class _Win32Ime:
    def ime_window(self, hwnd: int) -> int | None:
        from kookabug_platform.win32 import imm32

        found = imm32.ImmGetDefaultIMEWnd(hwnd)
        return int(found) if found else None

    def ime_query(self, ime_hwnd: int, command: int, timeout_ms: int) -> int | None:
        import ctypes

        from kookabug_platform.win32 import user32

        result = ctypes.c_size_t()
        sent = user32.SendMessageTimeoutW(
            ime_hwnd,
            user32.WM_IME_CONTROL,
            command,
            0,
            user32.SMTO_ABORTIFHUNG | user32.SMTO_BLOCK,
            timeout_ms,
            ctypes.byref(result),
        )
        return int(result.value) & 0xFFFFFFFF if sent else None


def hangul_mode(hwnd: int, api: ImeApi | None = None) -> bool | None:
    """대상 창 입력기가 한글(native) 모드인가. 읽지 못하면 None. 상태를 바꾸지 않는다."""
    if api is None:
        if sys.platform != "win32":
            return None
        api = _Win32Ime()
    try:
        ime = api.ime_window(hwnd)
        if not ime:
            return None
        opened = api.ime_query(ime, _IMC_GETOPENSTATUS, QUERY_TIMEOUT_MS)
        if opened == 0:
            return False  # 입력기가 닫혀 있다 (영문)
        mode = api.ime_query(ime, _IMC_GETCONVERSIONMODE, QUERY_TIMEOUT_MS)
    except Exception:
        return None
    if mode is None:
        return None
    return bool(mode & _IME_CMODE_NATIVE)


def keys_warning(hwnd: int, api: ImeApi | None = None) -> str | None:
    """`method: keys` 입력 결과에 붙일 경고 (한글 모드일 때만, 아니면 None)."""
    return HANGUL_WARNING if hangul_mode(hwnd, api) is True else None
