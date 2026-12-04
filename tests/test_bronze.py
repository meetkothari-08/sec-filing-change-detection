from datetime import date

import pytest

from secdelta.storage.bronze import BronzeStore, cik10


def test_cik_is_zero_padded_to_ten_digits():
    assert cik10(320193) == "0000320193"
    assert cik10("19617") == "0000019617"


def test_write_once_writes_new_file(tmp_path):
    store = BronzeStore(tmp_path)
    path = store.filing_doc_path(320193, "0000320193-24-000123", "aapl-20240928.htm")
    result = store.write_once(path, b"<html>v1</html>")
    assert result.written
    assert path.read_bytes() == b"<html>v1</html>"
    assert result.n_bytes == len(b"<html>v1</html>")


def test_write_once_never_overwrites(tmp_path):
    store = BronzeStore(tmp_path)
    path = store.filing_doc_path(320193, "0000320193-24-000123", "aapl-20240928.htm")
    first = store.write_once(path, b"original")
    second = store.write_once(path, b"different")
    assert not second.written
    assert path.read_bytes() == b"original"
    assert second.sha256 == first.sha256


def test_write_leaves_no_temp_files(tmp_path):
    store = BronzeStore(tmp_path)
    path = store.companyfacts_path(320193, date(2026, 12, 3))
    store.write_once(path, b"{}")
    assert [p.name for p in path.parent.iterdir()] == ["2026-12-03.json"]


def test_snapshot_paths_are_dated(tmp_path):
    store = BronzeStore(tmp_path)
    p = store.submissions_path(320193, date(2026, 12, 3), "CIK0000320193.json")
    assert p.relative_to(tmp_path).as_posix() == (
        "submissions/0000320193/2026-12-03/CIK0000320193.json"
    )


def test_latest_companyfacts_picks_newest_snapshot(tmp_path):
    store = BronzeStore(tmp_path)
    assert store.latest_companyfacts(320193) is None
    for d in (date(2026, 1, 5), date(2026, 12, 3), date(2026, 6, 1)):
        store.write_once(store.companyfacts_path(320193, d), b"{}")
    assert store.latest_companyfacts(320193).name == "2026-12-03.json"


@pytest.mark.parametrize("bad", ["../../etc/passwd", "a/b.htm", "a\\b.htm", "", ".hidden"])
def test_unsafe_document_names_are_rejected(tmp_path, bad):
    with pytest.raises(ValueError, match="Unsafe filename"):
        BronzeStore(tmp_path).filing_doc_path(320193, "0000320193-24-000123", bad)


def test_malformed_accession_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="accession"):
        BronzeStore(tmp_path).filing_doc_path(320193, "../0000320193", "x.htm")
