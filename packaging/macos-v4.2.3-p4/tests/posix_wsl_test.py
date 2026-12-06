"""
PriceRadar v4.2.3-p4-macos — POSIX kernel test (run under WSL Linux, Python 3.6+; also runs on the Mac).

Uses the SHIPPED files of a staged runtime, unmodified:
  * scripts/priceradar_fsio.py imported as is;
  * run_lock / collector_guard / Refused: their exact source text cut out of scripts/p10_skill_entry.py and executed
    (the rest of the entry needs Python 3.9+; these functions are written in plain syntax on purpose).
Real kernel semantics are the point: rename(2), O_EXCL, flock(2) shared through an inherited open file description,
automatic flock release when the last holder is SIGKILLed, EACCES on a read-only folder.

  python3 posix_wsl_test.py <staged runtime scripts dir> <empty work dir> [<staged tools/install.sh>]
Prints PASS/FAIL lines and "POSIX_KERNEL_TEST n/m".
"""

import errno
import json
import os
import re
import signal
import subprocess
import sys
import time
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:500]))


def cut_function(src, name):
    """Source of a top-level def/class (with its decorators), by text: decorators above, body until dedent."""
    lines = src.splitlines()
    head = next(i for i, ln in enumerate(lines) if re.match(r"(def|class) %s\b" % name, ln))
    start = head
    while start > 0 and lines[start - 1].startswith("@"):
        start -= 1
    end = head + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "\t", "#"))):
        end += 1
    return "\n".join(lines[start:end]) + "\n"


def load(scripts, jobs):
    sys.path.insert(0, str(scripts))
    import priceradar_fsio as fsio
    src = (Path(scripts) / "p10_skill_entry.py").read_text(encoding="utf-8")
    p5p = types.SimpleNamespace(COLLECTOR_PASS_FDS=(), now_stamp=lambda: time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    ns = {"os": os, "json": json, "Path": Path, "contextmanager": contextmanager, "Iterator": Iterator, "Any": Any,
          "fsio": fsio, "p5p": p5p, "JOBS_ROOT": Path(jobs), "EXIT_ERROR": 1, "EXIT_HUMAN": 3,
          "assert_no_collector": lambda: None, "__name__": "entry_cut"}
    ns["COLLECTOR_LOCK_NAME"] = re.search(r'^COLLECTOR_LOCK_NAME = "([^"]+)"$', src, re.M).group(1)  # shipped value
    for name in ("Refused", "run_lock", "collector_guard"):
        exec(compile(cut_function(src, name), "p10_skill_entry.py:" + name, "exec"), ns)
    return fsio, ns


# ---------------------------------------------------------------- helper roles (separate processes)


def role_guard_then_die(scripts, jobs, ready):
    """Entry process: take the collector guard, start the collector child exactly like p5p (pass_fds), then get
    SIGKILLed while the child still runs (the WorkBuddy command timeout case)."""
    fsio, ns = load(scripts, jobs)
    with ns["collector_guard"]():
        fds = ns["p5p"].COLLECTOR_PASS_FDS
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], pass_fds=fds)
        Path(ready).write_text(json.dumps({"entry": os.getpid(), "child": child.pid}))
        os.kill(os.getpid(), signal.SIGKILL)


def role_hold_run_lock(scripts, jobs, ready):
    fsio, ns = load(scripts, jobs)
    with ns["run_lock"]():
        Path(ready).write_text(str(os.getpid()))
        time.sleep(60)


