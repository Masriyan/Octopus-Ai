"""Offline evidence storage and deterministic triage. No execution or enrichment."""

import hashlib
import json
import math
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


MAX_BYTES = 2 * 1024 * 1024
MAX_RECORDS = 10_000
MAX_DEPTH = 64
MAX_CASE_BYTES = 20 * 1024 * 1024
MAX_CASE_RECORDS = 50_000
MAX_CASE_FILES = 50
RULE_VERSION = "powershell-encoded-command-v1"
NOTICE = "Suspicious, not proven malicious. ATT&CK mapping is a candidate only; analyst validation is required."

# Match an executable token followed by a supported flag, not arbitrary prose
# mentioning PowerShell or parameter names embedded inside other words.
POWERSHELL = re.compile(
    r'''(?:^|\s)(?:"(?:[^"\r\n]*[\\/])?(?:powershell|pwsh)(?:\.exe)?"|'(?:[^'\r\n]*[\\/])?(?:powershell|pwsh)(?:\.exe)?'|(?:[^\s"']*[\\/])?(?:powershell|pwsh)(?:\.exe)?)(?=\s|$)''',
    re.IGNORECASE,
)
ENCODED_FLAG = re.compile(
    r'(?:^|\s)["\']?-(?:e|ec|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)["\']?(?=\s|$)',
    re.IGNORECASE,
)


class InvestigationError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _id():
    return str(uuid4())


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _text(value, name, limit, allow_empty=False):
    if not isinstance(value, str) or len(value) > limit or (not allow_empty and not value.strip()):
        raise InvestigationError(400, f"Invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise InvestigationError(400, f"Invalid {name}") from None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise InvestigationError(400, f"Invalid {name}")
    return value


def parse_evidence(raw, format):
    """Validate original UTF-8 JSON/JSONL without normalizing stored bytes."""
    if len(raw) > MAX_BYTES:
        raise InvestigationError(413, "Evidence exceeds 2 MiB")
    if format not in ("json", "jsonl"):
        raise InvestigationError(400, "Format must be json or jsonl")

    def reject_constant(value):
        raise ValueError("Nonfinite JSON")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def load(text):
        return json.loads(text, parse_constant=reject_constant, object_pairs_hook=unique_object)

    try:
        text = raw.decode("utf-8")
        if format == "json":
            value = load(text)
            records = value if isinstance(value, list) else [value]
        else:
            records = []
            for line in text.splitlines():
                if line.strip():
                    if len(records) >= MAX_RECORDS:
                        raise InvestigationError(413, "Too many evidence records")
                    records.append(load(line))
        if len(records) > MAX_RECORDS:
            raise InvestigationError(413, "Too many evidence records")
        if not records or any(not isinstance(record, dict) for record in records):
            raise ValueError("Expected nonempty object records")
        stack = [(record, 1) for record in records]
        while stack:
            value, depth = stack.pop()
            if depth > MAX_DEPTH:
                raise InvestigationError(413, "JSON nesting exceeds limit")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Nonfinite JSON")
            if isinstance(value, str):
                value.encode("utf-8")
            elif isinstance(value, dict):
                for key, item in value.items():
                    key.encode("utf-8")
                    stack.append((item, depth + 1))
            elif isinstance(value, list):
                stack.extend((item, depth + 1) for item in value)
        return records
    except RecursionError:
        raise InvestigationError(413, "JSON nesting exceeds limit") from None
    except (ValueError, UnicodeError):
        raise InvestigationError(400, "Invalid UTF-8 JSON: expected finite object records with unique keys") from None


SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL REFERENCES investigations(id),
    filename TEXT NOT NULL, format TEXT NOT NULL, original BLOB NOT NULL,
    sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, record_count INTEGER NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(investigation_id, id)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL REFERENCES investigations(id),
    rule_version TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL, manifest TEXT NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(investigation_id, rule_version, snapshot_sha256),
    UNIQUE(investigation_id, id)
);
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL, run_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL, record_index INTEGER NOT NULL, matched_fields TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(investigation_id, run_id) REFERENCES runs(investigation_id, id),
    FOREIGN KEY(investigation_id, evidence_id) REFERENCES evidence(investigation_id, id),
    UNIQUE(run_id, evidence_id, record_index)
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL REFERENCES investigations(id),
    kind TEXT NOT NULL, subject_id TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_case ON evidence(investigation_id);
