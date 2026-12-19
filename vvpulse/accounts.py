"""Local application roles under one OS account. No OS isolation or remote identity."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import pbkdf2_hmac
from hmac import compare_digest
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import stat
import time
import unicodedata

from .permissions import ROLE_LIMITS, restricted_mode
from .project_files import _atomic, _writer, checked_path

_ITERATIONS = 600_000
_MAX_USERS = 128
_MAX_EVENTS = 256
_MAX_BYTES = 256 * 1024
_ROLES = frozenset(ROLE_LIMITS) - {"personal"}
_ACTIONS = {"login", "enable", "disable", "create", "change", "password", "reset", "logout"}
_SCHEMA = "vvpulse.accounts/1"
_CORRUPT = "本机账户配置不完整或损坏，已停止登录。请联系本机管理员恢复完整的账户配置。"
_DENIED = "当前会话不能执行此操作。请重新登录并核对权限。"
_WRONG = "用户名或口令不正确，或此用户已停用。"


class AccountError(ValueError):
    """A bounded, non-sensitive explanation suitable for display."""


@dataclass(frozen=True, slots=True)
class LocalSession:
    access: str
    directory: Path
    role: str = "personal"
    uid: str = ""
    name: str = ""
    store: AccountStore | None = field(default=None, repr=False)
    revision: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class User:
    uid: str
    name: str
    role: str
    enabled: bool


def _user(item):
    return User(item["id"], item["name"], item["role"], item["enabled"])


def _name(text):
    if type(text) is not str or len(text) > 64:
        raise AccountError("用户名需为 1 至 48 个可见字符。")
    value = unicodedata.normalize("NFC", text.strip())
    if not 1 <= len(value) <= 48 or not value.isprintable():
        raise AccountError("用户名需为 1 至 48 个可见字符。")
    return value


def _key(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _password(text):
    if (type(text) is not str or not 10 <= len(text) <= 128
            or not text.isprintable() or not text.strip()):
        raise AccountError("请使用 10 至 128 个可见字符作为口令。")
    return text.encode("utf-8")


def _digest(secret, salt):
    return pbkdf2_hmac("sha256", secret, salt, _ITERATIONS, dklen=32)


def _credential(password):
    salt = token_bytes(16)
    return {"salt": salt.hex(), "hash": _digest(_password(password), salt).hex(),
            "iterations": _ITERATIONS, "revision": token_hex(16)}


def _new_user(name, password, role):
    if role not in _ROLES:
        raise AccountError("请选择有效的用户角色。")
    return {"id": token_hex(16), "name": _name(name), "role": role,
            "enabled": True, **_credential(password)}


def _initial():
    return {"schema": _SCHEMA, "mode": "personal", "epoch": "", "users": [], "failures": 0,
            "retry": 0, "events": []}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise AccountError(_CORRUPT)
    return obj


def _hex(value, length):
    return type(value) is str and len(value) == length and re.fullmatch("[0-9a-f]+", value)


def _validate(state):
    if (type(state) is not dict or state.keys() != _initial().keys()
            or state["schema"] != _SCHEMA or state["mode"] not in ("personal", "shared")
            or not _hex(state["epoch"], 32)
            or type(state["users"]) is not list or len(state["users"]) > _MAX_USERS
            or type(state["events"]) is not list or len(state["events"]) > _MAX_EVENTS
            or type(state["failures"]) is not int or not 0 <= state["failures"] <= 10
            or type(state["retry"]) is not int or not 0 <= state["retry"] < 2**48):
        raise AccountError(_CORRUPT)
    ids, names = set(), set()
    for row in state["users"]:
        if (type(row) is not dict
                or row.keys() != {"id", "name", "role", "enabled", "salt", "hash", "iterations", "revision"}
                or not _hex(row["revision"], 32)
                or not _hex(row["id"], 32) or row["id"] in ids
                or _name(row["name"]) != row["name"] or _key(row["name"]) in names
                or row["role"] not in _ROLES or type(row["enabled"]) is not bool
                or not _hex(row["salt"], 32) or not _hex(row["hash"], 64)
                or type(row["iterations"]) is not int or row["iterations"] != _ITERATIONS):
            raise AccountError(_CORRUPT)
        ids.add(row["id"])
        names.add(_key(row["name"]))
    if state["mode"] == "shared":
        if not any(row["enabled"] and row["role"] == "admin" for row in state["users"]):
            raise AccountError(_CORRUPT)
    elif state["users"]:
        raise AccountError(_CORRUPT)
    for event in state["events"]:
        if (type(event) is not dict or event.keys() != {"time", "id", "action", "result"}
                or type(event["time"]) is not int or not 0 <= event["time"] < 10_000_000_000
                or (event["id"] != "" and not _hex(event["id"], 32))
                or event["action"] not in _ACTIONS or event["result"] not in ("ok", "denied")):
            raise AccountError(_CORRUPT)


def _entry(state, uid):
    for row in state["users"]:
        if row["id"] == uid:
            return row
    raise AccountError(_DENIED)


def _check(state, item, password):
    now = int(time.time())
    if now < state["retry"]:
        raise AccountError(f"尝试次数过多，请在 {state['retry'] - now} 秒后重试。")
    try:
        secret = _password(password)
    except AccountError:
        secret = b""
    # Unknown users, invalid lengths and disabled accounts take the same KDF path.
    salt = bytes.fromhex(item["salt"]) if item else bytes(16)
    expected = bytes.fromhex(item["hash"]) if item else bytes(32)
    valid = compare_digest(_digest(secret, salt), expected)
    if not (valid and secret and item and item["enabled"]):
        failures = state["failures"] = min(state["failures"] + 1, 10)
        if failures >= 3:
            state["retry"] = now + min(60, 2 ** (failures - 2))
        raise AccountError(_WRONG)
    state["failures"] = state["retry"] = 0


def _regular(path):
    try:
        info = checked_path(path).lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size > _MAX_BYTES):
        raise AccountError(_CORRUPT)
    return True


@contextmanager
def _errors():
    try:
        yield
    except AccountError:
        raise
    except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise AccountError("本机账户配置不可用。请检查目录权限、文件完整性或稍后重试。") from exc


class AccountStore:
    """The marker and bounded registry must both exist after first activation."""

    def __init__(self, directory):
        self.root = Path(directory)
        self.file = self.root / "accounts-v1.json"
        self.marker = self.root / "accounts-v1.lock"
        self.profiles = self.root / "profiles"
        self._verified = None

    def is_current(self, session):
        """Re-evaluate when another process atomically replaces the registry."""
        if session.store is not self:
            return False
        try:
            def stamp(path):
                try:
                    info = path.lstat()
                    return info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode
                except FileNotFoundError:
                    return None
            version = stamp(self.file), stamp(self.marker)
            if self._verified == (version, session):
                return True
            state = self._load()
            if session.role == "personal":
                valid = (not session.revision if state is None else
                         state["mode"] == "personal" and session.revision == state["epoch"])
            else:
                if state is None or state["mode"] != "shared":
                    return False
                row = _entry(state, session.uid)
                valid = (row["enabled"] and row["role"] == session.role
                         and row["revision"] == session.revision)
            if valid:
                self._verified = version, session
            return valid
        except (OSError, ValueError, TypeError, RecursionError):
            return False

    def _load(self):
        if not _regular(self.marker):
            if _regular(self.file):
                raise AccountError(_CORRUPT)
            try:
                checked_path(self.profiles).lstat()
            except FileNotFoundError:
                return None
            raise AccountError(_CORRUPT)
        if not _regular(self.file):
            raise AccountError(_CORRUPT)
        with self.file.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise AccountError(_CORRUPT)
        try:
            state = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _validate(state)
        except (TypeError, ValueError, RecursionError) as exc:
            raise AccountError(_CORRUPT) from exc
        return state

    def _save(self, state, *, create=False):
        _validate(state)
        data = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(data) > _MAX_BYTES:
            raise AccountError(_CORRUPT)
        _atomic(checked_path(self.file), data, before_replace=None if create else lambda: checked_path(self.file))

    def _event(self, state, action, uid, *, success=True):
        state["events"].append({"time": int(time.time()), "id": uid, "action": action,
                                "result": "ok" if success else "denied"})
        del state["events"][:-_MAX_EVENTS]

    def initial(self, access="engineering"):
        """None requires the login dialog. Only a fresh or explicit personal state bypasses it."""
        with _errors():
            state = self._load()
            if state and state["mode"] == "shared":
                return None
            return LocalSession(restricted_mode("personal", access), self.root, store=self,
                                revision=state["epoch"] if state else "")

    def enable(self, access, name, password):
        if (not access.require("accounts") or access.role != "personal" or access.session is None
                or access.session.store is not self):
            raise AccountError(_DENIED)
        admin = _new_user(name, password, "admin")
        with _errors():
            fresh = self._load() is None
            if fresh:
                checked_path(self.root).mkdir(mode=0o700, parents=True, exist_ok=True)
                with checked_path(self.marker).open("xb"):
                    pass
            with _writer(self.marker):
                state = _initial() if fresh else self._load()
                if (not state or state["mode"] != "personal"
                        or state["epoch"] != access.session.revision):
                    raise AccountError(_DENIED)
                state.update(mode="shared", users=[admin], failures=0, retry=0, epoch=token_hex(16))
                self._event(state, "enable", admin["id"])
                self._save(state, create=fresh)
        return _user(admin)

    def authenticate(self, name, password, access="engineering"):
        with _errors(), _writer(self.marker):
            state = self._load()
            if not state or state["mode"] != "shared":
                raise AccountError(_DENIED)
            try:
                lookup = _key(_name(name))
            except AccountError:
                lookup = ""
            row = next((user for user in state["users"] if _key(user["name"]) == lookup), None)
            uid = row["id"] if row else ""
            try:
                _check(state, row, password)
                mode = restricted_mode(row["role"], access)
                profile = checked_path(self.profiles / uid)
            except AccountError:
                self._event(state, "login", uid, success=False)
                self._save(state)
                raise
            self._event(state, "login", uid)
            self._save(state)
            return LocalSession(mode, profile, row["role"], uid, row["name"], self, row["revision"])

    def _operator(self, access, state, *, admin=True):
        session = access.session
        if (not state or state["mode"] != "shared" or not session or session.store is not self
                or not access.require("accounts" if admin else "password")):
            raise AccountError(_DENIED)
        row = _entry(state, session.uid)
        if (not row["enabled"] or row["revision"] != session.revision
                or (admin and row["role"] != "admin")):
            raise AccountError(_DENIED)
        return row

    @contextmanager
    def _update(self, access, action, *, admin=True):
        with _errors(), _writer(self.marker):
            state = self._load()
            actor = self._operator(access, state, admin=admin)
            try:
                yield state, actor
            except AccountError:
                self._event(state, action, actor["id"], success=False)
                self._save(state)
                raise
            self._event(state, action, actor["id"])
            self._save(state)

    def overview(self, access):
        with _errors():
            state = self._load()
            self._operator(access, state)
            return tuple(_user(user) for user in state["users"]), tuple(state["events"])

    def create(self, access, name, password, role):
        with self._update(access, "create") as (state, _):
            if len(state["users"]) >= _MAX_USERS:
                raise AccountError("本机用户数已达上限。")
            if any(_key(user["name"]) == _key(_name(name)) for user in state["users"]):
                raise AccountError("此用户名已使用。")
            user = _new_user(name, password, role)
            state["users"].append(user)
        return _user(user)

    def change(self, access, uid, role, enabled):
        with self._update(access, "change") as (state, _):
            row = _entry(state, uid)
            if role not in _ROLES or type(enabled) is not bool:
                raise AccountError("请选择有效角色和启用状态。")
            if not (role == "admin" and enabled) and not any(
                user["id"] != uid and user["enabled"] and user["role"] == "admin"
                for user in state["users"]
            ):
                raise AccountError("必须保留至少一名已启用的管理员。")
            if (row["role"], row["enabled"]) != (role, enabled):
                row.update(role=role, enabled=enabled, revision=token_hex(16))

    def reset_password(self, access, uid, password):
        with self._update(access, "reset") as (state, actor):
            if uid == actor["id"]:
                raise AccountError("请通过「修改我的口令」验证当前口令。")
            _entry(state, uid).update(_credential(password))

    def change_password(self, access, previous, password):
        with self._update(access, "password", admin=False) as (state, actor):
            _check(state, actor, previous)
            actor.update(_credential(password))

    def disable(self, access, password):
        with self._update(access, "disable") as (state, actor):
            _check(state, actor, password)
            state.update(mode="personal", users=[], epoch=token_hex(16))

    def logout(self, access):
        with self._update(access, "logout", admin=False):
            pass
