"""Read and write the binary Credential Manager entries owned by the relay."""

from __future__ import annotations

import sys

if sys.platform == "win32":
    import pywintypes
    import win32cred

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
    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": f"{name}.{SERVICE}",
            "UserName": name,
            "CredentialBlob": value,
            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }
    )


def delete_credential(name: str) -> None:
    try:
        win32cred.CredDelete(f"{name}.{SERVICE}", win32cred.CRED_TYPE_GENERIC)
    except pywintypes.error as error:
        if error.winerror != ERROR_NOT_FOUND:
            raise
