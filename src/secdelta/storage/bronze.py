"""Bronze layer: raw SEC downloads stored exactly as received, never modified.

Layout (all under `bronze_dir`):

    reference/company_tickers/{YYYY-MM-DD}.json          dated snapshot (changes over time)
    submissions/{cik10}/{YYYY-MM-DD}/{page}.json         dated snapshot (new filings appear)
    companyfacts/{cik10}/{YYYY-MM-DD}.json               dated snapshot (new facts appear)
    filings/{cik10}/{accession}/{primary_doc}            immutable: a filed document never changes

Two kinds of data, two rules (see docs/decisions/0002):
  - Filing documents never change once filed, so the file on disk *is* the cache:
    if it exists we never download it again.
  - JSON feeds (submissions, facts, ticker map) change over time, so each fetch is
    stored as a new dated snapshot instead of overwriting the old one.

Either way, nothing in bronze is ever overwritten: `write_once` refuses to.
"""

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# Primary document names come from SEC JSON. Validate them before using them in a path
# so a malformed value can never escape the bronze directory.
_SAFE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")


@dataclass(frozen=True)
class WriteResult:
    path: Path
    sha256: str
    n_bytes: int
    written: bool  # False if the file already existed and was left untouched


def cik10(cik: int | str) -> str:
    """Zero-pad a CIK to the 10 digits SEC uses in API URLs and our folder names."""
    return f"{int(cik):010d}"


def safe_filename(name: str) -> str:
    if not _SAFE_FILENAME.match(name) or ".." in name:
        raise ValueError(f"Unsafe filename from SEC metadata: {name!r}")
    return name


def check_accession(accession: str) -> str:
    if not _ACCESSION.match(accession):
        raise ValueError(f"Malformed accession number: {accession!r}")
    return accession


class BronzeStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    # ---- path builders -------------------------------------------------------------

    def ticker_map_path(self, snapshot: date) -> Path:
        return self.root / "reference" / "company_tickers" / f"{snapshot.isoformat()}.json"

    def submissions_path(self, cik: int | str, snapshot: date, page: str) -> Path:
        return self.root / "submissions" / cik10(cik) / snapshot.isoformat() / safe_filename(page)

    def companyfacts_path(self, cik: int | str, snapshot: date) -> Path:
        return self.root / "companyfacts" / cik10(cik) / f"{snapshot.isoformat()}.json"

    def filing_doc_path(self, cik: int | str, accession: str, primary_doc: str) -> Path:
        return (
            self.root
            / "filings"
            / cik10(cik)
            / check_accession(accession)
            / safe_filename(primary_doc)
        )

    def latest_submissions_dir(self, cik: int | str) -> Path | None:
        folder = self.root / "submissions" / cik10(cik)
        snapshots = sorted(p for p in folder.iterdir() if p.is_dir()) if folder.exists() else []
        return snapshots[-1] if snapshots else None

    def latest_companyfacts(self, cik: int | str) -> Path | None:
        folder = self.root / "companyfacts" / cik10(cik)
        snapshots = sorted(folder.glob("*.json")) if folder.exists() else []
        return snapshots[-1] if snapshots else None

    # ---- writing -------------------------------------------------------------------

    def write_once(self, path: Path, content: bytes) -> WriteResult:
        """Write `content` to `path` unless it already exists. Never overwrites.

        The bytes go to a temp file in the same folder first and are then renamed into
        place, so a crash mid-write can never leave a half-written file that later
        looks like a valid cached download.
        """
        if path.exists():
            existing = path.read_bytes()
            return WriteResult(path, _sha256(existing), len(existing), written=False)

        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return WriteResult(path, _sha256(content), len(content), written=True)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
