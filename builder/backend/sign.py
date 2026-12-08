"""Ed25519 keys stored exclusively in the Windows Credential Manager."""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes as wt
from threading import RLock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .common import BackendError

_TARGET = "OneShot/Builder/ed25519/v1"
_lock = RLock()


class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
                ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
                ("CredentialBlobSize", wt.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", wt.LPWSTR),
                ("UserName", wt.LPWSTR)]


def _vault() -> ctypes.CDLL:
    if os.name != "nt":
        raise BackendError("E_SIGN_KEY", "签名密钥需要 Windows 凭据管理器")
    dll = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    dll.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD,
                             ctypes.POINTER(ctypes.POINTER(_Credential))]
    dll.CredReadW.restype = wt.BOOL
    dll.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wt.DWORD]
    dll.CredWriteW.restype = wt.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return dll


def _read_secret() -> bytes | None:
    dll, pointer = _vault(), ctypes.POINTER(_Credential)()
    if not dll.CredReadW(_TARGET, 1, 0, ctypes.byref(pointer)):
        code = ctypes.get_last_error()
        if code == 1168:
            return None
        raise BackendError("E_SIGN_KEY", "无法读取签名凭据", {"winerror": code})
    try:
        return ctypes.string_at(pointer.contents.CredentialBlob,
                                pointer.contents.CredentialBlobSize)
    finally:
        dll.CredFree(pointer)


def _write_secret(secret: bytes) -> None:
    dll = _vault()
    blob = (ctypes.c_ubyte * len(secret)).from_buffer_copy(secret)
    credential = _Credential(Type=1, TargetName=_TARGET, CredentialBlobSize=len(secret),
                             CredentialBlob=blob, Persist=2, UserName="OneShot Builder")
    if not dll.CredWriteW(ctypes.byref(credential), 0):
        raise BackendError("E_SIGN_KEY", "无法保存签名凭据", {
            "winerror": ctypes.get_last_error()})


def _private() -> Ed25519PrivateKey:
    secret = _read_secret()
    if secret is None:
        raise BackendError("E_SIGN_KEY", "签名密钥不存在")
    try:
        return Ed25519PrivateKey.from_private_bytes(secret)
    except ValueError:
        raise BackendError("E_SIGN_KEY", "签名凭据损坏") from None


def fingerprint() -> str:
    """Return the SHA-256 fingerprint of the raw public key."""
    import hashlib
    digest = hashlib.sha256(_private().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).hexdigest()
    return " ".join(digest[i:i + 4] for i in range(0, len(digest), 4))


def key_status() -> dict:
    """Report ready, missing, or locked without generating a key."""
    try:
        if _read_secret() is None:
            return {"signKeyStatus": "missing", "signKeyFingerprint": ""}
        return {"signKeyStatus": "ready", "signKeyFingerprint": fingerprint()}
    except Exception:
        return {"signKeyStatus": "locked", "signKeyFingerprint": ""}


def ensure_key() -> dict:
    """Generate a missing key directly into the credential vault."""
    with _lock:
        try:
            if _read_secret() is None:
                key = Ed25519PrivateKey.generate()
                _write_secret(key.private_bytes(serialization.Encoding.Raw,
                              serialization.PrivateFormat.Raw, serialization.NoEncryption()))
            status = key_status()
            if status["signKeyStatus"] != "ready":
                raise BackendError("E_SIGN_KEY", "签名密钥不可用")
            return status
        except BackendError:
            raise
        except Exception:
            raise BackendError("E_SIGN_KEY", "签名密钥不可用") from None


def public_key_pem() -> bytes:
    """Export only the public verification key for inclusion in a package."""
    return _private().public_key().public_bytes(serialization.Encoding.PEM,
                                               serialization.PublicFormat.SubjectPublicKeyInfo)


def sign_manifest(manifest_bytes: bytes) -> bytes:
    """Sign the exact canonical manifest bytes with the local Ed25519 key."""
    try:
        return _private().sign(manifest_bytes)
    except Exception:
        raise BackendError("E_SIGN_KEY", "清单签名失败") from None