def wait_file(p, timeout=20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if Path(p).is_file() and Path(p).read_text():
            return Path(p).read_text()
        time.sleep(0.05)
    raise RuntimeError("helper did not start: %s" % p)


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # a zombie is dead for our purposes
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        return True


def try_guard(ns):
    try:
        with ns["collector_guard"]():
            return "acquired", None
    except ns["Refused"] as exc:
        return str(exc), exc


def try_run_lock(ns):
    try:
        with ns["run_lock"]():
            return "acquired", None
    except ns["Refused"] as exc:
        return str(exc), exc


# ---------------------------------------------------------------- cases


def case_fsio(fsio, work):
    d = work / "f"
    calls = {"mkdir": 0}
    real_mkdir = os.mkdir

    def counting_mkdir(p, *a, **k):
        calls["mkdir"] += 1
        return real_mkdir(p, *a, **k)
    os.mkdir = counting_mkdir
    try:
        for _ in range(50):
            fsio.ensure_dir(d / "batch01" / "logs")
    finally:
        os.mkdir = real_mkdir
    check("P1 ensure_dir 对同一 logs 目录 50 次：只在第一次发出 mkdir（3 层共 %d 次），之后 0 次" % calls["mkdir"],
          calls["mkdir"] == 3 and (d / "batch01" / "logs").is_dir(), calls)

    ck = d / "batch_checkpoint.json"
    for i in range(200):
        r = fsio.atomic_write_text(ck, json.dumps({"i": i}))
    left = [p.name for p in d.iterdir() if p.name.endswith(".tmp")]
    check("P2 真实 rename(2) 原子写 200 次：内容为最后一次、无残留 .tmp、写入方式 atomic、LF 未被改写",
          fsio.read_json(ck) == {"i": 199} and not left and r == "atomic" and b"\r" not in ck.read_bytes(), (left, r))

    # 2 writers + 1 reader, separate processes, real kernel rename
    target = d / "race.json"
    fsio.atomic_write_text(target, json.dumps({"w": "init"}))
    w = ("import sys, json; sys.path.insert(0, sys.argv[1]); import priceradar_fsio as f\n"
         "for n in range(150): f.atomic_write_text(sys.argv[2], json.dumps({'w': sys.argv[3], 'n': n, 'pad': 'x' * 6000}))\n")
    rd = ("import sys, json, time\nbad = ok = 0\nt = time.time()\nwhile time.time() - t < 4:\n"
          "    try:\n        json.loads(open(sys.argv[1], encoding='utf-8').read()); ok += 1\n"
          "    except ValueError:\n        bad += 1\nprint(ok, bad)\n")
    reader = subprocess.Popen([sys.executable, "-c", rd, str(target)], stdout=subprocess.PIPE, universal_newlines=True)
    ws = [subprocess.Popen([sys.executable, "-c", w, str(fsio.__file__.rsplit("/", 1)[0]), str(target), tag])
          for tag in ("A", "B")]
    rc = [p.wait() for p in ws]
    ok_n, bad_n = (int(x) for x in reader.communicate()[0].split())
    final = fsio.read_json(target)
    check("P3 两个进程各原子写 150 次、第三个进程并发读 %d 次：半截内容 %d 次，最终内容完整" % (ok_n + bad_n, bad_n),
          rc == [0, 0] and bad_n == 0 and ok_n > 0 and final.get("n") == 149, (rc, ok_n, bad_n, final.get("w")))

    # WorkBuddy-style refusal of the rename (exact field message) → journal, automatic on POSIX
    fsio.ALLOW_JOURNAL_FALLBACK = None
    real_replace = os.replace
    refused = {"n": 0}

    def refusing_replace(src, dst):
        refused["n"] += 1
        raise PermissionError(errno.EPERM, "Brokered host rename overwrite refused by file policy: prompt")
    os.replace = refusing_replace
    try:
        modes = [fsio.atomic_write_text(ck, json.dumps({"j": i})) for i in range(30)]
    finally:
        os.replace = real_replace
    left = [p.name for p in d.iterdir() if p.name.endswith(".tmp")]
    check("P4 改名覆盖被拒（现场原文）：POSIX 自动改用日志写法（无需配置），30 次写入内容正确，只试过 1 次改名，无残留 .tmp",
          fsio.fallback_allowed() and modes[0] == "journal" and set(modes) == {"journal"} and refused["n"] == 1
          and fsio.read_json(ck) == {"j": 29} and not left and fsio.mode() == "journal_fallback",
          (modes[:3], refused, left, fsio.mode()))

    j = ck.with_name(ck.name + fsio.JOURNAL_SUFFIX)
    ck.write_bytes(b'{"j": 2')  # torn in-place write (crash between journal and file)
    os.utime(str(j), None)
    check("P5 日志写法崩溃在改写文件中途：read_json 读到日志中的完整新内容", fsio.read_json(ck) == {"j": 29},
          ck.read_bytes())

    lockf = d / "collect.lock"
    fsio.create_exclusive(lockf, "first")
    try:
        fsio.create_exclusive(lockf, "second")
        second = "created"
    except FileExistsError:
        second = "FileExistsError"
    check("P6 O_EXCL 独占创建采集锁：第二次 FileExistsError，第一次内容不变",
          second == "FileExistsError" and lockf.read_text() == "first", second)

    (d / "real").mkdir()
    os.symlink(str(d / "real"), str(d / "link"))
    try:
        fsio.ensure_dir(d / "link")
        sym = "accepted"
    except NotADirectoryError:
        sym = "refused"
    (d / "data_link_target").mkdir()
    (d / "data_link_target" / fsio.MARKER).write_text("x")
    os.symlink(str(d / "data_link_target"), str(d / "data_link"))
    try:
        fsio.check_data_dir(d / "data_link")
        dsym = "accepted"
    except fsio.DataDirError:
        dsym = "refused"
    check("P7 符号链接目录 / 符号链接数据文件夹：拒绝（不跟随链接写到别处）", sym == dsym == "refused", (sym, dsym))

    if os.geteuid() == 0:
        check("P8 只读文件夹（root 运行无法验证 EACCES，跳过）", True)
    else:
        fsio._STATE.update(mode="atomic", rename_refused=False)  # P4 switched this process to the journal; reset
        ro = d / "readonly"
        ro.mkdir()
        os.chmod(str(ro), 0o555)
        out = []
        for fn in (lambda: fsio.atomic_write_text(ro / "x.json", "{}"), lambda: fsio.ensure_dir(ro / "logs")):
            try:
                fn()
                out.append("ok")
            except fsio.FilePolicyRefused as exc:
                out.append(exc.op)
        os.chmod(str(ro), 0o755)
        check("P8 真实 EACCES（只读文件夹）：写文件、建目录都报 FilePolicyRefused（create / mkdir），不被吞掉",
              out == ["create", "mkdir"], out)


def case_locks(scripts, work):
    jobs = work / "jobs"
    fsio, ns = load(scripts, jobs)
    me = [sys.executable, os.path.abspath(__file__)]

    # L1/L2: entry killed while its collector child runs → the orphan keeps the lock; released when it dies
    ready = work / "guard_ready.json"
    p = subprocess.Popen(me + ["--role", "guard-then-die", str(scripts), str(jobs), str(ready)])
    info = json.loads(wait_file(ready))
    p.wait()
    msg, exc = try_guard(ns)
    holder = (exc.extra.get("collector_lock_holder") if exc is not None else "") or ""
    check("L1 入口进程被 SIGKILL、采集子进程仍在：新的采集被拒绝（仍有一个京东采集进程在运行），持有者记录为被杀的入口 pid",
          p.returncode == -signal.SIGKILL and alive(info["child"]) and "仍有一个京东采集进程在运行" in msg
          and str(info["entry"]) in holder, (p.returncode, msg, holder, info))
    os.kill(info["child"], signal.SIGKILL)
    t0 = time.time()
    while alive(info["child"]) and time.time() - t0 < 10:
        time.sleep(0.05)
    msg2, _ = try_guard(ns)
    check("L2 遗留采集进程结束后：内核自动释放采集锁，新的采集可以开始（不会留下“死锁”）", msg2 == "acquired", msg2)

    # L3: run lock held by another process; released by the kernel when that process is SIGKILLed
    ready = work / "run_ready.txt"
    h = subprocess.Popen(me + ["--role", "hold-run-lock", str(scripts), str(jobs), str(ready)])
    wait_file(ready)
    busy, _ = try_run_lock(ns)
    h.send_signal(signal.SIGKILL)
    h.wait()
    free, _ = try_run_lock(ns)
    check("L3 运行锁被另一进程持有 → 拒绝（已有一个 PriceRadar 操作正在进行）；持有进程被强杀后自动释放",
          "已有一个 PriceRadar 操作正在进行" in busy and free == "acquired", (busy, free))

    # L4/L5: lock state cannot be confirmed (lock call fails with a non-busy errno) → refuse, never "free"
    import fcntl
    real_flock = fcntl.flock
    out = {}
    for code in (errno.ENOLCK, errno.EOPNOTSUPP, errno.EPERM):
        def failing(fd, op, _c=code):
            if op & fcntl.LOCK_UN:
                return real_flock(fd, op)
            raise OSError(_c, os.strerror(_c))
        fcntl.flock = failing
        try:
            out[errno.errorcode[code]] = (try_run_lock(ns)[0], try_guard(ns)[0])
        finally:
            fcntl.flock = real_flock
    check("L4 运行锁状态无法确认（ENOLCK / EOPNOTSUPP / EPERM）：一律拒绝（无法确认是否有其他 PriceRadar 操作），不当作空闲",
          all("无法确认是否有其他 PriceRadar 操作" in v[0] for v in out.values()), out)
    check("L5 采集锁状态无法确认（同上）：一律拒绝启动采集（无法确认是否还有采集进程在运行）",
          all("无法确认是否还有采集进程在运行" in v[1] for v in out.values()), out)

    # L6: lock file cannot be opened (folder refused) → refuse
    (jobs / ".collector.lock").unlink()
    os.chmod(str(jobs), 0o555)
    try:
        if os.geteuid() == 0:
            check("L6 采集锁文件无法打开（root 运行无法验证，跳过）", True)
        else:
            m6, _ = try_guard(ns)
            check("L6 采集锁文件无法打开（文件夹被拒绝写入）：拒绝启动采集", "无法确认是否还有采集进程在运行" in m6, m6)
    finally:
        os.chmod(str(jobs), 0o755)


def case_install_probe(install_sh, work):
    """The installer's "is PriceRadar running?" probe (heredoc cut out of the shipped install.sh), on real flock."""
    src = Path(install_sh).read_text(encoding="utf-8")
    probe = src.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    data_jobs, old_jobs = work / "probe" / "data_jobs", work / "probe" / "old_jobs"
    for d in (data_jobs, old_jobs):
        d.mkdir(parents=True)

    def run_probe():
        return subprocess.call([sys.executable, "-c", probe, str(old_jobs), str(data_jobs)])
    free = run_probe()
    (data_jobs / ".run.lock").write_text("")
    (old_jobs / ".collector.lock").write_text("")
    free_files = run_probe()
    out = {}
    for d, name in ((data_jobs, ".run.lock"), (old_jobs, ".collector.lock"), (data_jobs, ".collector.lock")):
        holder = subprocess.Popen([sys.executable, "-c",
                                   "import fcntl, sys, time; fh = open(sys.argv[1], 'a+'); "
                                   "fcntl.flock(fh.fileno(), fcntl.LOCK_EX); print('held', flush=True); time.sleep(30)",
                                   str(d / name)], stdout=subprocess.PIPE, universal_newlines=True)
        holder.stdout.readline()
        out["%s/%s" % (d.name, name)] = run_probe()
        holder.kill()
        holder.wait()
    after = run_probe()
    check("I9 安装程序的“是否在巡检”探测：数据文件夹或旧程序的运行锁 / 采集锁被持有 → 退出码 3（安装拒绝、不改任何文件）；"
          "锁空闲或锁文件不存在 → 0",
          free == 0 and free_files == 0 and set(out.values()) == {3} and after == 0, (free, free_files, out, after))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--role":
        role, scripts, jobs, ready = sys.argv[2:6]
        {"guard-then-die": role_guard_then_die, "hold-run-lock": role_hold_run_lock}[role](scripts, jobs, ready)
        return 0
    scripts, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if os.name != "posix":
        print("POSIX only")
        return 2
    work.mkdir(parents=True, exist_ok=True)
    fsio, _ = load(scripts, work / "jobs")
    cases = [(case_fsio, (fsio, work)), (case_locks, (scripts, work))]
    if len(sys.argv) > 3:
        cases.append((case_install_probe, (sys.argv[3], work)))
    for fn, args in cases:
        try:
            fn(*args)
        except BaseException as exc:  # noqa: BLE001
            import traceback
            check(fn.__name__ + " 崩溃", False, "%s: %s || %s" % (type(exc).__name__, exc, traceback.format_exc()[-400:]))
    import platform
    print("kernel: %s %s, python %s" % (platform.system(), platform.release(), platform.python_version()))
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  :: " + detail))
    n = sum(1 for _, ok, _ in RESULTS if ok)
    print("POSIX_KERNEL_TEST %d/%d" % (n, len(RESULTS)))
    return 0 if n == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
