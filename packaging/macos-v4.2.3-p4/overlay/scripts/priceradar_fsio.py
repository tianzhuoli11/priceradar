"""
PriceRadar file operations for macOS + WorkBuddy (v4.2.3-p4-macos).

Why this module exists (root cause of the v4.2.3 Mac failures):
  WorkBuddy's default permission mode lets a task work freely inside its WORKSPACE folder and pauses for a user
  confirmation ("file policy: prompt") before writing outside it. v4.2.3 kept every job file under the runtime in
  ~/Library/Application Support/PriceRadar/runtime/artifacts — outside the workspace — so the brokered operations
  of a running Python process were refused instead of prompted:
    * tmp + os.replace() onto an existing checkpoint  → "Brokered host rename overwrite refused by file policy"
    * the rename of the fresh .tmp itself             → "Brokered host rename source refused by file policy"
    * mkdir of the batch "logs" folder                → PermissionError(EEXIST …). pathlib's mkdir(exist_ok=True)
      absorbs any OSError when the folder is visible as a directory afterwards, so this error means the broker
      answered "exists" for a folder the sandboxed process could NOT see: outside the workspace the brokered host
      view and the process's own view disagreed.

The fix is (1) the data folder: PRICERADAR_DATA_DIR points at a folder the user selects as the WorkBuddy
workspace (installer default ~/PriceRadarWork); the runtime itself is only read and executed; and (2) the helpers
below. None of them disables a lock, skips persistence or swallows an error: every refusal surfaces as
FilePolicyRefused with the operation, the path and the raw platform message.

  ensure_dir(p)            idempotent: an existing real folder is accepted WITHOUT calling mkdir again
  make_new_dir(p)          exclusive create (parents idempotent); "already there" is always FileExistsError
  atomic_write_text/bytes  unique tmp (O_EXCL) + fsync + os.replace (+ dir fsync)
                           journal fallback (POSIX only, only after the platform refused the rename): write
                           <file>.journal, fsync, rewrite <file> in place, fsync, read back. read_json() falls back
                           to the journal only when <file> is unreadable AND the journal is not older. A crash
                           therefore leaves either the old or the new content readable, never a torn state.
  create_exclusive(p, t)   O_CREAT|O_EXCL file (collect.lock)
  read_json(p)             journal-aware reader

Plain Python 3.6 syntax on purpose: the offline POSIX test runs this exact file on a Python 3.6 Linux kernel.
"""

import errno
import json
import os
import sys
import time
import uuid
from pathlib import Path

DATA_ENV = "PRICERADAR_DATA_DIR"
MARKER = ".priceradar_data"
JOURNAL_SUFFIX = ".journal"
FALLBACK_ENV = "PRICERADAR_WRITE_FALLBACK"  # "0" → never use the journal fallback (fail instead)
ALLOW_JOURNAL_FALLBACK = None  # None = automatic (POSIX yes, Windows no); tests may force True / False
_STATE = {"mode": "atomic", "rename_refused": False, "events": []}


class FilePolicyRefused(PermissionError):
    """The platform (WorkBuddy file broker, sandbox, ACL) refused a file operation PriceRadar needs."""

    def __init__(self, op, path, cause=None):
        self.op = op
        self.path = str(path)
        self.raw = "%s: %s" % (type(cause).__name__, cause) if cause is not None else ""
        PermissionError.__init__(self, getattr(cause, "errno", None) or errno.EPERM,
                                 "文件操作被拒绝：%s %s（%s）" % (op, path, self.raw or "无详细信息"))

    def as_result(self):
        return {"file_op": self.op, "path": self.path, "raw_error": self.raw[:400]}


class DataDirError(Exception):
    """PRICERADAR_DATA_DIR is missing or is not a usable PriceRadar data folder."""


def is_policy_refusal(exc):
    return isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EPERM, errno.EACCES)


def _note(kind, path, exc=None):
    ev = {"kind": kind, "path": str(path), "at": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}
    if exc is not None:
        ev["raw"] = ("%s: %s" % (type(exc).__name__, exc))[:300]
    _STATE["events"].append(ev)
    del _STATE["events"][:-50]


def mode():
    return _STATE["mode"]


def events():
    return list(_STATE["events"])


