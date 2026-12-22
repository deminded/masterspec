"""Keep the actual file displaced by a replacement, including a last-instant save."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import sys


class RecoveryRequired(ValueError):
    """A second collision or a partial OS failure needs the owner's attention."""

    def __init__(self, destination, saved, error):
        self.destination, self.saved = destination, saved
        super().__init__(f"{destination}: inspect the current file and {saved}: {error}")


def exchange(source: Path, destination: Path) -> Path:
    """Install source and return the displaced file, or refuse before a blind overwrite.

    Both paths are on the same filesystem. Only private, randomly named staged
    files can be sources. The caller owns the returned path until verification.
    """
    import ctypes

    if os.name == "nt":
        saved = source.with_name(source.name + ".prior")
        if os.path.lexists(saved):
            raise FileExistsError(saved)
        replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace.argtypes = [ctypes.c_wchar_p] * 3 + [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        replace.restype = ctypes.c_int
        if not replace(str(destination), str(source), str(saved), 0, None, None):
            error = ctypes.WinError(ctypes.get_last_error())
            # Some Windows errors occur after the old file has moved.
            if os.path.lexists(saved):
                raise RecoveryRequired(destination, saved, error) from error
            raise error
        return saved

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD and RENAME_EXCHANGE
        result = libc.renameat2(-100, src, -100, dst, 2)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(src, dst, 2)  # RENAME_SWAP
    else:
        raise OSError(errno.ENOTSUP, "This system cannot preserve the displaced file", str(destination))
    if result:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(destination))
    return source
