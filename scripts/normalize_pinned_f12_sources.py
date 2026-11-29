"""Restore LF checkout bytes only after all pinned source hashes are verified."""

import hashlib
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[1] / "vendor/modera_f12_94ff3a8"


def normalize(root=VENDOR):
    planned = []
    for line in (root / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        expected, relative = line.split("  ", 1)
        path = root / relative
        canonical = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(canonical).hexdigest() != expected:
            raise ValueError(f"Published F12 source mismatch: {relative}")
        planned.append((path, canonical))
    changed = 0
    for path, canonical in planned:
        if path.read_bytes() != canonical:
            path.write_bytes(canonical)
            changed += 1
    return changed


if __name__ == "__main__":
    print(f"PASS: pinned F12 sources verified; {normalize()} files normalized to LF")
