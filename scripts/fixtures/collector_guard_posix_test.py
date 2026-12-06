"""
Offline POSIX test of p10_skill_entry.collector_guard (v4.2.1 macOS fix: no `ps`, flock inherited by the collector).

  python scripts/fixtures/collector_guard_posix_test.py --emit OUT.py     (any Python ≥ 3.9: extracts the REAL function)
  python3 OUT.py WORKDIR                                                  (POSIX Python ≥ 3.6: runs the scenarios)

The emitted file contains the exact body of collector_guard from scripts/p10_skill_entry.py (type annotations removed
only) plus stubs for Refused / JOBS_ROOT / p5p, and a launcher that passes the lock exactly like
p5p_fast_price_batch.p5f_collect does. Never contacts JD; starts only `sleep`-style Python children.
"""

import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

HARNESS = r'''
import errno, json, os, signal, subprocess, sys, time
from contextlib import contextmanager
from pathlib import Path

class Refused(Exception):
    def __init__(self, msg, code=2, **extra):
        super().__init__(msg)
        self.code, self.extra = code, extra

EXIT_HUMAN = 3
WORK = Path(sys.argv[1]).resolve()
JOBS_ROOT = WORK / "artifacts" / "workbuddy_jobs"

class _P5P(object):
    COLLECTOR_PASS_FDS = ()
    @staticmethod
    def now_stamp():
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
p5p = _P5P()

# ---------------- extracted from scripts/p10_skill_entry.py ----------------
__GUARD__
# ---------------- end of extracted code ----------------

def launch(cmd):  # same keyword expression as p5p_fast_price_batch.p5f_collect
    return subprocess.run(cmd, **({"pass_fds": p5p.COLLECTOR_PASS_FDS} if p5p.COLLECTOR_PASS_FDS else {}))

def role(name):
    if name == "hold":            # acquire and sit for 4 s, no child
        with collector_guard():
            print("ACQUIRED", flush=True); time.sleep(4)
    elif name == "hold_child":    # acquire, start a 6 s "collector" child, wait for it (entry gets SIGKILLed meanwhile)
        with collector_guard():
            print("ACQUIRED", flush=True)
            launch([sys.executable, "-c", "import time; time.sleep(6)"])
    elif name == "crash":         # acquire, then die without cleanup
        with collector_guard():
            print("ACQUIRED", flush=True); os.kill(os.getpid(), signal.SIGKILL)
    elif name == "try":
        try:
            with collector_guard():
                print("RESULT=ACQUIRED", flush=True)
        except Refused as exc:
            print("RESULT=REFUSED code=%s msg=%s holder=%s" % (exc.code, exc, exc.extra.get("collector_lock_holder")), flush=True)

def spawn(name, env=None):
    p = subprocess.Popen([sys.executable, __file__, str(WORK), name], stdout=subprocess.PIPE, universal_newlines=True,
                         env=env or os.environ)
    assert p.stdout.readline().strip() == "ACQUIRED"
    return p

def attempt(env=None):
    out = subprocess.run([sys.executable, __file__, str(WORK), "try"], stdout=subprocess.PIPE, universal_newlines=True,
                         env=env or os.environ).stdout
    return out.strip().split("RESULT=", 1)[-1]

def main():
    res = []
    ok = lambda cid, cond, d="": res.append((cid, bool(cond), d))
    # fake `ps` that is denied, first on PATH (what WorkBuddy's sandbox does); must never be needed
    fake = WORK / "deny-bin"; fake.mkdir(parents=True, exist_ok=True)
    (fake / "ps").write_text("#!/bin/sh\necho DENIED >> %s\nexit 1\n" % (WORK / "ps_calls.log")); os.chmod(str(fake / "ps"), 0o755)
    env = dict(os.environ, PATH="%s:%s" % (fake, os.environ.get("PATH", "")))

    r = attempt(env); ok("free_lock", r == "ACQUIRED", r)
    a = spawn("hold", env); r = attempt(env); a.wait()
    ok("concurrent_refused", r.startswith("REFUSED code=3") and "仍有一个京东采集进程在运行" in r and "entry_pid" in r, r)
    r = attempt(env); ok("released_after_exit", r == "ACQUIRED", r)

    a = spawn("hold_child", env); time.sleep(1.0)
    os.kill(a.pid, signal.SIGKILL); a.wait()                     # entry killed, collector child keeps running
    r1 = attempt(env)
    ok("orphan_collector_keeps_lock", r1.startswith("REFUSED code=3"), r1)
    time.sleep(6.5)                                              # child finishes → kernel drops the lock
    r2 = attempt(env); ok("released_when_orphan_exits", r2 == "ACQUIRED", r2)

    a = spawn("crash", env); a.wait()
    r = attempt(env); ok("no_stale_lock_after_crash", a.returncode == -signal.SIGKILL and r == "ACQUIRED", (a.returncode, r))

    ok("ps_never_called", not (WORK / "ps_calls.log").exists(), "")
    ro = WORK / "ro"; (ro / "artifacts").mkdir(parents=True, exist_ok=True); os.chmod(str(ro / "artifacts"), 0o555)
    os.chmod(str(WORK), 0o755); os.chmod(str(ro), 0o755)
    as_user = ["runuser", "-u", "nobody", "--"] if os.geteuid() == 0 else []  # root ignores directory permissions
    out = subprocess.run(as_user + [sys.executable, __file__, str(ro), "try"], stdout=subprocess.PIPE,
                         universal_newlines=True, env=env).stdout.strip().split("RESULT=", 1)[-1]
    os.chmod(str(ro / "artifacts"), 0o755)
    ok("unusable_lock_refuses", out.startswith("REFUSED") and "无法确认" in out and "code=2" in out,
       (out, "as nobody" if as_user else "as user"))
    for cid, good, d in res:
        print(("PASS " if good else "FAIL ") + cid + " :: " + str(d)[:200])
    print("POSIX_GUARD_RESULT passed=%d failed=%d" % (sum(g for _, g, _ in res), sum(not g for _, g, _ in res)))
    return 0 if all(g for _, g, _ in res) else 1

if __name__ == "__main__":
    sys.exit(role(sys.argv[2]) or 0 if len(sys.argv) > 2 else main())
'''


class _Strip(ast.NodeTransformer):
    def visit_FunctionDef(self, node):  # noqa: N802
        node.returns = None
        for a in node.args.args + node.args.kwonlyargs:
            a.annotation = None
        self.generic_visit(node)
        return node


def emit(out: Path) -> None:
    src = (ROOT / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "collector_guard")
    const = next(n for n in ast.parse(src).body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "COLLECTOR_LOCK_NAME" for t in n.targets))
    code = ast.unparse(const) + "\n\n" + ast.unparse(_Strip().visit(fn))
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    if names & {"subprocess", "Popen", "system", "popen", "check_output"} or "ps" in [
            t.value for t in ast.walk(fn) if isinstance(t, ast.Constant)]:
        raise SystemExit("collector_guard must not list processes")
    p5p_src = (ROOT / "scripts" / "p5p_fast_price_batch.py").read_text(encoding="utf-8")
    if '**({"pass_fds": COLLECTOR_PASS_FDS} if COLLECTOR_PASS_FDS else {})' not in p5p_src:
        raise SystemExit("p5p no longer passes the collector lock to p5f")
    out.write_text(HARNESS.replace("__GUARD__", code), encoding="utf-8", newline="\n")
    print(f"emitted {out}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--emit":
        emit(Path(sys.argv[2]))
    else:
        raise SystemExit(__doc__)