def fallback_allowed():
    if os.environ.get(FALLBACK_ENV, "") == "0":
        return False
    if ALLOW_JOURNAL_FALLBACK is not None:
        return bool(ALLOW_JOURNAL_FALLBACK)
    return os.name != "nt"


# ---------------------------------------------------------------- data folder


def data_dir():
    v = os.environ.get(DATA_ENV, "").strip()
    return Path(os.path.expanduser(v)) if v else None


def artifacts_root(project_root):
    """<data folder>/artifacts when PRICERADAR_DATA_DIR is set, else <runtime>/artifacts (Terminal tools, tests)."""
    d = data_dir()
    return (d / "artifacts") if d is not None else (Path(project_root) / "artifacts")


def _within(child, parent):
    try:
        c = Path(os.path.realpath(str(child)))
        for p in [c] + list(c.parents):
            if os.path.exists(str(p)) and os.path.samefile(str(p), str(parent)):
                return True
    except OSError:
        return False
    return False


def check_data_dir(d=None):
    """Facts about the data folder; DataDirError (Chinese message) when it cannot be used. Read-only."""
    d = d if d is not None else data_dir()
    if d is None:
        raise DataDirError("没有指定 PriceRadar 数据文件夹（PRICERADAR_DATA_DIR）。请按技能说明的调用行执行，"
                           "或重新运行「第1步-安装.command」")
    d = Path(d)
    if not d.is_absolute():
        raise DataDirError("数据文件夹必须是完整路径：%s" % d)
    if os.path.islink(str(d)):
        raise DataDirError("数据文件夹是一个替身/符号链接（%s），PriceRadar 不在链接目录中写入。"
                           "请重新运行「第1步-安装.command」" % d)
    if not d.is_dir():
        raise DataDirError("数据文件夹不存在：%s。请重新运行「第1步-安装.command」" % d)
    if not (d / MARKER).is_file():
        raise DataDirError("%s 不是 PriceRadar 数据文件夹（缺少安装程序写入的标记）。请重新运行「第1步-安装.command」" % d)
    cwd = os.getcwd()
    return {"data_dir": str(d), "cwd": cwd, "cwd_is_data_dir_or_inside": _within(cwd, d)}


# ---------------------------------------------------------------- folders


def _real_dir(p):
    return p.is_dir() and not os.path.islink(str(p))


def ensure_dir(path):
    """Idempotent folder creation. A folder that is already visible is accepted WITHOUT another (brokered) mkdir.
    If mkdir fails and the folder is still not visible as a real directory — e.g. a broker reporting EEXIST for a
    folder this process cannot see — that is FilePolicyRefused (never "assume it exists"). A file or a symbolic link
    in the way is an error."""
    p = Path(path)
    if p.is_dir():
        if os.path.islink(str(p)):
            raise NotADirectoryError(errno.ENOTDIR, "是符号链接，PriceRadar 不在符号链接目录中写入", str(p))
        return p
    if os.path.lexists(str(p)):
        raise FileExistsError(errno.EEXIST, "同名文件已存在，不是文件夹", str(p))
    parent = p.parent
    if parent != p and not parent.is_dir():
        ensure_dir(parent)
    try:
        os.mkdir(str(p))
    except OSError as exc:
        if _real_dir(p):  # created meanwhile (another process) or "exists" reported as a permission error
            if not isinstance(exc, FileExistsError):
                _note("mkdir_exists_reported_as_" + type(exc).__name__, p, exc)
            return p
        if is_policy_refusal(exc):
            raise FilePolicyRefused("mkdir", p, exc)
        raise
    return p


def make_new_dir(path):
    """Exclusive folder creation (parents idempotent). Already there → always FileExistsError, whatever the
    platform reported, so unique-name loops advance instead of crashing."""
    p = Path(path)
    ensure_dir(p.parent)
    try:
        os.mkdir(str(p))
    except FileExistsError:
        raise
    except OSError as exc:
        if os.path.lexists(str(p)):
            _note("mkdir_exists_reported_as_" + type(exc).__name__, p, exc)
            raise FileExistsError(errno.EEXIST, "目录已存在", str(p))
        if is_policy_refusal(exc):
            raise FilePolicyRefused("mkdir", p, exc)
        raise
    return p


# ---------------------------------------------------------------- files


_O_BINARY = getattr(os, "O_BINARY", 0)  # Windows os.open defaults to text mode (LF -> CRLF); 0 on macOS


