"""v4.2.3-p5 paths-v1: recorded artifact paths always resolve inside THIS runtime.

Job and batch checkpoints record absolute paths (collect.run_dir, p5n_report_dir, …). When a runtime folder is copied
(a test copy such as C:\\PR5R, a reinstall, a moved install), those records still name the runtime they were written
in. Reading through them would make this runtime depend on — or, worse, act on — another runtime's files.

Rule: a recorded path that lies inside a PriceRadar runtime (an ancestor folder holding PRICERADAR_RUNTIME.json) other
than this one is mapped to the same relative path inside this runtime. It is never read from the other runtime; when
this runtime has no such file, it is simply missing here (the caller's own "missing" handling applies). Paths inside
this runtime, and paths outside any runtime (the development tree, test folders), are returned unchanged. Nothing
recorded is rewritten: resolution happens at read time only.
"""

from __future__ import annotations

from pathlib import Path

PATHS_RULES = "paths-v1"
RUNTIME_MARKER = "PRICERADAR_RUNTIME.json"
HOME = Path(__file__).resolve().parents[1]  # <runtime>/scripts/priceradar_paths.py → <runtime>


def runtime_root_of(p: Path) -> Path | None:
    """The PriceRadar runtime folder that contains p (nearest ancestor with the marker file), or None."""
    for a in Path(p).parents:
        try:
            if (a / RUNTIME_MARKER).is_file():
                return a
        except OSError:
            return None
    return None


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a).lower() == str(b).lower()


def localize(recorded: str | Path | None, *, home: Path | None = None) -> Path | None:
    """Resolve a recorded path for reading in this runtime (see module doc). None stays None."""
    if recorded in (None, ""):
        return None
    p = Path(recorded)
    home = Path(home) if home else HOME
    other = runtime_root_of(p)
    if other is None or _same(other, home):
        return p
    return home / p.relative_to(other)


def is_foreign(recorded: str | Path | None, *, home: Path | None = None) -> bool:
    """True when the recorded path names a file of ANOTHER PriceRadar runtime."""
    if recorded in (None, ""):
        return False
    other = runtime_root_of(Path(recorded))
    return other is not None and not _same(other, Path(home) if home else HOME)
