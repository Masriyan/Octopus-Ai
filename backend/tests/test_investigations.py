import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import investigation_api
import investigations as inv


RAW = b'[ {"CommandLine": "powershell.exe -EncodedCommand Zg=="}, {"command_line":"pwsh -enc YQ=="}, {"CommandLine":"cmd /c dir"} ]\n'


@pytest.fixture
def store(tmp_path):
    return inv.InvestigationStore(tmp_path / "store" / "investigations.sqlite3")


@pytest.fixture
def client(store):
    app = FastAPI()
    app.include_router(investigation_api.router)
    app.dependency_overrides[investigation_api.get_store] = lambda: store
    with TestClient(app) as client:
        yield client


def counts(store):
    with sqlite3.connect(store.db_path) as db:
        return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("investigations", "evidence", "runs", "findings", "events"))


def test_lazy_default_config(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config, "get_data_dir", lambda: tmp_path)
    store = inv.InvestigationStore()
    path = tmp_path / "investigations.sqlite3"
    assert not path.exists()
    case = store.create("Offline case")
    assert path.exists()
    assert store.get(case["id"]) == case


def test_service_happy_path_offline(store, monkeypatch):
    import socket
    import subprocess

    def forbidden(*args, **kwargs):
        pytest.fail("Offline investigations attempted network or execution")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert not store.db_path.exists()
    case = store.create("Host triage", "Local evidence")
    evidence = store.import_evidence(case["id"], RAW, "../../not-a-path.json", "json")
    assert evidence["sha256"] == hashlib.sha256(RAW).hexdigest()
    with sqlite3.connect(store.db_path) as db:
        assert db.execute("SELECT original FROM evidence").fetchone()[0] == RAW
    run = store.analyze(case["id"])
    assert len(run["findings"]) == 2
    for index, finding in enumerate(run["findings"]):
        UUID(finding["id"])
        assert finding["record_index"] == index
        assert finding["evidence_id"] == evidence["id"]
        assert finding["label"] == "suspicious"
        assert finding["attack_candidate"] == "T1059.001"
        assert "not proven malicious" in finding["assessment"]
        assert "confidence" not in finding
        assert finding["created_at"].endswith("Z")
    report = store.report(case["id"])
    assert report["integrity"] == "verified"
    assert report["manifest"] == [evidence]
    assert report["runs"] == [run]
    assert [event["kind"] for event in report["events"]] == [
        "investigation_created", "evidence_imported", "analysis_completed"
    ]
    assert "# Offline Investigation Report" in store.markdown(case["id"])
    assert not (store.db_path.parent.parent / "not-a-path.json").exists()


@pytest.mark.parametrize("quote", ['"', "'"])
def test_quoted_powershell_path(store, quote):
    case_id = store.create("Quoted path")['id']
    command = quote + r'C:\Program Files\PowerShell\7\pwsh.exe' + quote + ' -EncodedCommand Zg=='
    raw = json.dumps({"CommandLine": command}).encode()
    store.import_evidence(case_id, raw, "events.json", "json")
    findings = store.analyze(case_id)["findings"]
    assert len(findings) == 1
    assert findings[0]["record_index"] == 0


def test_stable_reanalysis(store):
    case_id = store.create("Case")["id"]
    store.import_evidence(case_id, RAW, "input.json", "json")
    first = store.analyze(case_id)
    before = counts(store)
    assert store.analyze(case_id) == first
    assert counts(store) == before
    store.import_evidence(case_id, b'{"CommandLine":"whoami"}\n\n', "more.jsonl", "jsonl")
    second = store.analyze(case_id)
    assert second["id"] != first["id"]
    assert len(second["manifest"]) == 2
    assert len(second["findings"]) == 2
    assert store.analyze(case_id) == second
    assert len(store.report(case_id)["runs"]) == 2


def test_concurrent_reanalysis(store):
    case_id = store.create("Concurrent")["id"]
    store.import_evidence(case_id, RAW, "input", "json")
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(store.analyze, [case_id] * 4))
    assert all(run == runs[0] for run in runs)
    assert counts(store) == (1, 1, 1, 2, 3)


def test_locked_store_returns_conflict(store, monkeypatch):
    case_id = store.create("Locked")["id"]
    connect = sqlite3.connect

    def short_timeout(path, **kwargs):
        return connect(path, timeout=0.01)

    with connect(store.db_path) as locked:
        locked.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(inv.sqlite3, "connect", short_timeout)
        with pytest.raises(inv.InvestigationError) as error:
            store.get(case_id)
        assert error.value.status == 409


