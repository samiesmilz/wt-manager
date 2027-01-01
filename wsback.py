"""How much deleting something would really give back, at the least.

`du` adds up what every file weighs. On APFS that is not what leaves when a
folder goes: a cloned file shares its blocks with its twin, and a hard-linked
one (pnpm's store) lives on under its other names. macOS knows, per file, how
many bytes nothing else shares, and that is what is added up here.

The answer errs low, never high. Two clones that are both inside the folder
each say "shared", though deleting both frees them, and a walk that runs out
of time has simply not added everything yet. So it is always "at least".

Nothing here opens, changes or deletes a file.
"""
from __future__ import annotations

import ctypes
import os
import stat
import struct
import sys
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ATTR_BIT_MAP_COUNT = 5
ATTR_CMNEXT_PRIVATESIZE = 0x00000008
FSOPT_NOFOLLOW = 0x00000001
FSOPT_ATTR_CMN_EXTENDED = 0x00000020


class _AttrList(ctypes.Structure):
    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_ushort),
                ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
                ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                ("forkattr", ctypes.c_uint32)]


_libc = ctypes.CDLL(None, use_errno=True) if sys.platform == "darwin" else None
_WANTED = _AttrList(ATTR_BIT_MAP_COUNT, 0, 0, 0, 0, 0, ATTR_CMNEXT_PRIVATESIZE)


def private_bytes(path: str) -> int:
    """Bytes only this file holds. 0 when macOS will not say: an unknown must
    not be promised."""
    if _libc is None:
        return 0
    buf = ctypes.create_string_buffer(32)
    rc = _libc.getattrlist(os.fsencode(path), ctypes.byref(_WANTED), buf, ctypes.c_size_t(len(buf)),
                           ctypes.c_ulong(FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED))
    if rc != 0:
        return 0
    length, size = struct.unpack_from("=Iq", buf.raw)
    return max(size, 0) if length >= 12 else 0


def at_least(paths: Sequence[str], keep: Iterable[str] = (), deadline: Optional[float] = None) -> int:
    """Bytes that come back if `paths` go and `keep` is copied out first."""
    kept = {os.path.normpath(k) for k in keep}
    total = 0
    linked: Dict[Tuple[int, int], List[int]] = {}      # inode -> links not seen yet, bytes
    stack = [os.path.normpath(p) for p in paths]
    while stack:
        if deadline is not None and time.monotonic() > deadline:
            break
        path = stack.pop()
        if path in kept:
            continue
        try:
            st = os.lstat(path)
            if stat.S_ISDIR(st.st_mode):
                stack.extend(os.path.join(path, name) for name in os.listdir(path))
                continue
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or not st.st_blocks:
            continue
        # Never more than the file's own blocks, whatever the answer was.
        size = min(private_bytes(path), st.st_blocks * 512)
        if st.st_nlink == 1:
            total += size
            continue
        # Hard links: the bytes go only with the last name, so they count once
        # every name has turned up in here.
        entry = linked.setdefault((st.st_dev, st.st_ino), [st.st_nlink, size])
        entry[0] -= 1
        if entry[0] == 0:
            total += entry[1]
    return total
