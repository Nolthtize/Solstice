"""Read the allocator's effective Windows token without changing privileges."""
from __future__ import annotations

import ctypes
import os


def allocator_context() -> dict:
    """Describe this caller, including a thread token when impersonating.

    Account name alone does not establish identical access: restricted SIDs,
    integrity and impersonation also affect a directory creation attempt.
    Diagnostics must never prevent allocation or expose ambient credentials.
    """
    result = {"processRole": "executor", "processId": os.getpid(), "workerStarted": False}
    if os.name != "nt":
        result["platform"] = os.name
        return result
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetCurrentThread.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenThreadToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL,
                                     ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.IsTokenRestricted.argtypes = [wintypes.HANDLE]
    advapi.IsTokenRestricted.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

    class Groups(ctypes.Structure):
        _fields_ = [("count", wintypes.DWORD), ("groups", SidAndAttributes * 1)]

    token = wintypes.HANDLE()

    def info(kind: int):
        required = wintypes.DWORD()
        advapi.GetTokenInformation(token, kind, None, 0, ctypes.byref(required))
        if not 0 < required.value <= 64 * 1024:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(required.value)
        if not advapi.GetTokenInformation(token, kind, buffer, required, ctypes.byref(required)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer

    def sid_text(pointer) -> str:
        value = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(pointer, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return value.value
        finally:
            kernel.LocalFree(ctypes.cast(value, ctypes.c_void_p))

    try:
        if advapi.OpenThreadToken(kernel.GetCurrentThread(), 0x8, True, ctypes.byref(token)):
            result["tokenSource"] = "thread"
        else:
            error = ctypes.get_last_error()
            if error != 1008:  # ERROR_NO_TOKEN: use the process token.
                raise ctypes.WinError(error)
            if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ctypes.byref(token)):
                raise ctypes.WinError(ctypes.get_last_error())
            result["tokenSource"] = "process"
        user = info(1)  # TokenUser
        result["userSid"] = sid_text(ctypes.cast(user, ctypes.POINTER(SidAndAttributes)).contents.sid)
        integrity = info(25)  # TokenIntegrityLevel
        result["integritySid"] = sid_text(ctypes.cast(integrity, ctypes.POINTER(SidAndAttributes)).contents.sid)
        result["restricted"] = bool(advapi.IsTokenRestricted(token))
        for name, kind in (("elevated", 20), ("appContainer", 29)):
            value = info(kind)
            result[name] = bool(ctypes.cast(value, ctypes.POINTER(wintypes.DWORD)).contents.value)
        policy = info(27)  # TokenMandatoryPolicy; 0x1 is NO_WRITE_UP.
        result["mandatoryPolicy"] = ctypes.cast(policy, ctypes.POINTER(wintypes.DWORD)).contents.value
        restricted = info(11)  # TokenRestrictedSids
        count = ctypes.cast(restricted, ctypes.POINTER(wintypes.DWORD)).contents.value
        offset = Groups.groups.offset
        if offset + count * ctypes.sizeof(SidAndAttributes) > ctypes.sizeof(restricted):
            raise ValueError("Invalid restricted SID buffer")
        entries = (SidAndAttributes * count).from_buffer(restricted, offset)
        result["restrictedSids"] = [sid_text(entry.sid) for entry in entries]
    except Exception as exc:
        result["contextError"] = {"type": type(exc).__name__, "winerror": getattr(exc, "winerror", None)}
    finally:
        if token:
            kernel.CloseHandle(token)
    return result
