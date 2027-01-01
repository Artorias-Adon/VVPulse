"""Local IPC for the VVPhmi v1 read-only Agent.

Endpoint naming, pipe ownership and socket waits adapted from VVPhmi
icomm/api/local_agent.py by Artorias-Adon. The author also licenses this
adaptation under MIT. See docs/bridge.md.
"""

from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from threading import Event
from concurrent.futures import CancelledError
import time
import uuid

from PySide6.QtNetwork import QLocalSocket

METHODS = frozenset({"api.describe", "project.info", "point.list", "engine.status",
                     "point.snapshot", "point.read"})
REQUEST_LIMIT = 64 * 1024
RESPONSE_LIMIT = 4 * 1024 * 1024


def validate_instance(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", value):
        raise ValueError("请填写 1 至 48 个英文字母、数字、下划线或短横线组成的实例名。")
    return value


if os.name == "nt":
    import ctypes
    from ctypes import wintypes as win

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _security = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel.CreateFileW.restype = win.HANDLE

    def _sid_string(sid: win.LPVOID) -> str:
        text = win.LPWSTR()
        if not _security.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise PermissionError("无法核对本机账户身份。")
        try:
            return text.value
        finally:
            _kernel.LocalFree(text)

    def _user_sid() -> str:
        # GetCurrentProcessToken pseudo-handle, TokenUser info class.
        user = ctypes.create_string_buffer(256)
        length = win.DWORD()
        if not _security.GetTokenInformation(win.HANDLE(-4), 1, user, len(user), ctypes.byref(length)):
            raise PermissionError("无法获取当前账户身份。")
        return _sid_string(win.LPVOID.from_buffer(user))

    def _connect_windows(client: QLocalSocket, instance: str) -> None:
        sid = _user_sid()
        digest = hashlib.sha256(f"{sid}:{instance}".encode()).hexdigest()
        name = "\\\\.\\pipe\\VVPhmi-agent-" + digest[:32]
        # FILE_FLAG_OVERLAPPED and SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS.
        handle = _kernel.CreateFileW(name, 0xC0000000, 0, None, 3, 0x40100000, None)
        if handle == win.HANDLE(-1).value:
            raise ConnectionError("无法连接所选本机实例。")
        if not client.setSocketDescriptor(handle):
            _kernel.CloseHandle(win.HANDLE(handle))
            raise ConnectionError("本机管道不可用。")
        owner, descriptor = win.LPVOID(), win.LPVOID()
        if _security.GetSecurityInfo(
            win.HANDLE(client.socketDescriptor()), 6, 1, ctypes.byref(owner),
            None, None, None, ctypes.byref(descriptor),
        ):
            raise PermissionError("无法核对管道所有者。")
        try:
            if _sid_string(owner) != sid:
                raise PermissionError("管道所有者与当前账户不符。")
        finally:
            _kernel.LocalFree(descriptor)


def _unix_endpoint(instance: str) -> str:
    uid = os.geteuid()
    directory = Path("/tmp") / f"vvphmi-agent-{uid}"
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise PermissionError("本机实例目录权限不符合要求。")
    path = directory / (instance + ".sock")
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
        raise PermissionError("套接字类型或所有者不符合要求。")
    return str(path)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("响应包含重复字段。")
    return result


def _sample_numbers(value, key=None):
    # Only source seconds need decimal precision. Keep v1 values as int/float/bool.
    if isinstance(value, Decimal) and key != "timestamp":
        return float(value)
    if isinstance(value, dict):
        for name, item in value.items():
            value[name] = _sample_numbers(item, name)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            value[i] = _sample_numbers(item)
    return value


def _reply(raw: bytes, request_id: str, *, samples=False):
    if len(raw) > RESPONSE_LIMIT + 1 or not raw.endswith(b"\n") or b"\n" in raw[:-1]:
        raise ValueError("本机响应超长或格式错误。")
    try:
        obj = json.loads(raw[:-1].decode("utf-8"), object_pairs_hook=_unique,
                         parse_float=Decimal if samples else float)
        if samples:
            _sample_numbers(obj)
        # Validation only. Never reparse the serialized decimal strings.
        json.dumps(obj, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8")
    except (ValueError, InvalidOperation, OverflowError, RecursionError):
        raise ValueError("本机响应不是有效 UTF-8 JSON。") from None
    if (not isinstance(obj, dict) or obj.get("id") != request_id
            or type(obj.get("version")) is not int or obj["version"] != 1):
        raise ValueError("本机响应版本或请求标识不匹配。")
    if obj.get("ok") is not True:
        raise ValueError("实例拒绝请求或缓存尚未就绪，请检查只读权限、采集状态和点数。")
    if set(obj) != {"version", "id", "ok", "result"}:
        raise ValueError("本机响应字段不正确。")
    return obj["result"]


class LocalReader:
    """Single refresh, one absolute deadline, one connection per request, no retries."""

    def __init__(self, instance: str, cancel: Event):
        self.instance = validate_instance(instance)
        self.cancel = cancel
        self.deadline = time.monotonic() + 5.0

    def _wait(self) -> int:
        if self.cancel.is_set():
            raise CancelledError()
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("本机读取超时。")
        return max(1, min(20, int(left * 1000)))

    def read(self, method: str, pid: str | None = None):
        if method not in METHODS or (method == "point.read") != (pid is not None):
            raise ValueError("不支持该请求。")
        if pid is not None and (not isinstance(pid, str) or not pid.strip() or len(pid) > 512):
            raise ValueError("点号不符合要求。")
        request_id = uuid.uuid4().hex
        params = {} if pid is None else {"pid": pid}
        envelope = {"version": 1, "id": request_id, "method": method, "params": params}
        data = json.dumps(envelope, ensure_ascii=False).encode("utf-8") + b"\n"
        if len(data) > REQUEST_LIMIT:
            raise ValueError("请求过长。")
        self._wait()
        client = QLocalSocket()
        client.setReadBufferSize(RESPONSE_LIMIT + 1)
        try:
            if os.name == "nt":
                _connect_windows(client, self.instance)
            else:
                client.connectToServer(_unix_endpoint(self.instance))
                while client.state() == QLocalSocket.ConnectingState:
                    if not client.waitForConnected(self._wait()):
                        time.sleep(0.001)
                if client.state() != QLocalSocket.ConnectedState:
                    raise ConnectionError("无法连接本机实例。")
            self._wait()
            if client.write(data) != len(data):
                raise ConnectionError("请求未完整发送。")
            while client.bytesToWrite():
                if not client.waitForBytesWritten(self._wait()) and client.bytesToWrite():
                    if client.state() == QLocalSocket.UnconnectedState:
                        raise ConnectionError("本机实例已断开。")
                    time.sleep(0.001)
            while not client.canReadLine():
                if client.bytesAvailable() > RESPONSE_LIMIT:
                    raise ValueError("响应超过 4 MiB。")
                if not client.waitForReadyRead(self._wait()) and not client.canReadLine():
                    if client.state() == QLocalSocket.UnconnectedState:
                        raise ConnectionError("本机响应中断。")
                    time.sleep(0.001)
            result = _reply(bytes(client.read(RESPONSE_LIMIT + 1)), request_id,
                            samples=method in ("point.snapshot", "point.read"))
            self._wait()
            return result
        finally:
            client.abort()