@pytest.mark.parametrize("filename", ["", "x" * 256, "line\nbreak", "null\x00byte", "\ud800"])
def test_filename_metadata_limits(store, filename):
    case_id = store.create("Case")["id"]
    before = counts(store)
    with pytest.raises(inv.InvestigationError) as error:
        store.import_evidence(case_id, b"{}", filename, "json")
    assert error.value.status == 400
    assert counts(store) == before


@pytest.mark.parametrize("raw,format,status", [
    (b"", "json", 400), (b"[]", "json", 400), (b"null", "json", 400),
    (b"[1]", "json", 400), (b"{} trailing", "json", 400),
    (b'{"x":NaN}', "json", 400), (b'{"x":Infinity}', "json", 400),
    (b'{"x":-Infinity}', "json", 400), (b'{"x":1e999}', "json", 400),
    (b'{"x":1,"x":2}', "json", 400), (b'{"x":"\\ud800"}', "json", 400),
    (b"\xff", "json", 400), (b"{}\n42", "jsonl", 400),
    (b"{}\n{", "jsonl", 400), (b"\n\n", "jsonl", 400),
    (b"{}", "csv", 400), (b" " * (inv.MAX_BYTES + 1), "json", 413),
    (b"[" + b",".join([b"{}"] * (inv.MAX_RECORDS + 1)) + b"]", "json", 413),
    (b"{}\n" * (inv.MAX_RECORDS + 1), "jsonl", 413),
    (b'{"x":' * 70 + b"0" + b"}" * 70, "json", 413),
])
def test_invalid_import_atomic(store, raw, format, status):
    case_id = store.create("Case")["id"]
    before = counts(store)
    with pytest.raises(inv.InvestigationError) as error:
        store.import_evidence(case_id, raw, "input", format)
    assert error.value.status == status
    assert counts(store) == before


def test_exact_limits_and_case_capacity(store, monkeypatch):
    assert inv.parse_evidence(b"{}" + b" " * (inv.MAX_BYTES - 2), "json") == [{}]
    assert len(inv.parse_evidence(b"{}\n" * inv.MAX_RECORDS, "jsonl")) == inv.MAX_RECORDS
    case_id = store.create("Case")["id"]
    store.import_evidence(case_id, b"{}", "input", "json")
    for name, value in [("MAX_CASE_FILES", 1), ("MAX_CASE_BYTES", 3), ("MAX_CASE_RECORDS", 1)]:
        with monkeypatch.context() as patch:
            patch.setattr(inv, name, value)
            before = counts(store)
            with pytest.raises(inv.InvestigationError) as error:
                store.import_evidence(case_id, b"{}", "input", "json")
            assert error.value.status == 413
            assert counts(store) == before


@pytest.mark.parametrize("command,expected", [
    ("powershell -e abc", True), ("PWSH.EXE -EC abc", True),
    ('"C:\\Windows\\powershell.exe" -NoProfile -EncodedCommand abc', True),
    ("/usr/bin/pwsh -enc abc", True), ("powershell -encodedcommandx abc", False),
    ("powershell -ExecutionPolicy Bypass", False), ("notpowershell -enc abc", False),
    ("cmd /c -enc abc", False), ("-enc abc powershell", False),
    (None, False), (123, False),
])
def test_rule(store, command, expected):
    case_id = store.create("Rule")["id"]
    raw = json.dumps({"CommandLine": command, "command_line": command}).encode()
    store.import_evidence(case_id, raw, "rule.json", "json")
    findings = store.analyze(case_id)["findings"]
    assert bool(findings) is expected
    if expected:
        assert len(findings) == 1
        assert findings[0]["matched_fields"] == ["CommandLine", "command_line"]


def test_isolation_and_missing(store):
    first = store.create("First")["id"]
    second = store.create("Second")["id"]
    evidence = store.import_evidence(first, RAW, "first", "json")
    run = store.analyze(first)
    report = store.report(second)
    assert report["manifest"] == report["runs"] == []
    assert evidence["id"] not in json.dumps(report)
    assert run["id"] not in json.dumps(report)
    for action in [lambda: store.get("missing"), lambda: store.analyze("missing"),
                   lambda: store.report("missing"), lambda: store.markdown("missing"),
                   lambda: store.import_evidence("missing", b"{}", "x", "json")]:
        with pytest.raises(inv.InvestigationError) as error:
            action()
        assert error.value.status == 404
    with pytest.raises(inv.InvestigationError) as error:
        store.analyze(second)
    assert error.value.status == 409
    assert [case["id"] for case in store.list()] == [first, second]


@pytest.mark.parametrize("column,value", [("original", b"{}"), ("sha256", "0" * 64),
                                         ("size_bytes", 1), ("record_count", 999)])
