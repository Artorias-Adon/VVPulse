"""One cancellable manual LC request. The child loads only local pure Python and the stdlib."""
import json
from pathlib import Path
import sys
from threading import Event


def _watch_python_parent():
    """In ordinary Windows Python, stop with the process owning the UI."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return  # The dedicated Windows launcher already owns this guard.
    import ctypes
    from ctypes import wintypes
    import os
    from threading import Thread

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    parent = kernel.OpenProcess(0x00100000, False, os.getppid())  # SYNCHRONIZE only
    if not parent:
        raise SystemExit(12)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD

    def watch():
        kernel.WaitForSingleObject(parent, 0xffffffff)
        os._exit(13)

    # The child serves exactly one request. The OS closes this handle at exit.
    Thread(target=watch, name="LC-parent", daemon=True).start()


def _serve():
    # -I -S excludes site, the working directory and PYTHONPATH. Give the pure
    # adapter its own package namespace without executing the provider or Studio.
    from importlib import import_module
    from types import ModuleType

    package = ModuleType("_teaching_math")
    package.__path__ = [str(Path(__file__).resolve().parent)]
    sys.modules[package.__name__] = package
    ref = import_module("_teaching_math.references")
    fields, seconds, *extra = json.loads(sys.stdin.buffer.read())
    grid = tuple(extra[0]) if extra else None
    try:
        result = ref.calculate(ref.Request("LC", tuple(fields), seconds, grid), Event())
    except ref.InputError as error:
        reply = {"error": str(error)}
    else:
        # JSON numbers round-trip binary64. Encode integers separately so even
        # 19,917 digits retain their exact type without a global digit-limit edit.
        def typed(values):
            return [ref.display(x) if type(x) is int else x for x in values]

        reply = {"parameters": typed(result.parameters), "times": typed(result.times),
                 "columns": result.columns, "constants": result.constants, "clock": result.clock}
    sys.stdout.buffer.write(json.dumps(reply, allow_nan=False, separators=(",", ":")).encode("ascii"))


if __name__ == "__main__":
    _watch_python_parent()
    _serve()
else:
    from concurrent.futures import CancelledError
    from decimal import Decimal
    from math import isfinite

    from PySide6.QtCore import QProcess

    from .references import InputError, Request, Result, calculate as direct

    def _command():
        # A frozen Studio executable is not a Python interpreter. Never relaunch
        # it, search PATH or silently run the expensive call in the GUI process.
        if getattr(sys, "frozen", False):
            # Only the frozen launcher can supply the built-in batch verifier.
            verified = getattr(sys, "_vvpulse_lc_command", None)
            if callable(verified):
                try:
                    return verified()
                except (OSError, ValueError):
                    pass
            raise InputError("缺少同批 LC 计算进程，请核对教学组件与宿主安装。")
        # On Windows a venv's python.exe can be a launcher with a second PID.
        # Start the active CPython runtime directly, so kill/wait own the real PID.
        exe = getattr(sys, "_base_executable", None) if sys.platform == "win32" else None
        exe = exe or sys.executable
        if not exe or not Path(exe).is_absolute():
            raise InputError("无法定位 LC 计算进程，请核对安装。")
        return exe, ["-I", "-B", "-S", "-X", "utf8", str(Path(__file__).resolve())]

    def _decode(raw):
        def number(x):
            if type(x) is str:
                return int(Decimal(x))
            if type(x) is float and isfinite(x):
                return x
            raise ValueError("invalid LC scalar")

        data = json.loads(raw)
        if "error" in data:
            raise InputError(data["error"])
        params = tuple(map(number, data["parameters"]))
        times = tuple(map(number, data["times"]))
        columns = tuple(map(tuple, data["columns"]))
        constants = tuple(data["constants"])
        if (len(params) != 3 or len(columns) != 2 or len(constants) != 1
                or any(len(c) != len(times) for c in columns)
                or any(type(x) is not float or not isfinite(x) for c in (*columns, constants) for x in c)):
            raise ValueError("invalid LC result")
        clock = data["clock"]
        if clock is not None:
            if len(clock) != 2 or any(type(x) is not int for x in clock):
                raise ValueError("invalid LC clock")
            clock = tuple(clock)
        return Result("LC", params, times, clock, columns, constants)

    def calculate(request: Request, stop: Event | None = None) -> Result:
        # A very large L or C also drives phase precision, even for two
        # grid points. Keep only short decimal integer grids on the local
        # cooperative path. This dispatch does not constrain legal inputs.
        small_grid = request.grid is not None and all(
            isinstance(x, str) and len(x) <= 32 and x.isascii() and x.isdecimal()
            for x in request.fields)
        if stop is None or request.mode != "LC" or small_grid:
            return direct(request, stop)
        if stop.is_set():
            raise CancelledError
        args = [request.fields, request.seconds]
        if request.grid is not None:
            args.append(request.grid)
        payload = json.dumps(args).encode("ascii")
        program, args = _command()
        # QProcess lives entirely in this pool thread. Synchronous pipe handling
        # needs no GUI event loop and no detached stdout or watchdog threads.
        child = QProcess()
        try:
            child.start(program, args)
            if not child.waitForStarted(5000):
                raise InputError("LC 计算进程启动失败，请核对安装后重试。")
            if stop.is_set():
                raise CancelledError
            if child.write(payload) != len(payload):
                raise InputError("LC 计算请求发送失败，请重新计算。")
            child.closeWriteChannel()
            while child.state() != QProcess.NotRunning:
                if stop.is_set():
                    raise CancelledError
                child.waitForFinished(8)
            if stop.is_set():
                raise CancelledError
            if child.exitStatus() != QProcess.NormalExit or child.exitCode() != 0:
                raise InputError("LC 计算进程异常退出，请检查安装或重新计算。")
            result = _decode(bytes(child.readAllStandardOutput()))
            if stop.is_set():
                raise CancelledError
            return result
        finally:
            if child.state() != QProcess.NotRunning:
                child.kill()
                child.waitForFinished(-1)
