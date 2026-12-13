"""Positive control for the L2 guard: under the guard, reading an official-runtime file must fail; reading PR5R must work."""
import sys
from pathlib import Path
OFF = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime\PRICERADAR_RUNTIME.json")
LOC = Path(r"C:\PR5R\runtime\PRICERADAR_RUNTIME.json")
res = {}
for k, p in (("official", OFF), ("local", LOC)):
    try:
        p.read_bytes(); res[k] = "read"
    except PermissionError as e:
        res[k] = "BLOCKED"
print(res)
sys.exit(0 if res == {"official": "BLOCKED", "local": "read"} else 1)
