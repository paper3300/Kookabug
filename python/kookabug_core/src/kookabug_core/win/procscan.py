"""같은 실행 파일의 프로세스 찾기 (UX16 F1 — 바깥에서 띄운 같은 게임 알아보기).

Toolhelp 스냅샷으로 파일 이름이 같은 프로세스를 고른 뒤, 실행 파일 경로가 절대 경로면 전체 경로
(`QueryFullProcessImageNameW`)까지 같은 것만 남긴다. 읽기만 한다 — 아무것도 끄지 않는다.
"""

from __future__ import annotations

import contextlib
import ctypes
import ntpath
import os
from ctypes import wintypes
from typing import Final

from kookabug_core.win.process import PROCESS_QUERY_LIMITED_INFORMATION, identify

__all__ = ["image_path", "same_executable_pids"]

_TH32CS_SNAPPROCESS: Final = 0x00000002


class _ProcessEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    )


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_k32.Process32FirstW.restype = wintypes.BOOL
_k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_k32.Process32NextW.restype = wintypes.BOOL
_k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_k32.CloseHandle.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = (wintypes.HANDLE,)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_k32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
_INVALID_HANDLE: Final = wintypes.HANDLE(-1).value


def _named(name: str) -> list[int]:
    """파일 이름이 `name`(대소문자 무시)인 프로세스 PID들. 못 읽으면 빈 목록."""
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return []
    out: list[int] = []
    want = name.casefold()
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if str(entry.szExeFile).casefold() == want:
                out.append(int(entry.th32ProcessID))
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return out


def image_path(pid: int) -> str | None:
    """그 프로세스의 실행 파일 전체 경로. 열 수 없으면 None."""
    handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        _k32.CloseHandle(handle)


def _norm(path: str) -> str:
    """비교용 경로: 링크·정션을 푼 실제 경로(설정 경로가 버전 없는 폴더 링크일 수 있다)."""
    text = path.strip().strip('"')
    with contextlib.suppress(OSError, ValueError):
        text = os.path.realpath(text)
    return ntpath.normcase(ntpath.normpath(text))


def same_executable_pids(executable: str) -> dict[int, int]:
    """그 실행 파일로 뜬 살아 있는 프로세스: PID → 생성 시각(FILETIME). 경로가 절대 경로면 전체
    경로가 같은 것만, 이름뿐이면 파일 이름이 같은 것."""
    if not executable.strip():
        return {}
    absolute = ntpath.isabs(executable.strip().strip('"'))
    want = _norm(executable) if absolute else executable.strip().strip('"')
    names = {ntpath.basename(want), ntpath.basename(executable.strip().strip('"'))}
    out: dict[int, int] = {}
    for pid in sorted({p for name in names for p in _named(name)}):
        if absolute:
            path = image_path(pid)
            if path is None or _norm(path) != want:
                continue
        ident = identify(pid)
        if ident is not None:
            out[pid] = ident.created
    return out
