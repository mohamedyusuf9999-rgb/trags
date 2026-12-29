"""Lossless export, exports download, QA reports (HTML/XLSX/CSV) and safety."""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import re

import pytest

import fixtures_data as fx
from helpers import (
    create_project,
    edit_ok,
    find_segment,
    get_segment,
    import_ok,
    issue_for,
    list_segments,
    tag_tokens,
    text_tokens,
    upload,
)
from trags.db import ExportRecord, ReportRecord, Segment
from trags.xliff.parser import parse_xliff

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def import_rich(client):
    pid = create_project(client, "Exports")["id"]
    doc = import_ok(client, pid, fx.RICH_XLIFF12, "rich.xliff")
    return pid, doc


def segments_by_ordinal(client, document_id):
    listing = list_segments(client, document_id, page_size=200, include_tokens="true")
    return {item["ordinal"]: get_segment(client, item["id"]) for item in listing["items"]}


def audit_entries(client, document_id, action=None):
    response = client.get("/api/documents/%d/audit" % document_id, params={"page_size": 200})
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    if action is not None:
        items = [item for item in items if item["action"] == action]
    return items


def files_in(directory):
    return sorted(p.name for p in directory.iterdir() if p.is_file())


# ---------------------------------------------------------------------------
# Lossless export


def test_unmodified_export_is_byte_identical_and_downloadable(make_client):
    client, app, home = make_client()
    pid, doc = import_rich(client)

    response = client.post("/api/documents/%d/exports" % doc["id"])
    assert response.status_code == 201, response.text
    export = response.json()["export"]
    assert export["document_id"] == doc["id"]
    assert export["filename"] == "rich.trags-export.xliff"
    assert export["sha256"] == doc["sha256"] == sha256_hex(fx.RICH_XLIFF12)
    assert export["byte_size"] == len(fx.RICH_XLIFF12)
    assert export["edited_segment_count"] == 0
    assert export["created_by"] == "local-user"
    assert export["created_at"].endswith("Z")
    assert export["download_url"] == "/api/exports/%d/download" % export["id"]
    assert export["validation"] == {
        "byte_identical": True,
        "edited_segment_count": 0,
        "input_sha256": doc["sha256"],
        "output_sha256": doc["sha256"],
        "output_byte_size": len(fx.RICH_XLIFF12),
        "well_formed": True,
        "segments_verified": 7,
        "sources_unchanged": True,
        "locked_segments_unchanged": True,
        "targets_verified": True,
        "qa_open_errors": 3,
        "qa_open_warnings": 0,
        "qa_dismissed": 0,
    }

    export_dir = home / "data" / "exports" / str(doc["id"])
    assert files_in(export_dir) == ["export_%d_rich.trags-export.xliff" % export["id"]]
    stored = export_dir / ("export_%d_rich.trags-export.xliff" % export["id"])
    assert stored.read_bytes() == fx.RICH_XLIFF12

    listed = client.get("/api/documents/%d/exports" % doc["id"])
    assert listed.status_code == 200
    assert listed.json()["items"] == [export]

    download = client.get(export["download_url"])
    assert download.status_code == 200
    assert download.content == fx.RICH_XLIFF12
    assert download.headers["content-type"] == "application/xliff+xml"
    assert download.headers["content-disposition"] == 'attachment; filename="rich.trags-export.xliff"'
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["x-frame-options"] == "DENY"

    events = audit_entries(client, doc["id"], "document.export")
    assert len(events) == 1
    assert events[0]["details"] == {
        "export_id": export["id"],
        "byte_size": len(fx.RICH_XLIFF12),
        "sha256_prefix": doc["sha256"][:16],
        "edited_segment_count": 0,
        "byte_identical": True,
    }


@pytest.mark.parametrize(
    "filename,data,expected_export_name",
    [
        ("sdl.sdlxliff", fx.SDL_XLIFF12, "sdl.trags-export.sdlxliff"),
        ("mq.mqxliff", fx.MEMOQ_XLIFF12, "mq.trags-export.mqxliff"),
        ("mx.mxliff", fx.MEMSOURCE_XLIFF12, "mx.trags-export.mxliff"),
        ("x20.xliff", fx.XLIFF20, "x20.trags-export.xliff"),
        ("x21.xliff", fx.XLIFF21, "x21.trags-export.xliff"),
        ("no-extension", fx.MEMOQ_XLIFF12, "no-extension.trags-export.xliff"),
    ],
)
def test_unmodified_vendor_and_xliff2_exports_are_byte_identical(
    make_client, filename, data, expected_export_name
):
    client, app, home = make_client()
    pid = create_project(client, "Vendor exports")["id"]
    doc = import_ok(client, pid, data, filename)
    response = client.post("/api/documents/%d/exports" % doc["id"])
    assert response.status_code == 201, response.text
    export = response.json()["export"]
    assert export["filename"] == expected_export_name
    assert export["byte_size"] == len(data)
    assert export["sha256"] == sha256_hex(data)
    assert export["edited_segment_count"] == 0
    assert export["validation"]["byte_identical"] is True
    download = client.get(export["download_url"])
    assert download.status_code == 200
    assert download.content == data