def _fsync_fd(fd):
    try:
        os.fsync(fd)
    except OSError:  # durability hint only (some filesystems do not support it); the data is already written
        pass


def _fsync_dir(d):
    if os.name == "nt":
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return  # directory fsync is a durability hint only; the rename itself has completed
    try:
        _fsync_fd(fd)
    finally:
        os.close(fd)


def _write_fd(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]
    _fsync_fd(fd)


def _write_new(path, data):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o644)
    try:
        _write_fd(fd, data)
    finally:
        os.close(fd)


def _overwrite_in_place(path, data):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_BINARY, 0o644)
    try:
        _write_fd(fd, data)
    finally:
        os.close(fd)


def _replace(src, dst):
    attempts = 10 if os.name == "nt" else 1  # Windows: a scanner may briefly hold the file (unchanged since v4)
    for attempt in range(attempts):
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def _discard(tmp):
    try:
        os.unlink(str(tmp))
    except FileNotFoundError:
        pass
    except OSError as exc:  # recorded, reported by `diagnose` (leftover *.tmp); the caller's own error is raised
        _note("tmp_left_behind", tmp, exc)


def atomic_write_bytes(path, data):
    """Returns "atomic" or "journal". Raises FilePolicyRefused when the platform refuses every safe way."""
    p = Path(path)
    ensure_dir(p.parent)
    if not _STATE["rename_refused"]:
        tmp = p.with_name(".%s.%d.%s.tmp" % (p.name, os.getpid(), uuid.uuid4().hex[:8]))
        try:
            _write_new(tmp, data)
        except OSError as exc:
            _discard(tmp)
            if is_policy_refusal(exc):
                raise FilePolicyRefused("create", tmp, exc)
            raise
        existed = p.exists()
        try:
            _replace(tmp, p)
        except OSError as exc:
            _discard(tmp)
            op = "rename-overwrite" if existed else "rename"
            if not is_policy_refusal(exc):
                raise
            if not fallback_allowed():
                raise FilePolicyRefused(op, p, exc)
            _STATE["rename_refused"] = True  # this process: go straight to the journal from now on
            _note("rename_refused_" + op, p, exc)
        else:
            _fsync_dir(p.parent)
            return "atomic"
    return _journal_write(p, data)


def _journal_write(p, data):
    j = p.with_name(p.name + JOURNAL_SUFFIX)
    step = "journal"
    try:
        _overwrite_in_place(j, data)       # 1. complete new content next to the file
        step = "overwrite"
        _overwrite_in_place(p, data)       # 2. the file itself, in place
        step = "verify"
        with open(str(p), "rb") as fh:
            if fh.read() != data:
                raise OSError(errno.EIO, "写入后读回内容不一致", str(p))
    except OSError as exc:
        if is_policy_refusal(exc):
            raise FilePolicyRefused(step + (" " + j.name if step == "journal" else ""), p, exc)
        raise
    _STATE["mode"] = "journal_fallback"
    return "journal"


def atomic_write_text(path, text, encoding="utf-8"):
    return atomic_write_bytes(path, text.encode(encoding))


def create_exclusive(path, text, encoding="utf-8"):
    """New file only (O_EXCL): an existing file → FileExistsError, never overwritten."""
    p = Path(path)
    ensure_dir(p.parent)
    try:
        _write_new(p, text.encode(encoding))
    except FileExistsError:
        raise
    except OSError as exc:
        if is_policy_refusal(exc):
            raise FilePolicyRefused("create", p, exc)
        raise
    _fsync_dir(p.parent)


def read_json(path, encoding="utf-8"):
    p = Path(path)
    try:
        return json.loads(p.read_text(encoding=encoding))
    except ValueError as exc:  # torn by a crash during an in-place write (journal mode only)
        j = p.with_name(p.name + JOURNAL_SUFFIX)
        try:
            usable = j.is_file() and j.stat().st_mtime >= p.stat().st_mtime
        except OSError:
            usable = False
        if not usable:
            raise
        try:
            val = json.loads(j.read_text(encoding=encoding))
        except ValueError:
            raise exc
        _note("journal_recovered", p, exc)
        return val


def status():
    return {"write_mode": mode(), "rename_refused": _STATE["rename_refused"], "events": events()[-10:],
            "data_dir": os.environ.get(DATA_ENV) or None, "platform": sys.platform}
