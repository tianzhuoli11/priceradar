import hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1])
t = {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
     for p in sorted(d.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
print(len(t), hashlib.sha256(json.dumps(t, sort_keys=True).encode()).hexdigest()[:16])