def test_edited_export_patches_only_targets_and_verifies_roundtrip(make_client):
    client, app, home = make_client()
    pid, doc = import_rich(client)
    did = doc["id"]
    segs = segments_by_ordinal(client, did)

    # Unit 2: edit text, keep the three inline tags in place.
    s2 = segs[2]
    tags = tag_tokens(s2["target_tokens"])
    assert [t["raw"] for t in tags] == ['<g id="1">', "</g>", '<x id="2"/>']
    unit2_text = "افتح الإعدادات واضغط هنا."
    unit2_tokens = [
        text_tokens("افتح ")[0],
        tags[0],
        text_tokens("الإعدادات")[0],
        tags[1],
        text_tokens(" واضغط ")[0],
        tags[2],
        text_tokens(" هنا.")[0],
    ]
    edited2 = edit_ok(client, s2, unit2_tokens)
    assert edited2["current_version_no"] == 2

    # Unit 5: target element was missing; edit inserts one after <source>.
    unit5_text = "وحدة بلا هدف."
    edit_ok(client, segs[5], text_tokens(unit5_text))
    # Unit 6: target was self-closing; edit expands it.
    unit6_text = "وحدة بهدف مغلق ذاتيًا."
    edit_ok(client, segs[6], text_tokens(unit6_text))
    # Unit 7: clear the target that the vendor marked approved.
    unit7 = edit_ok(client, segs[7], [])
    assert unit7["status"] == "untranslated"

    response = client.post("/api/documents/%d/exports" % did)
    assert response.status_code == 201, response.text
    export = response.json()["export"]
    validation = export["validation"]
    assert export["edited_segment_count"] == 4
    assert export["filename"] == "rich.trags-export.xliff"
    assert validation["byte_identical"] is False
    assert validation["edited_segment_count"] == 4
    assert validation["input_sha256"] == doc["sha256"]
    assert validation["output_sha256"] == export["sha256"]
    assert validation["output_byte_size"] == export["byte_size"]
    assert validation["well_formed"] is True
    assert validation["segments_verified"] == 7
    assert validation["sources_unchanged"] is True
    assert validation["locked_segments_unchanged"] is True
    assert validation["targets_verified"] is True
    assert validation["qa_open_errors"] == 3  # units 3, 5, 6
    assert validation["qa_open_warnings"] == 0
    assert validation["qa_dismissed"] == 0

    download = client.get(export["download_url"])
    assert download.status_code == 200
    exported = download.content
    assert len(exported) == export["byte_size"]
    assert sha256_hex(exported) == export["sha256"]
    assert exported != fx.RICH_XLIFF12

    stored = home / "data" / "exports" / str(did) / ("export_%d_rich.trags-export.xliff" % export["id"])
    assert stored.read_bytes() == exported

    # Diff: exactly the four edited lines, each one only touches <target>.
    original_lines = fx.RICH_XLIFF12.decode("utf-8").splitlines(keepends=True)
    exported_lines = exported.decode("utf-8").splitlines(keepends=True)
    assert len(exported_lines) == len(original_lines)
    matcher = difflib.SequenceMatcher(a=original_lines, b=exported_lines, autojunk=False)
    changes = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    changed_indices = []
    for tag, i1, i2, j1, j2 in changes:
        assert tag == "replace", (tag, i1, i2, j1, j2)
        assert i2 - i1 == 1 and j2 - j1 == 1
        old_line = original_lines[i1]
        new_line = exported_lines[j1]
        assert "<target" in old_line or "<target" in new_line
        changed_indices.append(i1)
    assert changed_indices == [15, 29, 33, 37]
    assert original_lines[15] == '          <target>افتح <g id="1">الإعدادات</g> ثم اضغط <x id="2"/>.</target>\n'
    assert exported_lines[15] == '          <target>افتح <g id="1">الإعدادات</g> واضغط <x id="2"/> هنا.</target>\n'
    # Inserted target sits directly after its unchanged source, same line.
    assert original_lines[29] == "        <source>Missing target unit.</source>\n"
    assert exported_lines[29] == (
        "        <source>Missing target unit.</source><target>" + unit5_text + "</target>\n"
    )
    assert original_lines[33] == "        <target/>\n"
    assert exported_lines[33] == "        <target>" + unit6_text + "</target>\n"
    assert original_lines[37] == "        <target>الأعداد: ١٬٢٥٠ عنصرًا.</target>\n"
    assert exported_lines[37] == "        <target></target>\n"

    # Everything else, including comments, header, locked unit and vendor
    # attributes, is byte-identical.
    for line in original_lines:
        if line.startswith("        <source>") or line.startswith("          <source>"):
            assert line.rstrip("\n") in exported.decode("utf-8")
    assert "<!-- rich fixture: comments, nested groups, tags, locked and missing targets -->" in exported.decode("utf-8")
    assert (
        '      <trans-unit id="4" translate="no">\n'
        "        <source>Locked note</source>\n"
        "        <target>ملاحظة مقفلة</target>\n"
        "      </trans-unit>\n"
    ) in exported.decode("utf-8")
    assert 'product-name="Demo &amp; Co"' in exported.decode("utf-8")
    assert 'approved="yes" state="final"' in exported.decode("utf-8")
    assert '<tool tool-id="trags-tests" tool-name="handwritten fixture"/>' in exported.decode("utf-8")

    # Independent reparse of the exported bytes confirms round-trip.
    _tree, parsed = parse_xliff(exported)
    assert len(parsed.segments) == 7
    by_unit = {seg.unit_id: seg for seg in parsed.segments}
    assert by_unit["2"].target_text == "افتح الإعدادات واضغط  هنا."
    assert [t["raw"] for t in by_unit["2"].target_tokens if t["kind"] == "tag"] == [
        '<g id="1">',
        "</g>",
        '<x id="2"/>',
    ]
    assert by_unit["2"].target_tokens == unit2_tokens
    assert by_unit["5"].target_present is True and by_unit["5"].target_text == unit5_text
    assert by_unit["6"].target_text == unit6_text
    assert by_unit["7"].target_text == ""
    assert by_unit["4"].target_text == "ملاحظة مقفلة"
    assert by_unit["4"].source_text == "Locked note"
    assert by_unit["3"].target_text == "وسم في المصدر فقط."

    # Exporting again without any further edits is deterministic.
    second = client.post("/api/documents/%d/exports" % did).json()["export"]
    assert second["id"] != export["id"]
    assert second["sha256"] == export["sha256"]
    assert second["validation"] == validation
    assert client.get(second["download_url"]).content == exported
    listed = client.get("/api/documents/%d/exports" % did).json()["items"]
    assert [item["id"] for item in listed] == [second["id"], export["id"]]
    events = audit_entries(client, did, "document.export")
    assert len(events) == 2
    assert all(e["details"]["edited_segment_count"] == 4 for e in events)
    assert all(e["details"]["byte_identical"] is False for e in events)


