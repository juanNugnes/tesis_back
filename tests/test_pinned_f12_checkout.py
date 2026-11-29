import hashlib

import pytest

from scripts.normalize_pinned_f12_sources import normalize


def test_windows_checkout_is_normalized_only_when_published_hash_matches(tmp_path):
    source = b"print('fictitious source')\n"
    (tmp_path / "sample.py").write_bytes(source.replace(b"\n", b"\r\n"))
    (tmp_path / "SHA256SUMS").write_text(
        hashlib.sha256(source).hexdigest() + "  sample.py\n"
    )
    assert normalize(tmp_path) == 1
    assert (tmp_path / "sample.py").read_bytes() == source
    assert normalize(tmp_path) == 0


def test_source_conflict_does_not_partially_rewrite_files(tmp_path):
    good = b"print('fictitious source')\n"
    (tmp_path / "first.py").write_bytes(good.replace(b"\n", b"\r\n"))
    (tmp_path / "second.py").write_bytes(b"unexpected source\r\n")
    (tmp_path / "SHA256SUMS").write_text(
        hashlib.sha256(good).hexdigest()
        + "  first.py\n"
        + hashlib.sha256(good).hexdigest()
        + "  second.py\n"
    )
    before = (tmp_path / "first.py").read_bytes()
    with pytest.raises(ValueError, match="source mismatch"):
        normalize(tmp_path)
    assert (tmp_path / "first.py").read_bytes() == before
