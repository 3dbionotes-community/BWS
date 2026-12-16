import bisect
import csv
import json
import logging
import os
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

VRS_SUMMARY_SUFFIX = "_bws_summary.json"
EMV_SOFTWARE_VERSION = "0.7.2"
COLUMNS = ("emdb", "median", "q25", "q75", "source", "date", "sampling", "n_methods", "methods",
           "pdb", "version")

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class LocalResRow:
    emdb_id: str
    median: float
    quartile25: float
    quartile75: float
    source: str = "EMV"
    date: str = None
    sampling: float = None
    n_methods: int = None
    methods: tuple = ()
    pdb: str = None
    version: str = None

@dataclass(frozen=True)
class LocalResTable:
    path: str
    mtime: float          # last modified date of the file
    rows: dict            # "emd-xxxxx" -> LocalResRow
    sorted_medians: list  # sorted median list of all entries
    duplicates: int       # duplicate discarted total row number
    skipped: int          # invalid discarted total row number

    @property
    def date(self):
        return datetime.fromtimestamp(self.mtime, tz=timezone.utc).strftime("%Y-%m-%d")
    @property
    def sources(self):
        """Number of entries of each source."""
        return dict(Counter(row.source for row in self.rows.values()))

    def row_date(self, row):
        return row.date or self.date

    def get(self, emdb_id):
        return self.rows.get(normalize_emdb_id(emdb_id))

    def rank(self, median):
        if not self.sorted_medians:
            return None
        position = bisect.bisect_right(self.sorted_medians, median) # Counts (<=) medians of entries, not just (<)
        return int(position / len(self.sorted_medians) * 100)


def normalize_emdb_id(emdb_id):
    return emdb_id.strip().lower()

def _parse_float(value):
    number = float(value)
    if number <= 0:
        raise ValueError("non-positive value: %s" % value)
    return number

def _optional(fields, index, convert=str):
    """Optional column (missing or empty -> None)."""
    if index >= len(fields) or not fields[index].strip():
        return None
    return convert(fields[index].strip())

def _parse_row(fields):
    methods = _optional(fields, 8)
    return LocalResRow(
        emdb_id=normalize_emdb_id(fields[0]),
        median=_parse_float(fields[1]),
        quartile25=_parse_float(fields[2]),
        quartile75=_parse_float(fields[3]),
        source=_optional(fields, 4) or "EMV",
        date=_optional(fields, 5),
        sampling=_optional(fields, 6, float),
        n_methods=_optional(fields, 7, int),
        methods=tuple(methods.split(",")) if methods else (),
        pdb=_optional(fields, 9),
        version=_optional(fields, 10),
    )

def read_table(path):
    rows = {}
    duplicates = 0
    skipped = 0
    with open(path, newline="") as tsv_file:
        for line_number, fields in enumerate(csv.reader(tsv_file, delimiter="\t"), start=1):
            if not fields or not fields[0].strip():
                continue
            if fields[0].strip().lower() == COLUMNS[0]:
                continue  # header of the combined table
            try:
                row = _parse_row(fields)
            except (IndexError, ValueError) as exc:
                skipped += 1
                logger.warning("%s:%d skipped (%s)", path, line_number, exc)
                continue
            if row.emdb_id in rows:
                duplicates += 1
            rows[row.emdb_id] = row
    return LocalResTable(
        path=path,
        mtime=os.path.getmtime(path),
        rows=rows,
        sorted_medians=sorted(row.median for row in rows.values()),
        duplicates=duplicates,
        skipped=skipped,
    )


_cache = {}
_lock = threading.Lock()


def get_table(path):
    """Returns the table. Only re-reads if the file has changed"""
    mtime = os.path.getmtime(path)
    with _lock:
        table = _cache.get(path)
        if table is None or table.mtime != mtime:
            table = read_table(path)
            _cache[path] = table
            logger.info(
                "Loaded %s: %d entries, %d duplicates dropped, %d rows skipped",
                path, len(table.rows), table.duplicates, table.skipped,
            )
        return table


def vrs_row(summary):
    """Row from one VRS summary, or None if it has no usable consensus."""
    consensus = summary.get("consensus")
    if not consensus:
        return None
    methods = tuple(consensus.get("methods") or ())
    sampling = summary.get("sampling")
    return LocalResRow(
        emdb_id=normalize_emdb_id(summary["emdb"]),
        median=_parse_float(consensus["median"]),
        quartile25=_parse_float(consensus["q25"]),
        quartile75=_parse_float(consensus["q75"]),
        source="VRS",
        date=summary.get("date"),
        sampling=float(sampling) if sampling is not None else None,
        n_methods=consensus.get("n_methods", len(methods)),
        methods=methods,
        pdb=(summary.get("pdb") or "").lower() or None,
        version="VRS summary v%s" % summary.get("summary_version", "?"),
    )


