"""Projects, uploads and segment browsing through the HTTP API."""

from __future__ import annotations

import hashlib

import pytest

import fixtures_data as fx
from helpers import (
    create_project,
    find_segment,
    get_segment,
    import_ok,
    list_segments,
    upload,
)
from trags import main as main_module
from trags.config import DEFAULT_ARABIC_PROFILE, DEFAULT_QA_THRESHOLDS

ALL_STATUSES = ["untranslated", "pre_translated", "reviewed", "approved"]


# ---------------------------------------------------------------------------
# Meta / health / defaults


def test_health_and_meta_describe_current_phase(make_client):
    client, app, home = make_client()
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "name": "T.R.A.G.S",
        "version": "0.3.0",
        "phase": 3,
    }
    meta = client.get("/api/meta").json()
    assert meta["phase"] == 3
    assert meta["offline_locked"] is True
    assert meta["features"] == {
        "import_xliff": True,
        "deterministic_qa": True,
        "editor": True,
        "reports": True,
        "lossless_export": True,
        "ai_agents": True,
        "ai_chat": True,
        "translation_memory": True,
        "term_base": True,
        "machine_translation": True,
        "embeddings": True,
        "term_qa": True,
        "rag_retrieval": True,
    }
    assert meta["statuses"] == ALL_STATUSES
    assert meta["qa_filters"] == ["all", "issues", "errors", "warnings", "clean", "dismissed"]
    assert meta["scopes"] == ["all", "editable", "locked"]
    assert len(meta["qa_rules"]) == 17
    assert meta["default_arabic_profile"] == DEFAULT_ARABIC_PROFILE
    assert meta["default_qa_thresholds"] == DEFAULT_QA_THRESHOLDS
    assert meta["default_retrieval_settings"]["max_examples"] == 5
    assert meta["retrieval_settings"]["embedding_provider"] == "auto"
    assert meta["llm_settings"]["base_url"] == "http://127.0.0.1:1234/v1"
    assert "api_key" not in meta["llm_settings"]
    assert "repositioned" in meta["tag_policy"] and "nested" in meta["tag_policy"]
    assert meta["max_upload_bytes"] == 64 * 1024 * 1024
    assert meta["max_segment_chars"] == 200_000
    supported = " ".join(meta["supported_formats"])
    assert "XLIFF 1.2" in supported and "SDL" in supported and "memoQ" in supported
    assert "Memsource" in supported and "XLIFF 2.0" in meta["supported_formats"]
    assert "XLIFF 2.1" in meta["supported_formats"]
    unsupported = " ".join(meta["unsupported_formats"])
    for needle in ("XLIFF 1.1", "2.2", ".xlz", "non-UTF-8"):
        assert needle in unsupported


def test_default_project_is_bootstrapped(make_client):
    client, app, home = make_client()
    items = client.get("/api/projects").json()["items"]
    assert len(items) == 1
    project = items[0]
    assert project["name"] == "Default Project"
    assert project["source_locale"] == "en" and project["target_locale"] == "ar"
    assert project["document_count"] == 0
    assert project["offline_locked"] is True
    assert project["arabic_profile"] == DEFAULT_ARABIC_PROFILE
    assert project["qa_thresholds"] == DEFAULT_QA_THRESHOLDS
    # Data directory was created inside the temporary home only.
    assert (home / "data" / "trags.db").is_file()
    assert (home / "data" / "blobs").is_dir()
    assert (home / "data" / "exports").is_dir()
    assert (home / "data" / "reports").is_dir()


# ---------------------------------------------------------------------------
# Projects CRUD / validation


def test_project_create_get_and_list(make_client):
    client, app, home = make_client()
    profile = dict(DEFAULT_ARABIC_PROFILE, variety="Gulf", tone="friendly", numerals="western")
    thresholds = dict(DEFAULT_QA_THRESHOLDS, allow_bidi_controls=True, length_ratio_max=3.0)
    created = client.post(
        "/api/projects",
        json={
            "name": "  Gulf Release  ",
            "source_locale": "en-US",
            "target_locale": "ar-AE",
            "arabic_profile": profile,
            "qa_thresholds": thresholds,
            "offline_locked": True,
        },
    )
    assert created.status_code == 201, created.text
    project = created.json()["project"]
    assert project["name"] == "Gulf Release"
    assert project["source_locale"] == "en-US" and project["target_locale"] == "ar-AE"
    assert project["arabic_profile"] == profile
    assert project["qa_thresholds"] == thresholds
    assert project["offline_locked"] is True
    assert project["document_count"] == 0

    listed = client.get("/api/projects").json()["items"]
    assert [p["name"] for p in listed] == ["Default Project", "Gulf Release"]

    detail = client.get("/api/projects/%d" % project["id"]).json()["project"]
    assert detail["name"] == "Gulf Release"
    assert detail["documents"] == []
    assert detail["document_count"] == 0

    # Missing optional profile/thresholds fall back to defaults.
    minimal = create_project(client, "Minimal")
    assert minimal["arabic_profile"] == DEFAULT_ARABIC_PROFILE
    assert minimal["qa_thresholds"] == DEFAULT_QA_THRESHOLDS