def test_export_after_moving_tag_patches_only_target_and_roundtrips(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    did = doc["id"]
    segs = segments_by_ordinal(client, did)
    s2 = segs[2]
    g_open, g_close, x = tag_tokens(s2["target_tokens"])
    moved = [
        text_tokens("اضغط ")[0],
        x,
        text_tokens(" ثم افتح ")[0],
        g_open,
        text_tokens("الإعدادات")[0],
        g_close,
        text_tokens(".")[0],
    ]
    edited = edit_ok(client, s2, moved)
    assert edited["issues"] == []  # moved code tags still satisfy source tag multiset
    response = client.post("/api/documents/%d/exports" % did)
    assert response.status_code == 201, response.text
    export = response.json()["export"]
    validation = export["validation"]
    assert export["edited_segment_count"] == 1
    assert validation["byte_identical"] is False
    assert validation["segments_verified"] == 7
    assert validation["sources_unchanged"] is True
    assert validation["locked_segments_unchanged"] is True
    assert validation["targets_verified"] is True
    assert validation["qa_open_errors"] == 3  # units 3, 5, 6 remain
    assert validation["qa_dismissed"] == 0

    out = client.get(export["download_url"]).content
    old_lines = fx.RICH_XLIFF12.decode("utf-8").splitlines(keepends=True)
    new_lines = out.decode("utf-8").splitlines(keepends=True)
    assert len(old_lines) == len(new_lines)
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
    assert changed == [15]  # only unit 2's target line changed
    assert old_lines[15] == '          <target>افتح <g id="1">الإعدادات</g> ثم اضغط <x id="2"/>.</target>\n'
    assert new_lines[15] == '          <target>اضغط <x id="2"/> ثم افتح <g id="1">الإعدادات</g>.</target>\n'

    _tree, parsed = parse_xliff(out)
    r2 = parsed.segments[1]
    assert r2.target_tokens == moved
    assert r2.target_text == "اضغط  ثم افتح الإعدادات."
    assert [t["raw"] for t in tag_tokens(r2.target_tokens)] == ['<x id="2"/>', '<g id="1">', "</g>"]
    # Everything else round-trips unchanged.
    assert parsed.segments[0].target_tokens == segs[1]["target_tokens"]
    assert parsed.segments[3].target_text == segs[4]["target_text"]
    assert parsed.segments[3].source_text == "Locked note"


def test_export_guard_allows_valid_stored_tag_move_but_refuses_crossing(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    did = doc["id"]
    session_factory = app.state.session_factory

    def store(ordinal, tokens):
        session = session_factory()
        try:
            row = (
                session.query(Segment)
                .filter(Segment.document_id == did, Segment.ordinal == ordinal)
                .one()
            )
            row.target_tokens_json = json.dumps(tokens, ensure_ascii=False)
            session.commit()
        finally:
            session.close()

    session = session_factory()
    try:
        row = (
            session.query(Segment)
            .filter(Segment.document_id == did, Segment.ordinal == 2)
            .one()
        )
        original = json.loads(row.target_tokens_json)
    finally:
        session.close()
    g_open, g_close, x = tag_tokens(original)

    # Defense in depth: a valid stored reorder (multiset intact, nesting valid)
    # is still exported, because tag repositioning is a legitimate edit.
    moved = [
        {"kind": "text", "text": "اضغط "},
        x,
        {"kind": "text", "text": " ثم افتح "},
        g_open,
        {"kind": "text", "text": "الإعدادات"},
        g_close,
        {"kind": "text", "text": "."},
    ]
    store(2, moved)
    ok = client.post("/api/documents/%d/exports" % did)
    assert ok.status_code == 201, ok.text
    out = client.get(ok.json()["export"]["download_url"]).content
    _tree, parsed = parse_xliff(out)
    assert [t["raw"] for t in tag_tokens(parsed.segments[1].target_tokens)] == [
        '<x id="2"/>',
        '<g id="1">',
        "</g>",
    ]

    # Crossing markup (same multiset, invalid nesting) must never be emitted.
    crossing = [
        {"kind": "text", "text": "افتح "},
        g_close,
        {"kind": "text", "text": "الإعدادات "},
        g_open,
        {"kind": "text", "text": " واضغط "},
        x,
        {"kind": "text", "text": "."},
    ]
    store(2, crossing)
    r = client.post("/api/documents/%d/exports" % did)
    assert r.status_code == 422, r.text
    payload = r.json()
    assert payload["code"] == "export_failed"
    assert "not properly nested" in payload["message"]
    assert "الإعدادات" not in r.text
    session = session_factory()
    try:
        assert session.query(ExportRecord).filter(ExportRecord.document_id == did).count() == 1
    finally:
        session.close()


def test_export_after_further_edits_updates_targets_without_touching_earlier_bytes(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    did = doc["id"]
    segs = segments_by_ordinal(client, did)
    first_text = "نص أول."
    edit_ok(client, segs[5], text_tokens(first_text))
    first_export = client.post("/api/documents/%d/exports" % did).json()["export"]
    first_bytes = client.get(first_export["download_url"]).content

    edited5 = get_segment(client, segs[5]["id"])
    second_text = "نص ثانٍ أطول قليلًا."
    edit_ok(client, edited5, text_tokens(second_text))
    edit_ok(client, segs[1], text_tokens("أهلًا {name}! لديك %d رسالة جديدة."))
    second_export = client.post("/api/documents/%d/exports" % did).json()["export"]
    assert second_export["edited_segment_count"] == 2
    second_bytes = client.get(second_export["download_url"]).content
    assert second_bytes != first_bytes
    _tree, parsed = parse_xliff(second_bytes)
    by_unit = {seg.unit_id: seg for seg in parsed.segments}
    assert by_unit["5"].target_text == second_text
    assert by_unit["1"].target_text == "أهلًا {name}! لديك %d رسالة جديدة."
    # The first export file on disk is immutable and unchanged.
    stored_first = home / "data" / "exports" / str(did) / (
        "export_%d_rich.trags-export.xliff" % first_export["id"]
    )
    assert stored_first.read_bytes() == first_bytes
    assert parse_xliff(first_bytes)[1].segments[4].target_text == first_text


def test_bom_and_crlf_bytes_survive_unmodified_and_edited_exports(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Encoded")["id"]
    data = b"\xef\xbb\xbf" + fx.RICH_XLIFF12.replace(b"\n", b"\r\n")
    assert b"\r\n" in data and data.startswith(b"\xef\xbb\xbf")
    doc = import_ok(client, pid, data, "windows-crlf.xliff")
    did = doc["id"]

    unmodified = client.post("/api/documents/%d/exports" % did).json()["export"]
    assert unmodified["validation"]["byte_identical"] is True
    assert unmodified["sha256"] == doc["sha256"] == sha256_hex(data)
    assert client.get(unmodified["download_url"]).content == data

    seg5 = find_segment(
        list_segments(client, did, page_size=200, include_tokens="true"), "5"
    )
    new_text = "وحدة بلا هدف."
    edit_ok(client, get_segment(client, seg5["id"]), text_tokens(new_text))

    edited = client.post("/api/documents/%d/exports" % did).json()["export"]
    assert edited["validation"]["byte_identical"] is False
    assert edited["edited_segment_count"] == 1
    out = client.get(edited["download_url"]).content
    assert out.startswith(b"\xef\xbb\xbf<?xml version=\"1.0\" encoding=\"UTF-8\"?>")
    assert out.endswith(b"</xliff>\r\n")
    assert out.count(b"\n") == out.count(b"\r\n")  # no bare LF anywhere
    assert (
        "        <source>Missing target unit.</source><target>" + new_text + "</target>\r\n"
    ).encode("utf-8") in out
    # Same number of lines, only the one edited line differs.
    old_lines = data[3:].decode("utf-8").split("\r\n")
    new_lines = out[3:].decode("utf-8").split("\r\n")
    assert len(old_lines) == len(new_lines)
    differing = [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
    assert len(differing) == 1
    assert new_lines[differing[0]] == (
        "        <source>Missing target unit.</source><target>" + new_text + "</target>"
    )
    _tree, parsed = parse_xliff(out)
    assert parsed.segments[4].target_text == new_text


def test_export_refuses_tampered_stored_tokens(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    did = doc["id"]
    session_factory = app.state.session_factory

    def tamper(ordinal, mutate):
        session = session_factory()
        try:
            row = (
                session.query(Segment)
                .filter(Segment.document_id == did, Segment.ordinal == ordinal)
                .one()
            )
            tokens = json.loads(row.target_tokens_json)
            mutate(tokens)
            row.target_tokens_json = json.dumps(tokens, ensure_ascii=False)
            session.commit()
        finally:
            session.close()

    # Case 1: a protected tag was removed from the stored target tokens.
    tamper(2, lambda tokens: tokens.pop(next(i for i, t in enumerate(tokens) if t["kind"] == "tag")))
    r = client.post("/api/documents/%d/exports" % did)
    assert r.status_code == 422, r.text
    payload = r.json()
    assert payload["code"] == "export_failed"
    assert "inline tags differ" in payload["message"]
    assert "افتح" not in r.text and "الإعدادات" not in r.text
    export_dir = home / "data" / "exports" / str(did)
    assert not export_dir.exists() or files_in(export_dir) == []
    assert audit_entries(client, did, "document.export") == []

    # Case 2: same tag count/order but a raw tag was modified in the database.
    tamper(
        2,
        lambda tokens: next(t for t in tokens if t.get("kind") == "tag" and t.get("role") == "single").update(
            {"raw": '<x id="9"/>'}
        ),
    )
    r = client.post("/api/documents/%d/exports" % did)
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "export_failed"
    session = session_factory()
    try:
        assert session.query(ExportRecord).filter(ExportRecord.document_id == did).count() == 0
    finally:
        session.close()


def test_export_refuses_corrupted_blob_without_leaking_content(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    blob = home / "data" / "blobs" / doc["sha256"]
    blob.write_bytes(blob.read_bytes() + b"<!-- corrupted -->")
    r = client.post("/api/documents/%d/exports" % doc["id"])
    assert r.status_code == 500, r.text
    payload = r.json()
    assert payload["code"] == "export_failed"
    assert "integrity" in payload["message"]
    assert "Welcome" not in r.text and "مرحبًا" not in r.text
    export_dir = home / "data" / "exports" / str(doc["id"])
    assert not export_dir.exists() or files_in(export_dir) == []
    assert audit_entries(client, doc["id"], "document.export") == []


def test_export_and_report_downloads_for_unknown_or_missing_files(make_client):
    client, app, home = make_client()
    _pid, doc = import_rich(client)
    did = doc["id"]

    assert client.get("/api/exports/9999/download").status_code == 404
    assert client.get("/api/exports/9999/download").json() == {
        "code": "not_found",
        "message": "Export not found",
    }
    assert client.get("/api/reports/9999/download").status_code == 404
    assert client.get("/api/reports/9999/download").json() == {
        "code": "not_found",
        "message": "Report not found",
    }

    export = client.post("/api/documents/%d/exports" % did).json()["export"]
    report = client.post("/api/documents/%d/reports" % did, json={"kind": "csv"}).json()["report"]

    # Delete the files on disk: download must 404 instead of crashing.
    for path in (home / "data" / "exports" / str(did)).iterdir():
        path.unlink()
    assert client.get(export["download_url"]).status_code == 404
    assert client.get(export["download_url"]).json() == {
        "code": "not_found",
        "message": "Export file is no longer on disk.",
    }
    for path in (home / "data" / "reports" / str(did)).iterdir():
        path.unlink()
    assert client.get(report["download_url"]).status_code == 404
    assert client.get(report["download_url"]).json() == {
        "code": "not_found",
        "message": "Report file is no longer on disk.",
    }

    # A tampered relative path that escapes the data directory is rejected.
    session_factory = app.state.session_factory
    session = session_factory()
    try:
        export_row = session.get(ExportRecord, export["id"])
        export_row.relpath = "../outside.xliff"
        report_row = session.get(ReportRecord, report["id"])
        report_row.relpath = "../../outside.csv"
        session.commit()
    finally:
        session.close()
    for url, message in (
        (export["download_url"], "Export file reference is invalid."),
        (report["download_url"], "Report file reference is invalid."),
    ):
        r = client.get(url)
        assert r.status_code == 404, r.text
        assert r.json() == {"code": "not_found", "message": message}

    # Unknown document ids return 404 JSON for every document sub-resource.
    for suffix in ("exports", "reports", "audit", "qa", "segments"):
        r = client.get("/api/documents/424242/%s" % suffix)
        assert r.status_code == 404, (suffix, r.text)
        assert r.json()["code"] == "not_found"
    assert client.post("/api/documents/424242/exports").status_code == 404
    assert client.post("/api/documents/424242/reports", json={"kind": "html"}).status_code == 404


# ---------------------------------------------------------------------------
# Reports: HTML


def _import_formula_with_issue(client):
    """FORMULA fixture with a bidi control error on unit 1 so text is reported."""
    pid = create_project(client, "Reports")["id"]
    doc = import_ok(client, pid, fx.FORMULA_XLIFF12, "formula.xliff")
    listing = list_segments(client, doc["id"], page_size=200, include_tokens="true")
    seg1 = listing["items"][0]
    formula_target = '=SUM(1,2) "quoted" & more' + "\u200f"
    edited = edit_ok(client, get_segment(client, seg1["id"]), text_tokens(formula_target))
    assert "bidi_controls" in [issue["rule_id"] for issue in edited["issues"]]
    return pid, doc, formula_target


def test_html_report_lists_qa_issues_and_escapes_document_text(make_client):
    client, app, home = make_client()
    pid, doc, formula_target = _import_formula_with_issue(client)
    did = doc["id"]
    qa = client.get("/api/documents/%d/qa" % did).json()
    assert qa["total"] >= 1
    assert {item["unit_id"] for item in qa["items"]} == {"1"}

    response = client.post("/api/documents/%d/reports" % did, json={"kind": "html"})
    assert response.status_code == 201, response.text
    report = response.json()["report"]
    assert report["document_id"] == did
    assert report["kind"] == "html"
    assert re.match(r"^qa-report-formula\.xliff-\d{8}T\d{12}Z\.html$", report["filename"]), report["filename"]
    assert report["issue_count"] == qa["total"]
    assert report["created_by"] == "local-user"
    assert report["created_at"].endswith("Z")
    assert report["download_url"] == "/api/reports/%d/download" % report["id"]

    download = client.get(report["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "text/html; charset=utf-8"
    assert download.headers["content-disposition"] == 'attachment; filename="%s"' % report["filename"]
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert download.headers["cache-control"] == "no-store"
    html = download.content.decode("utf-8")
    assert html.startswith("<!doctype html>")
    assert "<title>T.R.A.G.S QA Report — formula.xliff</title>" in html
    assert "T.R.A.G.S &mdash; Deterministic QA Report" in html
    assert "<strong>formula.xliff</strong> &middot; XLIFF 1.2 &middot; en &rarr; ar" in html
    # Raw document markup never reaches the report unescaped.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert '=SUM(1,2) &#34;quoted&#34; &amp; more' in html
    assert formula_target not in html  # the trailing RLM is still escaped text
    assert "Issues (%d)" % qa["total"] in html
    assert "Bidirectional control characters" in html
    assert "<code>bidi_controls</code>" in html
    # Summary cards agree with the QA summary.
    summary = qa["summary"]
    assert '<div class="n">%d</div><div class="l">Open errors</div>' % summary["open_errors"] in html
    assert '<div class="n">%d</div><div class="l">Open warnings</div>' % summary["open_warnings"] in html
    assert '<div class="n">%d</div><div class="l">Checked editable segments</div>' % summary["checked_segments"] in html
    assert "Engine: deterministic QA (fully offline)" in html
    assert "No machine translation engine, language model or network service was used" in html

    report_dir = home / "data" / "reports" / str(did)
    stored = report_dir / ("report_%d_%s" % (report["id"], report["filename"]))
    assert stored.read_bytes() == download.content
    assert files_in(report_dir) == [stored.name]

    # Report clean-up helper: filename with markup in the document name is
    # still escaped in the HTML report title.
    pid2 = create_project(client, "Escaped name")["id"]
    doc2 = import_ok(client, pid2, fx.FORMULA_XLIFF12, "a&b <x>.xliff")
    r2 = client.post("/api/documents/%d/reports" % doc2["id"], json={"kind": "html"})
    html2 = client.get(r2.json()["report"]["download_url"]).content.decode("utf-8")
    assert "a&amp;b &lt;x&gt;.xliff" in html2
    assert "a&b <x>.xliff" not in html2
    assert "<x>" not in html2


def test_reports_reflect_qa_dismissals(make_client):
    client, app, home = make_client()
    pid, doc = import_rich(client)
    did = doc["id"]
    segs = segments_by_ordinal(client, did)
    seg3 = segs[3]
    issue = issue_for(seg3, "tag_mismatch")
    reason = "Source-only tag is intentional & documented"
    dismissed = client.post(
        "/api/segments/%d/qa/dismiss" % seg3["id"],
        json={"rule_id": "tag_mismatch", "fingerprint": issue["fingerprint"], "reason": reason},
    )
    assert dismissed.status_code == 200, dismissed.text

    # HTML: dismissal pill, reason (escaped) and summary numbers.
    html_report = client.post("/api/documents/%d/reports" % did, json={"kind": "html"}).json()["report"]
    html = client.get(html_report["download_url"]).content.decode("utf-8")
    assert "Source-only tag is intentional &amp; documented" in html
    assert reason not in html
    assert '<span class="pill dismissed">dismissed</span>' in html
    assert html.count('<span class="pill open">open</span>') == 2
    assert '<div class="n">1</div><div class="l">Dismissed</div>' in html
    assert '<div class="n">2</div><div class="l">Open errors</div>' in html

    # CSV: dismissal columns and counts.
    csv_report = client.post("/api/documents/%d/reports" % did, json={"kind": "csv"}).json()["report"]
    raw = client.get(csv_report["download_url"]).content
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    headers, data_rows = rows[0], rows[1:]
    assert len(data_rows) == 3 and csv_report["issue_count"] == 3
    by_unit = {row[1]: row for row in data_rows}
    row3 = by_unit["3"]
    assert row3[5] == "tag_mismatch" and row3[10] == "yes" and row3[11] == reason
    assert row3[12].endswith("Z")
    assert row3[14] == "وسم في المصدر فقط."
    assert by_unit["5"][5] == "empty_target" and by_unit["5"][10] == "no" and by_unit["5"][11] == ""
    assert by_unit["5"][14] == ""

    # XLSX: same dismissal info in the Issues sheet and Summary counts.
    xlsx_report = client.post("/api/documents/%d/reports" % did, json={"kind": "xlsx"}).json()["report"]
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(client.get(xlsx_report["download_url"]).content))
    summary_ws, issues_ws = wb["Summary"], wb["Issues"]
    assert summary_ws["B14"].value == 1  # Dismissed issues
    assert summary_ws["B12"].value == 2  # Open errors
    xlsx_rows = {}
    for row_idx in range(2, issues_ws.max_row + 1):
        xlsx_rows[str(issues_ws.cell(row=row_idx, column=2).value)] = row_idx
    assert set(xlsx_rows) == {"3", "5", "6"}
    r3 = xlsx_rows["3"]
    assert issues_ws.cell(row=r3, column=6).value == "tag_mismatch"
    assert issues_ws.cell(row=r3, column=11).value == "yes"
    assert issues_ws.cell(row=r3, column=12).value == reason
    assert issues_ws.cell(row=r3, column=15).value == "وسم في المصدر فقط."
    assert issues_ws.cell(row=r3, column=15).data_type == "s"


# ---------------------------------------------------------------------------
# Reports: CSV


def test_csv_report_has_bom_crlf_and_formula_prefixes(make_client):
    client, app, home = make_client()
    pid, doc, formula_target = _import_formula_with_issue(client)
    did = doc["id"]
    report = client.post("/api/documents/%d/reports" % did, json={"kind": "csv"}).json()["report"]
    assert re.match(r"^qa-report-formula\.xliff-\d{8}T\d{12}Z\.csv$", report["filename"])
    assert report["kind"] == "csv"
    download = client.get(report["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "text/csv; charset=utf-8"
    assert download.headers["content-disposition"] == 'attachment; filename="%s"' % report["filename"]
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"
    raw = download.content
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.count(b"\n") == raw.count(b"\r\n")  # CRLF row endings only
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    headers = rows[0]
    assert headers == [
        "Ordinal",
        "Unit ID",
        "Segment ID",
        "Segment status",
        "Severity",
        "Rule ID",
        "Rule",
        "Category",
        "Message",
        "Details",
        "Dismissed",
        "Dismiss reason",
        "Dismissed at",
        "Source",
        "Target",
    ]
    data_rows = rows[1:]
    assert len(data_rows) == report["issue_count"] >= 1
    assert all(len(row) == 15 for row in data_rows)
    unit1_rows = [row for row in data_rows if row[1] == "1"]
    assert unit1_rows
    rules_seen = set()
    for row in unit1_rows:
        assert row[2] == "1" and row[3] == "reviewed"
        assert row[14] == "'" + formula_target  # leading '=' neutralised with a quote
        assert row[13] == "Run <script>alert(1)</script> now?"
        # Messages and details never repeat segment text.
        assert row[8] and formula_target not in row[8] and "alert(1)" not in row[8]
        assert isinstance(json.loads(row[9]), dict)
        assert "alert(1)" not in row[9] and formula_target not in row[9]
        assert row[10] == "no" and row[11] == "" and row[12] == ""
        assert row[4] in ("error", "warning")
        rules_seen.add(row[5])
    assert "bidi_controls" in rules_seen
    assert b"'=SUM(1,2) \"\"quoted\"\" & more\xe2\x80\x8f" in raw
    # Untouched unit 2 did not need escaping and keeps its text verbatim.
    unit2_rows = [row for row in data_rows if row[1] == "2"]
    assert unit2_rows == []
    stored = home / "data" / "reports" / str(did) / ("report_%d_%s" % (report["id"], report["filename"]))
    assert stored.read_bytes() == raw
    assert report["issue_count"] == len(data_rows)


def test_csv_report_neutralises_all_spreadsheet_formula_prefixes(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Formula prefixes")["id"]
    prefixes = [
        ("p1", "=", "SUM(1,2)"),
        ("p2", "+", "1+2"),
        ("p3", "-", "1+2"),
        ("p4", "@", "SUM(1,2)"),
        ("p5", "\t", "1+2"),
    ]
    units = "\n".join(
        '      <trans-unit id="%s"><source>Formula %d: 1 + 2.</source><target>%s</target></trans-unit>'
        % (unit_id, index, "placeholder")
        for index, (unit_id, _lead, _tail) in enumerate(prefixes, start=1)
    )
    doc = import_ok(client, pid, fx.make_xliff12(units), "prefixes.xliff")
    did = doc["id"]
    listing = list_segments(client, did, page_size=200, include_tokens="true")
    by_unit = {}
    for index, (unit_id, lead, tail) in enumerate(prefixes, start=1):
        item = next(i for i in listing["items"] if i["unit_id"] == unit_id)
        target = lead + tail + "\u200f"
        by_unit[unit_id] = target
        edited = edit_ok(client, get_segment(client, item["id"]), text_tokens(target))
        assert "bidi_controls" in [issue["rule_id"] for issue in edited["issues"]], (unit_id, edited["issues"])

    report = client.post("/api/documents/%d/reports" % did, json={"kind": "csv"}).json()["report"]
    raw = client.get(report["download_url"]).content
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    data_rows = rows[1:]
    assert report["issue_count"] == len(data_rows) >= 5
    seen = set()
    for row in data_rows:
        unit_id = row[1]
        assert len(row) == 15
        if unit_id in by_unit:
            expected = by_unit[unit_id]
            assert row[14] == "'" + expected, (unit_id, row[14])
            seen.add(unit_id)
    assert seen == set(by_unit)
    # Source cells don't start with a formula character and stay untouched.
    for row in data_rows:
        if row[1] in by_unit:
            assert row[13].startswith("Formula ")
    # Each dangerous prefix appears once-quoted inside the raw CSV.
    assert b"'=SUM(1,2)" in raw
    assert b"'+1+2" in raw
    assert b"'-1+2" in raw
    assert b"'@SUM(1,2)" in raw
    assert b"'\t1+2" in raw

    # No trailing/leading whitespace before the protective quote: the prefix
    # is the very first character of the stored field.
    html = client.get(
        client.post("/api/documents/%d/reports" % did, json={"kind": "html"}).json()["report"]["download_url"]
    ).content.decode("utf-8")
    assert "'=SUM" not in html  # CSV mitigation is CSV-only; HTML keeps the text
    assert ">=SUM(1,2)" in html
    assert "+1+2" in html and "-1+2" in html and "@SUM(1,2)" in html


# ---------------------------------------------------------------------------
# Reports: XLSX


def test_xlsx_report_forces_string_cells_and_has_expected_sheets(make_client):
    import zipfile

    from openpyxl import load_workbook

    client, app, home = make_client()
    pid, doc, formula_target = _import_formula_with_issue(client)
    did = doc["id"]
    qa = client.get("/api/documents/%d/qa" % did).json()

    response = client.post("/api/documents/%d/reports" % did, json={"kind": "xlsx"})
    assert response.status_code == 201, response.text
    report = response.json()["report"]
    assert report["kind"] == "xlsx"
    assert re.match(r"^qa-report-formula\.xliff-\d{8}T\d{12}Z\.xlsx$", report["filename"])
    assert report["issue_count"] == qa["total"]
    download = client.get(report["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == XLSX_MEDIA
    assert download.headers["content-disposition"] == 'attachment; filename="%s"' % report["filename"]
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"
    data = download.content
    assert data[:4] == b"PK\x03\x04"

    # No worksheet cell is stored as a formula, even though targets start with '='.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        sheet_names = [name for name in archive.namelist() if name.startswith("xl/worksheets/sheet")]
        assert len(sheet_names) == 2
        for name in sheet_names:
            xml = archive.read(name).decode("utf-8")
            assert "<f>" not in xml and "<f " not in xml

    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Summary", "Issues"]
    summary_ws, issues_ws = wb["Summary"], wb["Issues"]
    assert summary_ws["A1"].value == "T.R.A.G.S — Deterministic QA Report"
    assert summary_ws["B3"].value == "formula.xliff"
    assert summary_ws["B4"].value == "XLIFF 1.2"
    assert summary_ws["B5"].value == "Reports"
    assert summary_ws["B6"].value == "en -> ar"
    assert summary_ws["B9"].value == qa["summary"]["checked_segments"] == 2
    assert summary_ws["B10"].value == qa["summary"]["skipped_locked_segments"] == 0
    assert summary_ws["B11"].value == qa["summary"]["open_issues"]
    assert summary_ws["B12"].value == qa["summary"]["open_errors"]
    assert summary_ws["B13"].value == qa["summary"]["open_warnings"]
    assert summary_ws["B14"].value == qa["summary"]["dismissed_issues"] == 0
    # Rule breakdown block lists the rules with issues.
    breakdown = {}
    for row_idx in range(18, summary_ws.max_row + 1):
        rule_id = summary_ws.cell(row=row_idx, column=1).value
        if rule_id:
            breakdown[rule_id] = [summary_ws.cell(row=row_idx, column=c).value for c in range(1, 7)]
    assert "bidi_controls" in breakdown
    assert breakdown["bidi_controls"][1] == "Bidirectional control characters"
    assert breakdown["bidi_controls"][2] == "Directionality"
    assert breakdown["bidi_controls"][3] == "error"
    assert breakdown["bidi_controls"][4] + breakdown["bidi_controls"][5] == len(
        [i for i in qa["items"] if i["rule_id"] == "bidi_controls"]
    )

    headers = [issues_ws.cell(row=1, column=c).value for c in range(1, 16)]
    assert headers == [
        "Ordinal",
        "Unit ID",
        "Segment ID",
        "Segment status",
        "Severity",
        "Rule ID",
        "Rule",
        "Category",
        "Message",
        "Details",
        "Dismissed",
        "Dismiss reason",
        "Dismissed at",
        "Source",
        "Target",
    ]
    assert issues_ws.max_row == qa["total"] + 1
    rows_by_rule = {}
    for row_idx in range(2, issues_ws.max_row + 1):
        rule_cell = issues_ws.cell(row=row_idx, column=6)
        rule = rule_cell.value
        rows_by_rule.setdefault(rule, []).append(row_idx)
        assert issues_ws.cell(row=row_idx, column=1).value == 1
        assert issues_ws.cell(row=row_idx, column=2).value == "1"
        assert issues_ws.cell(row=row_idx, column=3).value == "1"
        assert issues_ws.cell(row=row_idx, column=4).value == "reviewed"
        assert issues_ws.cell(row=row_idx, column=11).value == "no"
        assert issues_ws.cell(row=row_idx, column=12).value in ("", None)
        assert issues_ws.cell(row=row_idx, column=13).value in ("", None)
        src_cell = issues_ws.cell(row=row_idx, column=14)
        tgt_cell = issues_ws.cell(row=row_idx, column=15)
        assert src_cell.value == "Run <script>alert(1)</script> now?"
        assert src_cell.data_type == "s"
        assert tgt_cell.value == formula_target
        assert tgt_cell.data_type == "s" and tgt_cell.data_type != "f"
        details = json.loads(issues_ws.cell(row=row_idx, column=10).value)
        assert isinstance(details, dict)
    assert "bidi_controls" in rows_by_rule
    bidi_row = rows_by_rule["bidi_controls"][0]
    assert issues_ws.cell(row=bidi_row, column=5).value == "error"
    assert issues_ws.cell(row=bidi_row, column=7).value == "Bidirectional control characters"
    assert issues_ws.cell(row=bidi_row, column=8).value == "Directionality"
    assert issues_ws.cell(row=bidi_row, column=9).value
    assert formula_target not in issues_ws.cell(row=bidi_row, column=9).value
    assert "alert(1)" not in issues_ws.cell(row=bidi_row, column=9).value


# ---------------------------------------------------------------------------
# Report kinds, listing, files and audit


def test_report_creation_validation_listing_files_and_audit(make_client):
    client, app, home = make_client()
    pid, doc = import_rich(client)
    did = doc["id"]
    assert client.get("/api/documents/%d/reports" % did).json() == {"items": []}

    for body in (
        {"kind": "pdf"},
        {"kind": "HTML"},
        {"kind": ""},
        {"kind": None},
        {"kind": 123},
        {"kind": ["html"]},
        {"kind": {"kind": "html"}},
        {},
    ):
        r = client.post("/api/documents/%d/reports" % did, json=body)
        assert r.status_code == 422, (body, r.text)
        assert r.json() == {
            "code": "validation_error",
            "message": "Report kind must be html, xlsx or csv.",
        }
    malformed = client.post(
        "/api/documents/%d/reports" % did,
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "validation_error"
    assert client.get("/api/documents/%d/reports" % did).json() == {"items": []}
    assert audit_entries(client, did, "report.create") == []
    report_root = home / "data" / "reports" / str(did)
    assert not report_root.exists() or files_in(report_root) == []

    created = []
    for kind in ("html", "xlsx", "csv"):
        r = client.post("/api/documents/%d/reports" % did, json={"kind": kind})
        assert r.status_code == 201, (kind, r.text)
        record = r.json()["report"]
        assert set(record) == {
            "id",
            "document_id",
            "kind",
            "filename",
            "issue_count",
            "created_by",
            "created_at",
            "download_url",
        }
        assert record["document_id"] == did and record["kind"] == kind
        assert record["issue_count"] == 3
        assert record["created_by"] == "local-user"
        assert record["created_at"].endswith("Z")
        assert record["download_url"] == "/api/reports/%d/download" % record["id"]
        assert re.match(
            r"^qa-report-rich\.xliff-\d{8}T\d{12}Z\.%s$" % kind, record["filename"]
        ), record["filename"]
        created.append(record)

    listed = client.get("/api/documents/%d/reports" % did).json()["items"]
    assert [item["id"] for item in listed] == [record["id"] for record in reversed(created)]
    assert listed == list(reversed(created))

    assert files_in(report_root) == sorted(
        "report_%d_%s" % (record["id"], record["filename"]) for record in created
    )
    sizes = {}
    for record in created:
        download = client.get(record["download_url"])
        assert download.status_code == 200
        sizes[record["id"]] = len(download.content)
        stored = report_root / ("report_%d_%s" % (record["id"], record["filename"]))
        assert stored.read_bytes() == download.content

    events = audit_entries(client, did, "report.create")
    assert [event["details"]["kind"] for event in events] == ["csv", "xlsx", "html"]
    for event, record in zip(events, reversed(created)):
        assert set(event) == {
            "id",
            "action",
            "project_id",
            "document_id",
            "segment_id",
            "actor",
            "details",
            "created_at",
        }
        assert event["action"] == "report.create" and event["project_id"] == pid
        assert event["document_id"] == did and event["segment_id"] is None
        assert event["actor"] == "local-user"
        assert event["details"] == {
            "report_id": record["id"],
            "kind": record["kind"],
            "issue_count": 3,
            "byte_size": sizes[record["id"]],
        }
    serialized_audit = json.dumps(audit_entries(client, did, "report.create"), ensure_ascii=False)
    for secret in ("Welcome", "مرحبًا", "Settings", "الإعدادات", "Locked note", "ملاحظة مقفلة"):
        assert secret not in serialized_audit

    # Reports are generated for a document with no issues too (empty tables).
    clean = import_ok(client, pid, fx.MEMOQ_XLIFF12, "clean.mqxliff")
    clean_report = client.post("/api/documents/%d/reports" % clean["id"], json={"kind": "csv"}).json()["report"]
    assert clean_report["issue_count"] == 0
    clean_csv = client.get(clean_report["download_url"]).content
    assert clean_csv.startswith(b"\xef\xbb\xbf")
    assert len(clean_csv.decode("utf-8-sig").split("\r\n")) == 2  # header + trailing newline
