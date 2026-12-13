"""L2 isolation guard (test only, via PYTHONPATH): every PriceRadar Python process of the L2 run (entry + p5f child)
fails any open / listdir / scandir under the official runtime, and logs the attempt."""
import json, os, sys, time
_RAW = os.environ.get("PR_L2_FORBID", "")
try:  # plain prefixes separated by "|" (a JSON list is accepted too); anything unparsable stops the process (fail closed)
    _F = [x.strip().replace("/", "\\").lower() for x in (json.loads(_RAW) if _RAW.strip().startswith("[") else _RAW.split("|")) if x.strip()]
except Exception as _e:
    sys.stderr.write(f"L2 isolation guard: PR_L2_FORBID unparsable ({_e}); refusing to run unguarded" + chr(10))
    raise SystemExit(97)
if _RAW and not _F:
    sys.stderr.write("L2 isolation guard: PR_L2_FORBID empty after parsing; refusing to run unguarded" + chr(10))
    raise SystemExit(97)
_LOG = os.environ.get("PR_L2_GUARD_LOG")
def _hook(ev, args):
    if ev in ("open", "os.listdir", "os.scandir") and args and _F:
        p = args[0]
        if isinstance(p, (str, bytes, os.PathLike)):
            try:
                s = os.fsdecode(p).replace("/", "\\").lower()
            except Exception:
                return
            if any(s.startswith(f) for f in _F):
                if _LOG:
                    try:
                        with open(_LOG, "a", encoding="utf-8") as fh:  # the log itself is outside the forbidden tree
                            fh.write(json.dumps({"t": time.time(), "pid": os.getpid(), "ev": ev, "path": s}) + "\n")
                    except Exception:
                        pass
                raise PermissionError(f"L2 isolation guard: {ev} {s}")
sys.addaudithook(_hook)