def _preferred(row):
    """Several summaries for one map (one per PDB): most methods, then most recent."""
    return (row.n_methods or 0, row.date or "")


def read_vrs_consensus(vrs_dir, log=logger):
    """
    Walk <vrs_dir>/EMD-xxxxx/ and read the consensus of each summary.
    Returns ({emdb: LocalResRow}, number of summaries without consensus).
    """
    rows = {}
    without = 0
    for entry in sorted(os.listdir(vrs_dir)):
        entry_dir = os.path.join(vrs_dir, entry)
        if not entry.lower().startswith("emd-") or not os.path.isdir(entry_dir):
            continue
        for fname in sorted(os.listdir(entry_dir)):
            if not fname.endswith(VRS_SUMMARY_SUFFIX):
                continue
            try:
                with open(os.path.join(entry_dir, fname)) as json_file:
                    row = vrs_row(json.load(json_file))
            except (OSError, KeyError, TypeError, ValueError) as exc:
                log.warning("%s/%s skipped (%s)", entry, fname, exc)
                continue
            if row is None:
                without += 1
                continue
            current = rows.get(row.emdb_id)
            if current is None or _preferred(row) > _preferred(current):
                rows[row.emdb_id] = row
    return rows, without


def combine(emv_table, vrs_rows):
    """
    EMV rows (dated with their table) replaced by the VRS rows of the same map.
    emv_table may be None (no EMV table).
    """
    rows = {}
    if emv_table is not None:
        for emdb, row in emv_table.rows.items():
            rows[emdb] = LocalResRow(
                emdb_id=emdb, median=row.median, quartile25=row.quartile25,
                quartile75=row.quartile75, source="EMV", date=emv_table.date,
                version=EMV_SOFTWARE_VERSION)
    rows.update(vrs_rows)
    return rows


def _format(value):
    if value is None:
        return ""
    if isinstance(value, tuple):
        return ",".join(value)
    return str(value)


def write_table(rows, path):
    """TSV with header, sorted by EMDB ID; written to a temporary file and renamed."""
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", newline="") as tsv_file:
        writer = csv.writer(tsv_file, delimiter="\t", lineterminator="\n")
        writer.writerow(COLUMNS)
        for emdb in sorted(rows):
            row = rows[emdb]
            writer.writerow([_format(value) for value in (
                row.emdb_id, row.median, row.quartile25, row.quartile75, row.source, row.date,
                row.sampling, row.n_methods, row.methods, row.pdb, row.version)])
    os.replace(tmp_path, path)


def consensus_content(db_id, row, table, emv_stats=None):
    """
    Body of emv/<id>/localresolution/consensus/.
    emv_stats: EMV stats JSON of the entry (only for EMV rows: sampling and warnings).
    """
    emv_stats = (emv_stats or {}) if row.source == "EMV" else {}
    data = {"threshold": 2}
    sampling = row.sampling if row.sampling is not None else emv_stats.get("data", {}).get("sampling")
    if sampling is not None:
        data["sampling"] = sampling
    data["metrics"] = [
        {"resolutionMedian": row.median, "unit": "Angstrom"},
        {"quartile25": row.quartile25, "unit": "Angstrom"},
        {"quartile75": row.quartile75, "unit": "Angstrom"},
    ]
    if row.methods:
        data["methods"] = list(row.methods)
    if row.n_methods is not None:
        data["n_methods"] = row.n_methods

    entry = {"date": table.row_date(row), "volume_map": db_id}
    if row.pdb:
        entry["model"] = row.pdb
    return {
        "resource": "%s-LocalResolution-Consensus" % row.source,
        "method_type": "Local Resolution Consensus",
        "software_version": emv_stats.get("software_version") or row.version or EMV_SOFTWARE_VERSION,
        "source": row.source,
        "entry": entry,
        "data": data,
        "warnings": emv_stats.get("warnings", []),
        "errors": emv_stats.get("errors", []),
    }


def rank_content(db_id, row, table):
    """Body of emv/<id>/localresolution/rank/ (ranking over the combined table)."""
    return {
        "resource": "%s-LocalResolution-DB_Rank" % row.source,
        "method_type": "Local Resolution",
        "software_version": row.version or EMV_SOFTWARE_VERSION,
        "source": row.source,
        "entry": {
            "date": table.row_date(row),
            "volume_map": db_id,
        },
        "data": {
            "resolution": row.median,
            "rank": table.rank(row.median),
            "n_entries": len(table.rows),
            "n_entries_by_source": table.sources,
        },
    }

