"""Read and write the binary Credential Manager entries owned by the relay."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

if sys.platform == "win32":
    import pywintypes
    import win32cred

    class NativeCredential(ctypes.Structure):
        """The Windows CREDENTIALW layout for an opaque credential blob."""

        _fields_ = [
            ("flags", wintypes.DWORD),
            ("type", wintypes.DWORD),
            ("target_name", wintypes.LPWSTR),
            ("comment", wintypes.LPWSTR),
            ("last_written", wintypes.FILETIME),
            ("blob_size", wintypes.DWORD),
            ("blob", ctypes.c_void_p),
            ("persist", wintypes.DWORD),
            ("attribute_count", wintypes.DWORD),
            ("attributes", ctypes.c_void_p),
            ("target_alias", wintypes.LPWSTR),
            ("user_name", wintypes.LPWSTR),
        ]

SERVICE = "Ceratops Claude Relay"
ERROR_NOT_FOUND = 1168


def read_credential(name: str) -> bytes | None:
    """Read the same entry used by the first Windows installer."""
    try:
        credential = win32cred.CredRead(f"{name}.{SERVICE}", win32cred.CRED_TYPE_GENERIC)
    except pywintypes.error as error:
        if error.winerror == ERROR_NOT_FOUND:
            return None
        raise
    return bytes(credential["CredentialBlob"])


def write_credential(name: str, value: bytes) -> None:
    # pywin32's write wrapper encodes its input as Unicode. CredWriteW takes
    # bytes and a length, preserving entries shared with the older relay.
    write = ctypes.WinDLL("advapi32", use_last_error=True).CredWriteW
    write.argtypes = (ctypes.POINTER(NativeCredential), wintypes.DWORD)
    write.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(value)
    credential = NativeCredential(
        type=win32cred.CRED_TYPE_GENERIC,
        target_name=f"{name}.{SERVICE}",
        user_name=name,
        blob_size=len(value),
        blob=ctypes.addressof(buffer),
        persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
    )
    if not write(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def delete_credential(name: str) -> None:
    try:
        win32cred.CredDelete(f"{name}.{SERVICE}", win32cred.CRED_TYPE_GENERIC)
    except pywintypes.error as error:
        if error.winerror != ERROR_NOT_FOUND:
            raise