CREATE INDEX IF NOT EXISTS events_case ON events(investigation_id);
"""


class InvestigationStore:
    def __init__(self, db_path=None):
        # Resolve config only at first use, not when the router is imported.
        self.db_path = Path(db_path) if db_path is not None else None

    @contextmanager
    def _transaction(self):
        if self.db_path is None:
            import config

            path = Path(config.get_data_dir()) / "investigations.sqlite3"
        else:
            path = self.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except sqlite3.OperationalError as exc:
            db.rollback()
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise InvestigationError(409, "Investigation store is busy; retry") from None
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _case(self, db, case_id):
        row = db.execute("SELECT * FROM investigations WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            raise InvestigationError(404, "Investigation not found")
        return dict(row)

    def _event(self, db, case_id, kind, subject_id):
        db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)", (_id(), case_id, kind, subject_id, _now()))

    def create(self, title, description=""):
        title = _text(title, "title", 200).strip()
        description = _text(description, "description", 2000, allow_empty=True)
        case = dict(id=_id(), title=title, description=description, created_at=_now())
        with self._transaction() as db:
            db.execute("INSERT INTO investigations VALUES (?, ?, ?, ?)", tuple(case.values()))
            self._event(db, case["id"], "investigation_created", case["id"])
        return case

    def list(self, limit=50, offset=0):
        if not 1 <= limit <= 100 or offset < 0:
            raise InvestigationError(400, "Invalid pagination")
        with self._transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM investigations ORDER BY created_at, id LIMIT ? OFFSET ?", (limit, offset)
            )]

    def get(self, case_id):
        with self._transaction() as db:
            return self._case(db, case_id)

    def import_evidence(self, case_id, raw, filename, format):
        filename = _text(filename, "filename metadata", 255)
        records = parse_evidence(raw, format)
        evidence = dict(id=_id(), investigation_id=case_id, filename=filename, format=format,
                        sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw),
                        record_count=len(records), created_at=_now())
        with self._transaction() as db:
            self._case(db, case_id)
            totals = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0), COALESCE(SUM(record_count), 0) "
                "FROM evidence WHERE investigation_id = ?", (case_id,)
            ).fetchone()
            if totals[0] >= MAX_CASE_FILES or totals[1] + len(raw) > MAX_CASE_BYTES or totals[2] + len(records) > MAX_CASE_RECORDS:
                raise InvestigationError(413, "Investigation evidence capacity exceeded")
            db.execute(
                "INSERT INTO evidence (id, investigation_id, filename, format, sha256, size_bytes, record_count, created_at, original) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (*evidence.values(), raw)
            )
            self._event(db, case_id, "evidence_imported", evidence["id"])
        return evidence

    def _verified(self, db, case_id):
        manifest, parsed = [], []
        for row in db.execute("SELECT * FROM evidence WHERE investigation_id = ? ORDER BY id", (case_id,)):
            item = dict(row)
            raw = item.pop("original")
            if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != item["sha256"] or len(raw) != item["size_bytes"]:
                raise InvestigationError(409, "Evidence integrity verification failed")
            try:
                records = parse_evidence(raw, item["format"])
            except InvestigationError:
                raise InvestigationError(409, "Stored evidence is invalid") from None
            if len(records) != item["record_count"]:
                raise InvestigationError(409, "Evidence record count verification failed")
            manifest.append(item)
            parsed.append((item["id"], records))
        return manifest, parsed

    def _run(self, db, row):
        run = dict(row)
        run["manifest"] = json.loads(run["manifest"])
        run["findings"] = []
        for row in db.execute(
            "SELECT * FROM findings WHERE investigation_id = ? AND run_id = ? ORDER BY evidence_id, record_index",
            (run["investigation_id"], run["id"]),
        ):
            finding = dict(row)
            finding["matched_fields"] = json.loads(finding["matched_fields"])
            finding.update(label="suspicious", assessment=NOTICE, attack_candidate="T1059.001",
                           rule_version=run["rule_version"])
            run["findings"].append(finding)
        return run

    def analyze(self, case_id):
        with self._transaction() as db:
            self._case(db, case_id)
            manifest, parsed = self._verified(db, case_id)
            if not manifest:
                raise InvestigationError(409, "Import evidence before analysis")
            snapshot = hashlib.sha256(_json(manifest).encode()).hexdigest()
            existing = db.execute(
                "SELECT * FROM runs WHERE investigation_id = ? AND rule_version = ? AND snapshot_sha256 = ?",
                (case_id, RULE_VERSION, snapshot),
            ).fetchone()
            if existing is not None:
                return self._run(db, existing)
            run_id, timestamp = _id(), _now()
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                       (run_id, case_id, RULE_VERSION, snapshot, _json(manifest), timestamp))
            for evidence_id, records in parsed:
                for index, record in enumerate(records):
                    fields = []
                    for field in ("CommandLine", "command_line"):
                        command = record.get(field)
                        if not isinstance(command, str):
                            continue
                        executable = POWERSHELL.search(command)
                        if executable and ENCODED_FLAG.search(command, executable.end()):
                            fields.append(field)
                    if fields:
                        db.execute("INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (_id(), case_id, run_id, evidence_id, index, _json(fields), timestamp))
            self._event(db, case_id, "analysis_completed", run_id)
            return self._run(db, db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone())

    def report(self, case_id):
        with self._transaction() as db:
            case = self._case(db, case_id)
            manifest, _ = self._verified(db, case_id)
            runs = [self._run(db, row) for row in db.execute(
                "SELECT * FROM runs WHERE investigation_id = ? ORDER BY created_at, id", (case_id,)
            )]
            current = {item["id"]: item for item in manifest}
            for run in runs:
                if (hashlib.sha256(_json(run["manifest"]).encode()).hexdigest() != run["snapshot_sha256"]
                        or any(current.get(item["id"]) != item for item in run["manifest"])):
                    raise InvestigationError(409, "Run manifest integrity verification failed")
            return dict(investigation=case, notice=NOTICE, integrity="verified", manifest=manifest,
                        manifest_sha256=hashlib.sha256(_json(manifest).encode()).hexdigest(), runs=runs,
                        events=[dict(row) for row in db.execute(
                            "SELECT * FROM events WHERE investigation_id = ? ORDER BY created_at, id", (case_id,)
                        )])

    def markdown(self, case_id):
        report = self.report(case_id)
        # Untrusted metadata stays inside a dynamically sized fenced JSON block.
        # There are no user-controlled links, HTML, or executable Markdown blocks.
        content = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False)
        fence = "`" * max(3, max((len(match[0]) + 1 for match in re.finditer(r"`+", content)), default=3))
        return f"# Offline Investigation Report\n\n{NOTICE}\n\nEvidence hashes verified at export.\n\n{fence}json\n{content}\n{fence}\n"
