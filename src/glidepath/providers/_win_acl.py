"""Windows: may anyone but this user, SYSTEM or administrators change a file?

The Windows counterpart of the POSIX owner and mode check in chatgpt.py: a
file or folder is safe when its owner is this user, SYSTEM, Administrators or
TrustedInstaller, and no allow entry in its DACL grants write, delete or
permission changes to any other account. A missing (NULL) DACL grants
everyone everything, so it is unsafe. Standard library only (ctypes).
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
CREATOR_OWNER = "S-1-3-0"
# Rights of whoever owns the file. The owner is checked first, so an entry for
# it gives nobody else access. Python 3.12.4+ and other tools put it on private
# folders (mkdir mode 0o700), and files made there carry it.
OWNER_RIGHTS = "S-1-3-4"

_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_INHERIT_ONLY_ACE = 0x08
_ACCESS_ALLOWED_ACE_TYPES = {0x0, 0x5, 0x9, 0xB}  # plain, object, callback, callback object
# Anything that lets a holder replace or rewrite the file, or the folder's files.
_WRITE_MASK = (
    0x00000002  # FILE_WRITE_DATA / FILE_ADD_FILE
    | 0x00000004  # FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x10000000  # GENERIC_ALL
    | 0x40000000  # GENERIC_WRITE
)


class _AceHeader(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


class _Acl(ctypes.Structure):
    _fields_ = [
        ("AclRevision", ctypes.c_ubyte),
        ("Sbz1", ctypes.c_ubyte),
        ("AclSize", wintypes.WORD),
        ("AceCount", wintypes.WORD),
        ("Sbz2", wintypes.WORD),
    ]


def _api():
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetAce.restype = wintypes.BOOL
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return advapi, kernel


def _sid_string(advapi, kernel, sid) -> str | None:
    text = wintypes.LPWSTR()
    if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        return None
    try:
        return text.value
    finally:
        kernel.LocalFree(text)


@lru_cache(maxsize=1)
def current_user_sid() -> str | None:
    if sys.platform != "win32":
        return None
    advapi, kernel = _api()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, _TOKEN_USER, buf, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
        return _sid_string(advapi, kernel, sid)
    finally:
        kernel.CloseHandle(token)


def trusted_sids() -> set[str]:
    me = current_user_sid()
    return {s for s in (me, SYSTEM, ADMINISTRATORS, TRUSTED_INSTALLER) if s}


def safe(path: Path | str) -> bool:
    """Owned by a trusted account and writable by trusted accounts only."""
    if sys.platform != "win32":
        return False
    advapi, kernel = _api()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    rc = advapi.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if rc != 0:
        return False
    try:
        trusted = trusted_sids()
        if not dacl.value or _sid_string(advapi, kernel, owner) not in trusted:
            return False
        count = ctypes.cast(dacl, ctypes.POINTER(_Acl))[0].AceCount
        for index in range(count):
            ace = ctypes.c_void_p()
            if not advapi.GetAce(dacl, index, ctypes.byref(ace)):
                return False
            header = ctypes.cast(ace, ctypes.POINTER(_AceHeader))[0]
            if header.AceFlags & _INHERIT_ONLY_ACE:
                continue
            if header.AceType not in _ACCESS_ALLOWED_ACE_TYPES:
                continue  # deny and audit entries never widen access
            if header.AceType != 0x0:
                return False  # object and callback allow entries: not expected on files, refuse
            mask = ctypes.cast(ace.value + 4, ctypes.POINTER(wintypes.DWORD))[0]
            if not mask & _WRITE_MASK:
                continue
            sid = _sid_string(advapi, kernel, ctypes.c_void_p(ace.value + 8))
            if sid not in trusted and sid not in (CREATOR_OWNER, OWNER_RIGHTS):
                return False
        return True
    finally:
        kernel.LocalFree(descriptor)