def test_project_patch_merges_partial_settings(make_client):
    client, app, home = make_client()
    project = create_project(
        client,
        "Settings",
        arabic_profile=dict(DEFAULT_ARABIC_PROFILE, tone="formal", numerals="western"),
        qa_thresholds=dict(DEFAULT_QA_THRESHOLDS, min_length_chars=12),
    )
    pid = project["id"]
    # Partial profile patch keeps other stored values.
    r = client.patch(
        "/api/projects/%d" % pid,
        json={"arabic_profile": {"gender_policy": "feminine"}},
    )
    assert r.status_code == 200, r.text
    updated = r.json()["project"]
    assert updated["arabic_profile"]["gender_policy"] == "feminine"
    assert updated["arabic_profile"]["numerals"] == "western"
    assert updated["arabic_profile"]["tone"] == "formal"
    assert updated["name"] == "Settings"

    # Full-form PATCH like the UI sends.
    full_profile = dict(
        DEFAULT_ARABIC_PROFILE,
        variety="MSA",
        tone="neutral-warm",
        numerals="arabic-indic",
        punctuation="source",
        gender_policy="neutral",
        default_gender="feminine",
    )
    full_thresholds = dict(
        DEFAULT_QA_THRESHOLDS,
        length_ratio_max=3.5,
        length_ratio_min=0.2,
        min_length_chars=10,
        inconsistency_min_chars=5,
        allow_bidi_controls=True,
        require_arabic_plural_categories=False,
        icu_enabled=False,
    )
    r = client.patch(
        "/api/projects/%d" % pid,
        json={
            "name": "Settings v2",
            "source_locale": "en-GB",
            "target_locale": "ar-EG",
            "arabic_profile": full_profile,
            "qa_thresholds": full_thresholds,
            "offline_locked": True,
        },
    )
    assert r.status_code == 200, r.text
    updated = r.json()["project"]
    assert updated["name"] == "Settings v2"
    assert updated["source_locale"] == "en-GB" and updated["target_locale"] == "ar-EG"
    assert updated["arabic_profile"] == full_profile
    assert updated["qa_thresholds"] == full_thresholds
    # PATCH only name leaves settings untouched.
    renamed = client.patch("/api/projects/%d" % pid, json={"name": "Just Renamed"}).json()["project"]
    assert renamed["name"] == "Just Renamed"
    assert renamed["arabic_profile"] == full_profile
    assert renamed["qa_thresholds"] == full_thresholds


