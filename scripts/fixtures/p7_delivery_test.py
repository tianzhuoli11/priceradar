"""Offline checks for the p5 -> p7 Windows patch applier.

Builds a tiny fake runtime and payload. Does not read the official runtime, does not access JD,
and does not apply the patch to any installed PriceRadar.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APPLY = REPO / "packaging" / "windows-v4.2" / "patch_p7" / "apply_patch.py"
BUILDER = REPO / "packaging" / "windows-v4.2" / "build_patch_p7.py"
SKILL = REPO / "packaging" / "windows-v4.2" / "skill" / "SKILL.md"

OLD = "MAX_BATCH = 5\n"
NEW = "MAX_BATCH = 10\n"
USER = "synthetic-user-data\n"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_apply(payload: Path):
    shutil.copy2(APPLY, payload / "apply_patch.py")
    spec = importlib.util.spec_from_file_location("apply_patch_p7_test", payload / "apply_patch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_runtime(rt: Path, version: str, body: str) -> None:
    (rt / "scripts").mkdir(parents=True)
    (rt / "scripts" / "p10_skill_entry.py").write_text(body, encoding="utf-8")
    (rt / "VERSION").write_text(version + "\n", encoding="utf-8")
    (rt / "MANIFEST.json").write_text("{}\n", encoding="utf-8")
    (rt / "PRICERADAR_RUNTIME.json").write_text('{"version":"%s"}\n' % version, encoding="utf-8")
    (rt / "artifacts" / "workbuddy_jobs").mkdir(parents=True)
    (rt / "artifacts" / "workbuddy_jobs" / "keep.txt").write_text(USER, encoding="utf-8")
    (rt / "inbox").mkdir()
    (rt / "inbox" / "note.txt").write_text(USER, encoding="utf-8")


def write_payload(pay: Path, rt_files: dict[str, str]) -> dict:
    runtime = pay / "runtime"
    for rel, text in rt_files.items():
        dest = runtime / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    return {rel: sha(runtime / rel) for rel in rt_files}


def manifest(pay: Path, base: dict, files: dict, new_files: list[str]) -> None:
    (pay / "patch_manifest.json").write_text(json.dumps({
        "from": "4.2.3-p5", "to": "4.2.3-p7", "base": base, "files": files, "new_files": new_files,
    }), encoding="utf-8")


def user_hashes(rt: Path) -> tuple[str, str]:
    return (sha(rt / "artifacts" / "workbuddy_jobs" / "keep.txt"), sha(rt / "inbox" / "note.txt"))


def main() -> int:
    if not APPLY.is_file() or not BUILDER.is_file():
        print("FAIL packaging patch_p7 sources are missing")
        return 1
    spec = importlib.util.spec_from_file_location("build_patch_p7", BUILDER)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    required = set(builder.REQUIRED_CHANGED)
    for name in ("scripts/p5_bsk_runtime.py", "scripts/p10_skill_entry.py", "scripts/priceradar_run_recovery.py"):
        if name not in required:
            print("FAIL cumulative list missing", name)
            return 1
    for name in ("scripts/fixtures/p5_single_page_no_pager_test.py", "scripts/fixtures/p7_batch_10_sku_test.py"):
        if name not in builder.NEW_FILES:
            print("FAIL new-file list missing", name)
            return 1
    skill = SKILL.read_text(encoding="utf-8")
    if "runtime_required: 4.2.3-p7" not in skill or "version: 4.2.3-p7" not in skill:
        print("FAIL skill does not require 4.2.3-p7")
        return 1

    with tempfile.TemporaryDirectory(prefix="p7del_") as td:
        root = Path(td)
        base_rt = root / "base"
        write_runtime(base_rt, "4.2.3-p5", OLD)
        base_hashes = {
            "scripts/p10_skill_entry.py": sha(base_rt / "scripts" / "p10_skill_entry.py"),
            "VERSION": sha(base_rt / "VERSION"),
            "MANIFEST.json": sha(base_rt / "MANIFEST.json"),
            "PRICERADAR_RUNTIME.json": sha(base_rt / "PRICERADAR_RUNTIME.json"),
        }
        pay = root / "payload"
        files = write_payload(pay, {
            "scripts/p10_skill_entry.py": NEW,
            "scripts/fixtures/extra_test.py": "new test\n",
            "VERSION": "4.2.3-p7\n",
            "MANIFEST.json": '{"version":"4.2.3-p7"}\n',
            "PRICERADAR_RUNTIME.json": '{"version":"4.2.3-p7"}\n',
        })
        manifest(pay, base_hashes, files, ["scripts/fixtures/extra_test.py"])
        mod = load_apply(pay)
        before = user_hashes(base_rt)

        wrong = root / "wrongver"
        shutil.copytree(base_rt, wrong)
        (wrong / "VERSION").write_text("4.2.3-p4\n", encoding="utf-8")
        rc = mod.main(["apply_patch.py", str(wrong)])
        if rc == 0 or (wrong / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8") != OLD:
            print("FAIL version mismatch was applied")
            return 1
        if list(wrong.parent.glob("patch-backup-*")):
            print("FAIL version mismatch created a backup")
            return 1

        rc = mod.main(["apply_patch.py", str(root / "missing")])
        if rc == 0:
            print("FAIL missing path was accepted")
            return 1

        edited = root / "edited"
        shutil.copytree(base_rt, edited)
        (edited / "scripts" / "p10_skill_entry.py").write_text("MAX_BATCH = 7\n", encoding="utf-8")
        rc = mod.main(["apply_patch.py", str(edited)])
        if rc == 0 or (edited / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8") != "MAX_BATCH = 7\n":
            print("FAIL edited runtime was overwritten")
            return 1

        corrupt_rt = root / "corrupt"
        shutil.copytree(base_rt, corrupt_rt)
        (pay / "runtime" / "PRICERADAR_RUNTIME.json").write_text('{"version":"damaged"}\n', encoding="utf-8")
        rc = mod.main(["apply_patch.py", str(corrupt_rt)])
        if rc == 0:
            print("FAIL damaged payload was accepted")
            return 1
        if (corrupt_rt / "VERSION").read_text(encoding="utf-8").strip() != "4.2.3-p5":
            print("FAIL damaged payload left a new version")
            return 1
        if (corrupt_rt / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8") != OLD:
            print("FAIL damaged payload left a partial overwrite")
            return 1
        if user_hashes(corrupt_rt) != before:
            print("FAIL damaged payload changed user data")
            return 1
        (pay / "runtime" / "PRICERADAR_RUNTIME.json").write_text('{"version":"4.2.3-p7"}\n', encoding="utf-8")

        rc = mod.main(["apply_patch.py", str(base_rt)])
        if rc != 0 or (base_rt / "VERSION").read_text(encoding="utf-8").strip() != "4.2.3-p7":
            print("FAIL update did not reach 4.2.3-p7")
            return 1
        if (base_rt / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8") != NEW:
            print("FAIL update did not write the new program file")
            return 1
        if not (base_rt / "scripts" / "fixtures" / "extra_test.py").is_file():
            print("FAIL new file was not added")
            return 1
        if user_hashes(base_rt) != before:
            print("FAIL update changed user data")
            return 1
        backups = []
        for b in base_rt.parent.glob("patch-backup-4.2.3-p5-*"):
            meta_path = b / "patch_backup.json"
            if not meta_path.is_file():
                continue
            if json.loads(meta_path.read_text(encoding="utf-8")).get("runtime") == str(base_rt.resolve()):
                backups.append(b)
        if len(backups) != 1 or not (backups[0] / "scripts" / "p10_skill_entry.py").is_file():
            print("FAIL backup was not kept")
            return 1

        rc = mod.main(["apply_patch.py", "--rollback", str(base_rt)])
        if rc != 0 or (base_rt / "VERSION").read_text(encoding="utf-8").strip() != "4.2.3-p5":
            print("FAIL rollback did not restore 4.2.3-p5")
            return 1
        if (base_rt / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8") != OLD:
            print("FAIL rollback did not restore the program file")
            return 1
        if (base_rt / "scripts" / "fixtures" / "extra_test.py").exists():
            print("FAIL rollback left the new file")
            return 1
        if user_hashes(base_rt) != before:
            print("FAIL rollback changed user data")
            return 1

    print("P7_DELIVERY_TEST OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
