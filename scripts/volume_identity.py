"""Optional macOS volume bindings for pre-existing file revision tuples.

A trusted operator maps volume UUIDs to their original device numbers after
verifying the source and cache. Never learn bindings from a mount name.
"""

import json
import os
from pathlib import Path
import sys
from uuid import UUID


def parse_bindings(values):
    if not isinstance(values, dict) or not values:
        raise ValueError('Expected volume UUID to device number mapping')
    result = {}
    for name, number in values.items():
        key = UUID(name)
        if (not key.int or str(key) != name or type(number) is not int
                or number <= 0 or number in result.values()):
            raise ValueError('Invalid or duplicate volume binding')
        result[key.bytes] = number
    return result


def _load_bindings():
    if sys.platform != 'darwin':
        return {}
    try:
        raw = (Path(__file__).resolve().parents[1] / '.cache-volume-ids.json').read_bytes()
    except FileNotFoundError:
        return {}
    return parse_bindings(json.loads(raw))


_BINDINGS = _load_bindings()

if sys.platform == 'darwin':
    import ctypes
    import struct

    # Darwin sys/attr.h: common device ID followed by the volume UUID.
    _ATTRS = struct.pack('=HH5I', 5, 0, 0x00000002, 0x80040000, 0, 0, 0)
    _RESULT = struct.Struct('=II16s')
    _getattrlist = ctypes.CDLL(None, use_errno=True).getattrlist
    _getattrlist.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                             ctypes.c_size_t, ctypes.c_ulong)


def _volume_uuid(path, device):
    """Read both attributes together. Reject a remount during the stat."""
    buf = ctypes.create_string_buffer(_RESULT.size)
    if _getattrlist(os.fsencode(path), _ATTRS, buf, len(buf), 0):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    size, current, key = _RESULT.unpack(buf.raw)
    if size != _RESULT.size or current != device or not any(key):
        raise OSError('Volume identity unavailable or changed')
    return key


def file_revision(path, entry):
    device = entry.st_dev
    if _BINDINGS:
        key = _volume_uuid(path, device)
        # A different disk may reuse a historical device number.
        device = _BINDINGS.get(key) or key.hex()
    return device, entry.st_ino, entry.st_mtime_ns, entry.st_size, entry.st_ctime_ns