@pytest.mark.parametrize(
    "body,needle",
    [
        ({}, "name"),
        ({"name": ""}, "name"),
        ({"name": "   "}, "name"),
        ({"name": "x" * 201}, "name"),
        ({"name": 42}, "name"),
        ({"name": "Ok", "source_locale": "english"}, "source_locale"),
        ({"name": "Ok", "target_locale": "ar_EG"}, "target_locale"),
        ({"name": "Ok", "target_locale": 3}, "target_locale"),
        ({"name": "Ok", "arabic_profile": "MSA"}, "profile"),
        ({"name": "Ok", "arabic_profile": {"numerals": "roman"}}, "numerals"),
        ({"name": "Ok", "arabic_profile": {"punctuation": "french"}}, "punctuation"),
        ({"name": "Ok", "arabic_profile": {"gender_policy": "unknown"}}, "gender_policy"),
        ({"name": "Ok", "arabic_profile": {"default_gender": "unknown"}}, "default_gender"),
        ({"name": "Ok", "arabic_profile": {"tone": ""}}, "tone"),
        ({"name": "Ok", "arabic_profile": {"variety": "x" * 61}}, "variety"),
        ({"name": "Ok", "qa_thresholds": []}, "thresholds"),
        ({"name": "Ok", "qa_thresholds": {"length_ratio_min": 0.01}}, "length_ratio_min"),
        ({"name": "Ok", "qa_thresholds": {"length_ratio_max": 11}}, "length_ratio_max"),
        (
            {"name": "Ok", "qa_thresholds": {"length_ratio_min": 1.0, "length_ratio_max": 1.0}},
            "length_ratio_min",
        ),
        ({"name": "Ok", "qa_thresholds": {"min_length_chars": -1}}, "min_length_chars"),
        ({"name": "Ok", "qa_thresholds": {"min_length_chars": True}}, "min_length_chars"),
        ({"name": "Ok", "qa_thresholds": {"inconsistency_min_chars": 0}}, "inconsistency_min_chars"),
        ({"name": "Ok", "qa_thresholds": {"allow_bidi_controls": "yes"}}, "allow_bidi_controls"),
        ({"name": "Ok", "qa_thresholds": {"icu_enabled": 1}}, "icu_enabled"),
        ({"name": "Ok", "qa_thresholds": {"length_ratio_max": "2.5"}}, "length_ratio_max"),
        ({"name": "Ok", "offline_locked": False}, "Offline lock"),
    ],
)
def test_project_create_validation(make_client, body, needle):
    client, app, home = make_client()
    r = client.post("/api/projects", json=body)
    assert r.status_code == 422, r.text
    payload = r.json()
    assert payload["code"] and payload["message"]
    assert needle.lower() in (payload["message"] + " " + payload["code"]).lower()
    assert len(client.get("/api/projects").json()["items"]) == 1


