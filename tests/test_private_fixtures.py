"""Structural smoke tests over the private files in fixtures/incoming/.

These tests never print, store in assertions or embed any fixture text.  They
only inspect structure: status codes, counts, formats, hashes, round-trip
identity and log/audit hygiene.  When the private folder is absent (e.g. a
fresh clone, since it is git-ignored) the module is skipped.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from helpers import create_project, upload
from trags.qa.engine import RULE_CATALOG

ROOT = Path(__file__).resolve().parents[1]
INCOMING = ROOT / "fixtures" / "incoming"
ALL_STATUSES = ("untranslated", "pre_translated", "reviewed", "approved")
ARCHIVE_SUFFIXES = (".xlz", ".zip")
VENDOR_BY_SUFFIX = {
    ".sdlxliff": ("SDL XLIFF 1.2", "sdl"),
    ".mqxliff": ("memoQ XLIFF 1.2", "memoq"),
    ".mxliff": ("Memsource XLIFF 1.2", "memsource"),
}


def _private_files():
    if not INCOMING.is_dir():
        return []
    return sorted(p for p in INCOMING.iterdir() if p.is_file() and p.stat().st_size > 0)


PRIVATE_FILES = _private_files()
pytestmark = pytest.mark.skipif(
    not PRIVATE_FILES, reason="private fixtures in fixtures/incoming/ are not present"
)


def _server_logs(captured_logs) -> str:
    parts = []
    for record in captured_logs.records:
        if record.name.startswith("trags."):
            parts.append(record.getMessage())
    return "\n".join(parts)


def test_private_fixtures_parse_reject_and_roundtrip_structurally(make_client, captured_logs):
    client, app, home = make_client("private")
    pid = create_project(client, "Private structural smoke")["id"]
    imported = []
    rejected = []

    for path in PRIVATE_FILES:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        suffix = path.suffix.lower()
        response = upload(client, pid, data, filename=path.name)
        if suffix in ARCHIVE_SUFFIXES:
            # Compressed packages are rejected clearly and never stored.
            assert response.status_code == 422, (path.name, response.status_code)
            payload = response.json()
            assert set(payload) == {"code", "message"}
            assert payload["code"] == "unsupported_xliff"
            assert "extract" in payload["message"].lower()
            assert path.name not in response.text
            assert not (home / "data" / "blobs" / digest).exists()
            rejected.append(path.name)
            continue

        assert response.status_code == 201, (path.name, response.status_code, response.json().get("code"))
        payload = response.json()
        assert payload["created"] is True
        doc = payload["document"]
        # Identity / storage metadata only.
        assert doc["filename"] == path.name
        assert doc["sha256"] == digest
        assert doc["byte_size"] == len(data)
        assert doc["imported_by"] == "local-user"
        assert (home / "data" / "blobs" / digest).read_bytes() == data
        assert doc["xliff_version"] in ("1.2", "2.0", "2.1")
        assert doc["source_locale"] and doc["target_locale"]
        if suffix in VENDOR_BY_SUFFIX:
            label, vendor = VENDOR_BY_SUFFIX[suffix]
            assert (doc["format_label"], doc["vendor"]) == (label, vendor)
        else:
            assert doc["format_label"].startswith("XLIFF")

        # Structural counts and workflow invariants; no status becomes approved.
        counts = doc["status_counts"]
        editable_counts = doc["editable_status_counts"]
        assert set(counts) == set(ALL_STATUSES) == set(editable_counts)
        assert sum(counts.values()) == doc["segment_count"] >= 1
        assert sum(editable_counts.values()) == doc["editable_segment_count"]
        assert editable_counts["approved"] == 0 and editable_counts["reviewed"] == 0
        assert counts["approved"] == 0 and counts["reviewed"] == 0
        assert 0 <= doc["locked_unit_count"] <= doc["unit_count"]
        assert doc["unit_count"] >= 1 and doc["editable_segment_count"] >= 1
        assert doc["editable_segment_count"] <= doc["segment_count"]

        summary = doc["qa_summary"]
        assert summary["checked_segments"] == doc["editable_segment_count"]
        assert (
            summary["checked_segments"] + summary["skipped_locked_segments"]
            == doc["segment_count"]
        )
        assert summary["open_issues"] == summary["open_errors"] + summary["open_warnings"]
        assert summary["dismissed_issues"] == 0
        assert set(summary["by_rule"]).issubset(set(RULE_CATALOG))
        rule_open_total = sum(meta["open"] for meta in summary["by_rule"].values())
        rule_error_total = sum(
            meta["open"] for meta in summary["by_rule"].values() if meta["severity"] == "error"
        )
        rule_warning_total = sum(
            meta["open"] for meta in summary["by_rule"].values() if meta["severity"] == "warning"
        )
        assert rule_open_total == summary["open_issues"]
        assert rule_error_total == summary["open_errors"]
        assert rule_warning_total == summary["open_warnings"]
        for rule_id, meta in summary["by_rule"].items():
            assert meta["dismissed"] == 0 and meta["open"] >= 1
            assert meta["title"] == RULE_CATALOG[rule_id]["title"]
            assert meta["severity"] == RULE_CATALOG[rule_id]["severity"]

        # Listing (first page + one tokenised item) works and never approves.
        listing = client.get(
            "/api/documents/%d/segments" % doc["id"],
            params={"page_size": 5, "include_tokens": "true"},
        )
        assert listing.status_code == 200, path.name
        page = listing.json()
        assert page["total"] == doc["segment_count"]
        assert 1 <= len(page["items"]) <= 5
        for item in page["items"]:
            assert item["status"] in ALL_STATUSES
            assert item["locked"] is bool(item["locked"])
            assert item["editable"] is (not item["locked"])
            assert item["approved_version_no"] is None
            assert set(issue["rule_id"] for issue in item["issues"]).issubset(set(RULE_CATALOG))
            assert item["issue_counts"]["open_errors"] + item["issue_counts"]["open_warnings"] == (
                item["issue_counts"]["open"]
            )

        # Re-reading the document is deterministic.
        fetched = client.get("/api/documents/%d" % doc["id"]).json()["document"]
        assert fetched["qa_summary"] == summary
        assert fetched["status_counts"] == counts

        # Unmodified lossless export is byte-identical for the real vendor file.
        export_response = client.post("/api/documents/%d/exports" % doc["id"])
        assert export_response.status_code == 201, (path.name, export_response.status_code)
        export = export_response.json()["export"]
        validation = export["validation"]
        assert export["edited_segment_count"] == 0
        assert export["sha256"] == digest and export["byte_size"] == len(data)
        assert validation["byte_identical"] is True
        assert validation["input_sha256"] == digest == validation["output_sha256"]
        assert validation["segments_verified"] == doc["segment_count"]
        assert validation["targets_verified"] is True
        assert validation["sources_unchanged"] is True
        assert validation["locked_segments_unchanged"] is True
        download = client.get(export["download_url"])
        assert download.status_code == 200
        assert download.content == data

        # Audit trail: scalar metadata only, ASCII-only (any fixture text
        # would contain Arabic or other non-ASCII characters).
        audit = client.get("/api/documents/%d/audit" % doc["id"], params={"page_size": 200}).json()
        assert [item["action"] for item in audit["items"]] == ["document.export", "document.import"]
        serialized = json.dumps(audit, ensure_ascii=False)
        assert serialized.isascii()
        for item in audit["items"]:
            assert len(json.dumps(item["details"], ensure_ascii=False)) < 400
        imported.append((path.name, doc["id"], doc["segment_count"]))

    # Expected mix on the reference machine: vendor XLIFF 1.2 files import and
    # the .xlz archive is rejected.
    assert imported, "no private XLIFF fixture was importable"
    assert len(imported) + len(rejected) == len(PRIVATE_FILES)
    if any(p.suffix.lower() == ".xlz" for p in PRIVATE_FILES):
        assert rejected

    # Document listing agrees with what was imported (archives excluded).
    documents = client.get("/api/projects/%d/documents" % pid).json()["items"]
    assert sorted(d["id"] for d in documents) == sorted(doc_id for _n, doc_id, _c in imported)
    assert sum(d["segment_count"] for d in documents) == sum(c for _n, _i, c in imported)

    # Server logs carry only ids, counts, paths and format labels: no fixture
    # names, no Arabic text and no query strings.
    logs = _server_logs(captured_logs)
    assert "imported document_id=" in logs
    assert not re.search(r"[\u0600-\u06FF]", logs)
    for path in PRIVATE_FILES:
        assert path.name not in logs
        assert path.stem not in logs
    for line in [r.getMessage() for r in captured_logs.records if r.name == "trags.access"]:
        assert re.match(r"^[A-Z]+ \S+ -> \d{3} \(\d+(\.\d+)? ms\)$", line)
        assert "?" not in line
