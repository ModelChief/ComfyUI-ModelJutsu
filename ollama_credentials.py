"""Per-user, machine-local storage for Model Jutsu's Ollama key on Windows."""
import ctypes as ct
import sys
from ctypes import wintypes as wt
from functools import lru_cache

AVAILABLE = sys.platform == "win32"
_TARGET = "ComfyUI-ModelJutsu/OllamaCloud"
_GENERIC = 1  # CRED_TYPE_GENERIC
_LOCAL_MACHINE = 2  # CRED_PERSIST_LOCAL_MACHINE, scoped to the Windows user
_NOT_FOUND = 1168


class _Credential(ct.Structure):
    _fields_ = [
        ("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.POINTER(ct.c_ubyte)),
        ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
        ("Attributes", ct.c_void_p), ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR),
    ]


@lru_cache(maxsize=1)
def _native():
    if not AVAILABLE:
        raise OSError("Windows Credential Manager is unavailable.")
    lib = ct.WinDLL("Advapi32.dll", use_last_error=True)
    ptr = ct.POINTER(_Credential)
    lib.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(ptr)]
    lib.CredReadW.restype = wt.BOOL
    lib.CredWriteW.argtypes = [ptr, wt.DWORD]
    lib.CredWriteW.restype = wt.BOOL
    lib.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
    lib.CredDeleteW.restype = wt.BOOL
    lib.CredFree.argtypes = [ct.c_void_p]
    lib.CredFree.restype = None
    return lib


def read_key():
    if not AVAILABLE:
        return None
    lib = _native()
    ptr = ct.POINTER(_Credential)()
    if not lib.CredReadW(_TARGET, _GENERIC, 0, ct.byref(ptr)):
        if ct.get_last_error() == _NOT_FOUND:
            return None
        raise ct.WinError(ct.get_last_error())
    try:
        size = ptr.contents.CredentialBlobSize
        if not 0 < size <= 2048 or size % 2 or not ptr.contents.CredentialBlob:
            raise ValueError("Invalid stored Ollama key.")
        return ct.string_at(ptr.contents.CredentialBlob, size).decode("utf-16-le")
    finally:
        lib.CredFree(ptr)


def save_key(key):
    lib = _native()
    encoded = key.encode("utf-16-le")
    blob = (ct.c_ubyte * len(encoded)).from_buffer_copy(encoded)
    item = _Credential(Type=_GENERIC, TargetName=_TARGET, UserName="Ollama Cloud",
                       CredentialBlobSize=len(encoded), CredentialBlob=blob, Persist=_LOCAL_MACHINE)
    try:
        if not lib.CredWriteW(ct.byref(item), 0):
            raise ct.WinError(ct.get_last_error())
    finally:
        ct.memset(blob, 0, len(blob))


def clear_key():
    if not _native().CredDeleteW(_TARGET, _GENERIC, 0):
        if ct.get_last_error() != _NOT_FOUND:
            raise ct.WinError(ct.get_last_error())