def test_tampering_blocks_analysis_and_exports(store, column, value):
    first = store.create("First")["id"]
    second = store.create("Second")["id"]
    store.import_evidence(first, RAW, "input", "json")
    store.analyze(first)
    with sqlite3.connect(store.db_path) as db:
        db.execute(f"UPDATE evidence SET {column} = ? WHERE investigation_id = ?", (value, first))
    before = counts(store)
    for action in (store.analyze, store.report, store.markdown):
        with pytest.raises(inv.InvestigationError) as error:
            action(first)
        assert error.value.status == 409
        assert counts(store) == before
    assert store.report(second)["integrity"] == "verified"


def test_run_manifest_tampering(store):
    case_id = store.create("Case")["id"]
    store.import_evidence(case_id, RAW, "input", "json")
    store.analyze(case_id)
    with sqlite3.connect(store.db_path) as db:
        db.execute("UPDATE runs SET snapshot_sha256 = 'bad'")
    with pytest.raises(inv.InvestigationError) as error:
        store.report(case_id)
    assert error.value.status == 409


def test_transaction_rollback(store, monkeypatch):
    case_id = store.create("Case")["id"]
    store.import_evidence(case_id, RAW, "input", "json")
    before = counts(store)

    def fail(*args):
        raise RuntimeError("Injected event write failure")

    monkeypatch.setattr(store, "_event", fail)
    for action in [lambda: store.analyze(case_id),
                   lambda: store.import_evidence(case_id, b"{}", "input", "json"),
                   lambda: store.create("Fail")]:
        with pytest.raises(RuntimeError):
            action()
        assert counts(store) == before


def test_router_happy_path(client):
    response = client.post("/api/investigations", json={"title": "Router case"})
    assert response.status_code == 201
    case_id = response.json()["id"]
    base = f"/api/investigations/{case_id}"
    assert client.get(base).json() == response.json()
    assert len(client.get("/api/investigations").json()) == 1
    imported = client.post(base + "/evidence", data={"format": "json"}, files={"file": ("input.json", RAW)})
    assert imported.status_code == 201
    run = client.post(base + "/analyze", json={}).json()
    assert len(run["findings"]) == 2
    assert client.post(base + "/analyze").json() == run
    assert client.get(base + "/report").json()["manifest"] == [imported.json()]
    markdown = client.get(base + "/export/markdown")
    assert markdown.status_code == 200
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert run["id"] in markdown.text


def test_router_errors_and_stream_limit(client, store):
    base = "/api/investigations/" + store.create("Case")["id"]
    assert client.post(base + "/analyze").status_code == 409
    assert client.post(base + "/analyze", json={"rule_version": "v2"}).status_code == 422
    assert client.post("/api/investigations", json={"title": " "}).status_code == 422
    assert client.get("/api/investigations/missing").status_code == 404
    assert client.get("/api/investigations?limit=101").status_code == 422
    for raw, format, expected in [(b"broken", "json", 400), (b"{}", "csv", 400),
                                  (b" " * (inv.MAX_BYTES + 1), "json", 413)]:
        response = client.post(base + "/evidence", data={"format": format}, files={"file": ("input", raw)})
        assert response.status_code == expected, response.text
    assert client.post(base + "/evidence", content=b"{}").status_code == 400
    assert client.post(base + "/evidence", files={"file": ("x", b"{}")}).status_code == 400
    assert client.post(base + "/evidence", data={"format": "json"},
                       files=[("file", ("a", b"{}")), ("file", ("b", b"{}"))]).status_code == 400
    assert client.post(base + "/evidence", content=b"bad", headers={
        "content-type": "multipart/form-data; boundary=x"
    }).status_code == 400
    response = client.post(base + "/evidence", content=iter([b"x" * 65536] * 34),
                           headers={"content-type": "multipart/form-data; boundary=x"})
    assert response.status_code == 413
    assert store.report(base.rsplit("/", 1)[1])["manifest"] == []


def test_router_isolation_and_tampering(client, store):
    first = store.create("First")["id"]
    second = store.create("Second")["id"]
    store.import_evidence(first, RAW, "input", "json")
    store.analyze(first)
    with sqlite3.connect(store.db_path) as db:
        db.execute("UPDATE evidence SET original = ?", (b"{}",))
    for method, suffix in [("post", "/analyze"), ("get", "/report"), ("get", "/export/markdown")]:
        assert getattr(client, method)(f"/api/investigations/{first}{suffix}").status_code == 409
        assert getattr(client, method)(f"/api/investigations/missing{suffix}").status_code == 404
    assert client.get(f"/api/investigations/{second}/report").json()["manifest"] == []


def test_markdown_metadata_cannot_break_fence(store):
    case_id = store.create("``` </script> [click](https://invalid.example)")["id"]
    store.import_evidence(case_id, b"{}", "`````<img src=x>", "json")
    markdown = store.markdown(case_id)
    assert "\n``````json\n" in markdown
    assert markdown.endswith("\n``````\n")