def test_project_update_validation_and_offline_lock(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Editable")["id"]
    cases = [
        ({"offline_locked": False}, "offline_lock_required"),
        ({"offline_locked": None}, "offline_lock_required"),
        ({"name": ""}, "validation_error"),
        ({"name": 7}, "validation_error"),
        ({"source_locale": "??"}, "validation_error"),
        ({"arabic_profile": []}, "validation_error"),
        ({"arabic_profile": {"numerals": "roman"}}, "validation_error"),
        ({"qa_thresholds": "fast"}, "validation_error"),
        ({"qa_thresholds": {"length_ratio_min": 1.0, "length_ratio_max": 1.0}}, "validation_error"),
    ]
    for body, code in cases:
        r = client.patch("/api/projects/%d" % pid, json=body)
        assert r.status_code == 422, (body, r.text)
        assert r.json()["code"] == code, (body, r.json())
    # Nothing was changed by the rejected updates.
    project = client.get("/api/projects/%d" % pid).json()["project"]
    assert project["name"] == "Editable"
    assert project["offline_locked"] is True
    assert project["arabic_profile"] == DEFAULT_ARABIC_PROFILE


def test_unknown_projects_and_bad_ids(make_client):
    client, app, home = make_client()
    for method, path, kwargs in [
        ("get", "/api/projects/9999", {}),
        ("patch", "/api/projects/9999", {"json": {"name": "Nope"}}),
        ("get", "/api/projects/9999/documents", {}),
    ]:
        r = getattr(client, method)(path, **kwargs)
        assert r.status_code == 404, r.text
        assert r.json() == {"code": "not_found", "message": "Project not found"}
    r = upload(client, 9999, fx.RICH_XLIFF12)
    assert r.status_code == 404
    bad = client.get("/api/projects/not-a-number")
    assert bad.status_code == 422
    payload = bad.json()
    assert payload["code"] == "validation_error" and payload["message"] == "Invalid request."
    assert payload["errors"] and set(payload["errors"][0]) == {"loc", "msg", "type"}
    # Malformed JSON body gets the same sanitized 422 shape.
    malformed = client.post("/api/projects", content=b"{not json", headers={"Content-Type": "application/json"})
    assert malformed.status_code == 422
    assert set(malformed.json()) == {"code", "message", "errors"}


# ---------------------------------------------------------------------------
# Import: XLIFF 1.2 / 2.0 / 2.1 and vendors


def test_import_rich_xliff12_document_summary(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Imports")["id"]
    r = upload(client, pid, fx.RICH_XLIFF12, filename="C:\\fakepath\\ui-strings.xliff")
    assert r.status_code == 201, r.text
    payload = r.json()
    assert payload["created"] is True
    doc = payload["document"]
    assert doc["project_id"] == pid
    assert doc["filename"] == "ui-strings.xliff"
    assert doc["format_label"] == "XLIFF 1.2" and doc["vendor"] == "standard"
    assert doc["xliff_version"] == "1.2" and doc["root_version"] == "1.2"
    assert doc["source_locale"] == "en" and doc["target_locale"] == "ar"
    assert doc["datatype"] == "plaintext" and doc["original"] == "app/strings.xml"
    assert doc["sha256"] == hashlib.sha256(fx.RICH_XLIFF12).hexdigest()
    assert doc["byte_size"] == len(fx.RICH_XLIFF12)
    assert doc["unit_count"] == 7
    assert doc["locked_unit_count"] == 1
    assert doc["segment_count"] == 7
    assert doc["editable_segment_count"] == 6
    assert doc["imported_by"] == "local-user"
    assert doc["imported_at"].endswith("Z")
    assert doc["status_counts"] == {
        "untranslated": 2,
        "pre_translated": 5,
        "reviewed": 0,
        "approved": 0,
    }
    assert doc["editable_status_counts"] == {
        "untranslated": 2,
        "pre_translated": 4,
        "reviewed": 0,
        "approved": 0,
    }
    summary = doc["qa_summary"]
    assert summary["checked_segments"] == 6
    assert summary["skipped_locked_segments"] == 1
    assert summary["open_errors"] == 3 and summary["open_warnings"] == 0
    assert set(summary["by_rule"]) == {"empty_target", "tag_mismatch"}

    # Blob stored once, content-addressed, in the temporary home only.
    blob = home / "data" / "blobs" / doc["sha256"]
    assert blob.is_file() and blob.read_bytes() == fx.RICH_XLIFF12
    assert sorted(p.name for p in (home / "data" / "blobs").iterdir()) == [doc["sha256"]]

    # Document endpoint, project detail and project document list agree.
    fetched = client.get("/api/documents/%d" % doc["id"]).json()["document"]
    assert fetched == doc
    project = client.get("/api/projects/%d" % pid).json()["project"]
    assert project["document_count"] == 1
    assert [d["id"] for d in project["documents"]] == [doc["id"]]
    listed = client.get("/api/projects/%d/documents" % pid).json()["items"]
    assert [d["id"] for d in listed] == [doc["id"]]


def test_duplicate_upload_returns_existing_document(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Duplicates")["id"]
    first = upload(client, pid, fx.RICH_XLIFF12, filename="first.xliff")
    assert first.status_code == 201
    doc = first.json()["document"]

    second = upload(client, pid, fx.RICH_XLIFF12, filename="renamed-copy.xliff")
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["document"]["id"] == doc["id"]
    assert second.json()["document"]["filename"] == "first.xliff"
    assert len(client.get("/api/projects/%d/documents" % pid).json()["items"]) == 1
    assert len(list((home / "data" / "blobs").iterdir())) == 1

    # The same bytes in a different project is a separate document.
    pid2 = create_project(client, "Other")["id"]
    other = upload(client, pid2, fx.RICH_XLIFF12, filename="copy.xliff")
    assert other.status_code == 201
    assert other.json()["created"] is True
    assert other.json()["document"]["id"] != doc["id"]


def test_upload_filename_is_sanitized_for_display(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Names")["id"]
    names = {
        "C:\\Users\\someone\\report final.xliff": "report final.xliff",
        "../../etc/passwd.xliff": "passwd.xliff",
        "..\\..\\ev il.xliff": "ev il.xliff",
        ".hidden.": "hidden",
    }
    for index, (sent, expected) in enumerate(names.items()):
        data = fx.make_xliff12(
            '      <trans-unit id="n%d"><source>Name test %d.</source><target>اختبار الاسم %d.</target></trans-unit>'
            % (index, index, index)
        )
        r = upload(client, pid, data, filename=sent)
        assert r.status_code == 201, r.text
        assert r.json()["document"]["filename"] == expected
        # The stored blob is content-addressed, so no filename-based path exists.
        stored = home / "data" / "blobs" / r.json()["document"]["sha256"]
        assert stored.is_file()
    # Nothing was written outside the blobs directory except the database.
    blob_dir = home / "data" / "blobs"
    assert all(p.is_file() for p in blob_dir.iterdir())
    assert not (home / "data" / "passwd.xliff").exists()
    assert not (home / "passwd.xliff").exists()


@pytest.mark.parametrize(
    "data,filename,status,code",
    [
        (fx.XLIFF11, "old.xliff", 422, "unsupported_xliff"),
        (fx.XLIFF11_NO_NAMESPACE, "old2.xliff", 422, "unsupported_xliff"),
        (fx.XLIFF22, "future.xliff", 422, "unsupported_xliff"),
        (fx.UNKNOWN_NAMESPACE, "unknown.xliff", 422, "unsupported_xliff"),
        (fx.NOT_XLIFF_ROOT, "root.xliff", 400, "invalid_xliff"),
        (fx.NO_UNITS_XLIFF, "empty.xliff", 400, "invalid_xliff"),
        (fx.UNKNOWN_INLINE_ELEMENT_XLIFF, "unknown-inline.xliff", 422, "unsupported_xliff"),
        (fx.decode_and_reencode_external_tag_entity(), "xxe.xliff", 400, "unsafe_xml"),
        (fx.NON_UTF8_XLIFF, "cp1256.xliff", 400, "unsupported_encoding"),
        (fx.NON_UTF8_WITHOUT_DECL, "latin1.xliff", 400, "unsupported_encoding"),
        (fx.RICH_XLIFF12.decode("utf-8").encode("utf-16"), "utf16.xliff", 400, "unsupported_encoding"),
        (fx.MALFORMED_XML, "broken.xliff", 400, "malformed_xml"),
        (b"", "empty-file.xliff", 422, "empty_file"),
    ],
)
def test_bad_imports_are_rejected_with_safe_errors(make_client, data, filename, status, code):
    client, app, home = make_client()
    pid = create_project(client, "Rejects")["id"]
    blobs_before = sorted(p.name for p in (home / "data" / "blobs").iterdir())
    r = upload(client, pid, data, filename=filename)
    assert r.status_code == status, r.text
    payload = r.json()
    assert payload["code"] == code, payload
    assert isinstance(payload["message"], str) and payload["message"]
    # No document was created and no blob was written for a rejected file.
    assert client.get("/api/projects/%d/documents" % pid).json()["items"] == []
    assert sorted(p.name for p in (home / "data" / "blobs").iterdir()) == blobs_before


def test_xlz_and_zip_archives_are_rejected_as_unsupported(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Archives")["id"]
    r = upload(client, pid, b"PK\x03\x04fake zip payload", filename="project.xlz")
    assert r.status_code == 422 and r.json()["code"] == "unsupported_xliff"
    assert ".xlz" in r.json()["message"]
    r2 = upload(client, pid, b"PK\x03\x04fake zip payload", filename="renamed.xliff")
    assert r2.status_code == 422 and r2.json()["code"] == "unsupported_xliff"
    assert "Extract" in r2.json()["message"]


def test_import_error_messages_specific_and_never_leak_text(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Messages")["id"]

    r = upload(client, pid, fx.XLIFF11, "xliff11.xliff")
    assert "1.1" in r.json()["message"] and "not supported" in r.json()["message"]

    r = upload(client, pid, fx.XLIFF22, "xliff22.xliff")
    assert "2.0 or 2.1" in r.json()["message"]

    r = upload(client, pid, fx.UNKNOWN_INLINE_ELEMENT_XLIFF, "inline.xliff")
    assert "span" in r.json()["message"]

    dup_source_xliff2 = fx.XLIFF20.replace(
        b'<source>Hello <pc id="1">world</pc>!</source>',
        b"<source>One source.</source><source>Two sources.</source>",
    )
    assert dup_source_xliff2 != fx.XLIFF20
    r = upload(client, pid, dup_source_xliff2, "dup-source.xliff")
    assert r.status_code == 422 and r.json()["code"] == "unsupported_xliff"
    assert "Multiple <source>" in r.json()["message"]
    assert "Two sources" not in r.text

    secret = b"<source>TOP-SECRET-LEAK-CHECK-12345</source>"
    r = upload(client, pid, fx.MALFORMED_XML + secret, "broken.xliff")
    assert r.status_code == 400 and r.json()["code"] == "malformed_xml"
    assert "TOP-SECRET-LEAK-CHECK-12345" not in r.text

    xxe = fx.decode_and_reencode_external_tag_entity() + b"<!-- CLIENT-PRIVATE-XYZ -->"
    r = upload(client, pid, xxe, "xxe.xliff")
    assert r.status_code == 400 and r.json()["code"] == "unsafe_xml"
    assert "CLIENT-PRIVATE-XYZ" not in r.text and "/etc/hosts" not in r.text

    r = upload(client, pid, fx.NON_UTF8_XLIFF, "cp1256.xliff")
    assert r.status_code == 400 and r.json()["code"] == "unsupported_encoding"
    assert "caf" not in r.text.lower()


def test_upload_size_limit(make_client, monkeypatch):
    client, app, home = make_client()
    pid = create_project(client, "Limits")["id"]
    monkeypatch.setattr(main_module, "MAX_UPLOAD_BYTES", 64)
    r = upload(client, pid, fx.RICH_XLIFF12, "big.xliff")
    assert r.status_code == 422
    assert r.json()["code"] == "file_too_large"
    assert client.get("/api/projects/%d/documents" % pid).json()["items"] == []


def test_import_vendor_files_and_xliff2(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Vendors")["id"]
    expectations = [
        (fx.SDL_XLIFF12, "sdl.xliff", "SDL XLIFF 1.2", "sdl", "1.2", 2, 3, 1, 2),
        (fx.MEMOQ_XLIFF12, "mq.xliff", "memoQ XLIFF 1.2", "memoq", "1.2", 1, 1, 0, 1),
        (fx.MEMSOURCE_XLIFF12, "mx.xliff", "Memsource XLIFF 1.2", "memsource", "1.2", 1, 1, 0, 1),
        (fx.XLIFF20, "x20.xliff", "XLIFF 2.0", "standard", "2.0", 3, 4, 1, 3),
        (fx.XLIFF21, "x21.xliff", "XLIFF 2.1", "standard", "2.1", 3, 4, 1, 3),
    ]
    for data, filename, label, vendor, version, units, segs, locked, editable in expectations:
        r = upload(client, pid, data, filename=filename)
        assert r.status_code == 201, (filename, r.text)
        doc = r.json()["document"]
        assert doc["format_label"] == label
        assert doc["vendor"] == vendor
        assert doc["xliff_version"] == version
        assert doc["unit_count"] == units
        assert doc["segment_count"] == segs
        assert doc["locked_unit_count"] == locked
        assert doc["editable_segment_count"] == editable
        # Vendor states never auto-approve.
        assert doc["status_counts"]["approved"] == 0
        assert doc["status_counts"]["reviewed"] == 0
    docs = client.get("/api/projects/%d/documents" % pid).json()["items"]
    assert len(docs) == 5
    # Newest first.
    assert docs[0]["filename"] == "x21.xliff" and docs[-1]["filename"] == "sdl.xliff"


def test_bom_and_crlf_document_preserves_bytes_and_parses(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Encoding")["id"]
    data = b"\xef\xbb\xbf" + fx.RICH_XLIFF12.replace(b"\n", b"\r\n")
    r = upload(client, pid, data, "crlf-bom.xliff")
    assert r.status_code == 201, r.text
    doc = r.json()["document"]
    assert doc["sha256"] == hashlib.sha256(data).hexdigest()
    assert doc["byte_size"] == len(data)
    assert doc["segment_count"] == 7
    assert (home / "data" / "blobs" / doc["sha256"]).read_bytes() == data
    listing = list_segments(client, doc["id"], page_size=200)
    first = find_segment(listing, "1")
    assert first["source_text"].startswith("Welcome")
    assert first["target_text"].startswith("مرحبًا")


# ---------------------------------------------------------------------------
# Segment listing, filters, search, pagination


def _import_rich(client):
    pid = create_project(client, "Browsing")["id"]
    doc = import_ok(client, pid, fx.RICH_XLIFF12, "rich.xliff")
    return pid, doc


def test_segment_listing_defaults_and_tokens_flag(make_client):
    client, app, home = make_client()
    pid, doc = _import_rich(client)
    listing = list_segments(client, doc["id"], page_size=200)
    assert listing["document_id"] == doc["id"]
    assert listing["total"] == 7 and listing["page"] == 1 and listing["pages"] == 1
    assert listing["scope"] == "all" and listing["qa_filter"] == "all" and listing["status"] is None
    assert [item["ordinal"] for item in listing["items"]] == [1, 2, 3, 4, 5, 6, 7]
    assert [item["unit_id"] for item in listing["items"]] == ["1", "2", "3", "4", "5", "6", "7"]
    assert all(item["segment_id"] == "1" for item in listing["items"])
    first = listing["items"][0]
    # Tokens are omitted unless requested; issues and counts are always included.
    assert "source_tokens" not in first and "target_tokens" not in first
    assert first["issue_counts"] == {"open": 0, "open_errors": 0, "open_warnings": 0, "dismissed": 0}
    assert first["issues"] == []
    assert first["status"] == "pre_translated" and first["current_version_no"] == 1
    assert len(listing["items"]) == 7
    by_ord = {item["ordinal"]: item for item in listing["items"]}
    assert by_ord[3]["issue_counts"]["open_errors"] == 1
    assert by_ord[3]["issues"][0]["rule_id"] == "tag_mismatch"
    assert by_ord[4]["locked"] is True and by_ord[4]["editable"] is False
    assert by_ord[5]["status"] == "untranslated" and by_ord[5]["target_text"] == ""
    assert by_ord[6]["status"] == "untranslated"
    assert listing["qa_summary"]["open_errors"] == 3
    assert listing["qa_summary"]["checked_segments"] == 6
    assert listing["qa_summary"]["skipped_locked_segments"] == 1

    with_tokens = list_segments(client, doc["id"], page_size=200, include_tokens="true")
    item2 = with_tokens["items"][1]
    assert [t["kind"] for t in item2["source_tokens"]] == [
        "text", "tag", "text", "tag", "text", "tag", "text"
    ]
    assert [t["text"] for t in item2["source_tokens"] if t["kind"] == "text"] == [
        "Open ", "Settings", " and tap ", "."
    ]
    assert [t["raw"] for t in item2["target_tokens"] if t["kind"] == "tag"] == [
        '<g id="1">',
        "</g>",
        '<x id="2"/>',
    ]
    assert all("source_tokens" in item and "target_tokens" in item for item in with_tokens["items"])


def test_segment_filters_scope_status_and_qa(make_client):
    client, app, home = make_client()
    pid, doc = _import_rich(client)
    did = doc["id"]

    def ordinals(**params):
        params.setdefault("page_size", 200)
        r = list_segments(client, did, **params)
        return [item["ordinal"] for item in r["items"]]

    assert ordinals(scope="all") == [1, 2, 3, 4, 5, 6, 7]
    assert ordinals(scope="editable") == [1, 2, 3, 5, 6, 7]
    assert ordinals(scope="locked") == [4]
    assert ordinals(status="untranslated") == [5, 6]
    assert ordinals(status="pre_translated") == [1, 2, 3, 4, 7]
    assert ordinals(status="reviewed") == []
    assert ordinals(status="approved") == []
    assert ordinals(qa="all") == [1, 2, 3, 4, 5, 6, 7]
    assert ordinals(qa="issues") == [3, 5, 6]
    assert ordinals(qa="errors") == [3, 5, 6]
    assert ordinals(qa="warnings") == []
    assert ordinals(qa="clean") == [1, 2, 4, 7]
    assert ordinals(qa="dismissed") == []
    assert ordinals(scope="editable", status="pre_translated", qa="clean") == [1, 2, 7]
    assert ordinals(scope="locked", status="untranslated") == []


def test_segment_search_normalizes_only_for_matching(make_client):
    client, app, home = make_client()
    pid, doc = _import_rich(client)
    did = doc["id"]

    def search(q, **extra):
        r = list_segments(client, did, search=q, page_size=200, **extra)
        return [item["ordinal"] for item in r["items"]], r

    # English source match is case-insensitive.
    assert search("SETTINGS")[0] == [2]
    assert search("welcome")[0] == [1]
    # Arabic target match works with a query that has no hamza (أ -> ا).
    # 'الاعداد' matches 'الإعدادات' (unit 2) as a substring, and 'الأعداد' (unit 7).
    found, listing = search("الاعداد")
    assert found == [2, 7]
    assert listing["search"] == "الاعداد"
    # Stored text is never normalized or altered by searching.
    seg7 = get_segment(client, listing["items"][-1]["id"])
    assert seg7["target_text"] == "الأعداد: ١٬٢٥٠ عنصرًا."
    assert seg7["target_text"].startswith("الأعداد")
    assert seg7["source_text"] == "Numbers: 1,250 items."
    # Diacritics/tatweel in the query are ignored during matching.
    assert search("السَّلَام")[0] == []
    # Match by unit id and segment id.
    assert search("7")[0] == [7]
    # '5' matches unit 5's ids and also '1,250' in unit 7's source text.
    assert search("5")[0] == [5, 7]
    # Combined with other filters.
    assert search("افتح", scope="editable", qa="clean")[0] == [2]
    assert search("افتح", qa="errors")[0] == []
    assert search("no-such-text")[0] == []
    # Whitespace-only search behaves like no search.
    assert search("   ")[0] == [1, 2, 3, 4, 5, 6, 7]


def test_segment_pagination_and_validation(make_client):
    client, app, home = make_client()
    pid, doc = _import_rich(client)
    did = doc["id"]
    page1 = list_segments(client, did, page=1, page_size=3)
    assert page1["total"] == 7 and page1["pages"] == 3 and page1["page"] == 1
    assert [i["ordinal"] for i in page1["items"]] == [1, 2, 3]
    page2 = list_segments(client, did, page=2, page_size=3)
    assert [i["ordinal"] for i in page2["items"]] == [4, 5, 6]
    page3 = list_segments(client, did, page=3, page_size=3)
    assert [i["ordinal"] for i in page3["items"]] == [7]
    beyond = list_segments(client, did, page=4, page_size=3)
    assert beyond["items"] == [] and beyond["total"] == 7 and beyond["pages"] == 3
    # Filters apply before pagination.
    filtered = list_segments(client, did, qa="issues", page=2, page_size=2)
    assert filtered["total"] == 3 and filtered["pages"] == 2
    assert [i["ordinal"] for i in filtered["items"]] == [6]

    bad_cases = [
        {"page": 0},
        {"page_size": 0},
        {"page_size": 201},
        {"scope": "everything"},
        {"status": "done"},
        {"qa": "unknown"},
    ]
    for params in bad_cases:
        r = client.get("/api/documents/%d/segments" % did, params=params)
        assert r.status_code == 422, (params, r.text)
        assert r.json()["code"] == "validation_error"


def test_xliff2_segments_have_distinct_segment_ids_per_unit(make_client):
    client, app, home = make_client()
    pid = create_project(client, "X2")["id"]
    doc = import_ok(client, pid, fx.XLIFF21, "x21.xliff")
    listing = list_segments(client, doc["id"], page_size=200)
    items = listing["items"]
    assert [(i["ordinal"], i["unit_id"], i["segment_id"], i["unit_ordinal"]) for i in items] == [
        (1, "u1", "s1", 1),
        (2, "u2", "s2", 2),
        (3, "u2", "s3", 2),
        (4, "u3", "s4", 3),
    ]
    assert [i["status"] for i in items] == [
        "pre_translated",
        "untranslated",
        "untranslated",
        "pre_translated",
    ]
    assert [i["locked"] for i in items] == [False, False, False, True]
    assert [i["issue_counts"]["open_errors"] for i in items] == [0, 1, 1, 0]
    assert items[1]["issue_counts"]["open_errors"] == 1

    errors = list_segments(client, doc["id"], qa="errors", page_size=200)
    assert [i["segment_id"] for i in errors["items"]] == ["s2", "s3"]
    locked = list_segments(client, doc["id"], scope="locked", page_size=200)
    assert [(i["unit_id"], i["segment_id"]) for i in locked["items"]] == [("u3", "s4")]
    detail = get_segment(client, items[0]["id"])
    assert detail["document_id"] == doc["id"]
    assert (detail["unit_id"], detail["segment_id"]) == ("u1", "s1")
    pc_tags = [t for t in detail["target_tokens"] if t["kind"] == "tag"]
    assert [t["raw"] for t in pc_tags] == ['<pc id="1">', "</pc>"]
    assert detail["vendor_status"] == "initial"
    assert detail["versions"][0]["version_no"] == 1
    assert detail["versions"][0]["action"] == "import"


def test_unknown_documents_and_segments(make_client):
    client, app, home = make_client()
    assert client.get("/api/documents/424242").json() == {
        "code": "not_found",
        "message": "Document not found",
    }
    for path in ("/api/documents/424242/segments", "/api/documents/424242/qa", "/api/documents/424242/audit"):
        r = client.get(path)
        assert r.status_code == 404, path
    assert client.get("/api/segments/424242").status_code == 404
    assert client.put("/api/segments/424242", json={"base_version": 1, "target_tokens": []}).status_code == 404
    assert client.post("/api/segments/424242/approve").status_code == 404
