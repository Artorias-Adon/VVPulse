"""Private one-request child of a Windows Studio build. No interpreter switch."""
import ctypes
from ctypes import wintypes
import hashlib
import io
import msvcrt
import os
from pathlib import Path
import stat
import sys
from threading import Thread
from types import ModuleType

EXPECTED = {}  # LC_INPUTS


def _guard_parent(kernel):
    if len(sys.argv) != 2 or sys.argv[1] != str(os.getppid()):
        raise SystemExit(11)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x00100000, False, os.getppid())  # SYNCHRONIZE
    if not handle:
        raise SystemExit(12)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)

    def watch():
        kernel.WaitForSingleObject(handle, 0xffffffff)
        os._exit(13)

    Thread(target=watch, name="parent", daemon=True).start()


def _pipe(kernel, which, reading):
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetStdHandle.argtypes = (wintypes.DWORD,)
    kernel.GetFileType.argtypes = (wintypes.HANDLE,)
    handle = kernel.GetStdHandle(which)
    if not handle or kernel.GetFileType(handle) != 3:
        raise SystemExit(14)
    fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDONLY if reading else os.O_WRONLY))
    return io.TextIOWrapper(os.fdopen(fd, "rb" if reading else "wb"), encoding="utf8")


def _read_sources():
    # Execute only these checked bytes. Do not load .pyc files or a package
    # __init__ from the external directory. No user-named path is accepted.
    base = Path(sys.executable).resolve().parents[1]
    folder = base / "user-plugins" / "vvpulse_teaching"
    sources = {}
    for name, wanted in EXPECTED.items():
        f = folder / (name + ".py")
        if f.resolve() != f or any(x.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                                   for x in (folder.parent, folder, f)):
            raise SystemExit(15)
        raw = f.read_bytes()
        if hashlib.sha256(raw).hexdigest() != wanted:
            raise SystemExit(16)
        sources[name] = compile(raw, str(f), "exec", dont_inherit=True)
    return sources


def main():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _guard_parent(kernel)
    sys.stdin = _pipe(kernel, -10, True)
    sys.stdout = _pipe(kernel, -11, False)
    sources = _read_sources()
    package = ModuleType("_teaching_math")
    package.__path__ = []
    sys.modules[package.__name__] = package
    for name in ("buck_ref", "lc_ref", "step_ref", "references"):
        mod = ModuleType("_teaching_math." + name)
        mod.__package__ = package.__name__
        mod.__file__ = sources[name].co_filename
        sys.modules[mod.__name__] = mod
        exec(sources[name], mod.__dict__)
    entry = sources["lc_worker"]
    exec(entry, {"__name__": "__main__", "__file__": entry.co_filename})
    sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if os.environ.get("VVPULSE_BUILD_CHECK") == "1":
            err = _pipe(ctypes.WinDLL("kernel32"), -12, False)
            err.write(type(exc).__name__ + " " + str(getattr(exc, "name", "")))
            err.flush()
        raise SystemExit(17) from None
