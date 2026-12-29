"""Phase 2 backend: translation memory, term base, term QA rules and scoping."""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import pytest

import fixtures_data as fx
from helpers import (
    create_project,
    edit_ok,
    edit_segment,
    get_segment,
    import_ok,
    issue_for,
    list_segments,
    open_issues,
    text_tokens,
    upload,
)
from trags.db import AuditLog


def simple_xliff(units, src="en", tgt="ar", version="1.2"):
    body = []
    for uid, source, target in units:
        target_xml = (
            "<target/>" if target is None else "<target>%s</target>" % escape(target)
        )
        body.append(
            '<trans-unit id="%s"><source>%s</source>%s</trans-unit>'
            % (uid, escape(source), target_xml)
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<xliff version="%s" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="sample.xliff" source-language="%s" target-language="%s" '
        'datatype="plaintext"><body>%s</body></file></xliff>'
        % (version, src, tgt, "".join(body))
    ).encode("utf-8")


def db_session(app):
    return app.state.session_factory()


def audit_rows(app, action=None):
    session = db_session(app)
    try:
        query = session.query(AuditLog)
        if action:
            query = query.filter(AuditLog.action == action)
        return [
            {
                "action": row.action,
                "details": row.details_json,
                "project_id": row.project_id,
                "document_id": row.document_id,
                "segment_id": row.segment_id,
            }
            for row in query.order_by(AuditLog.id.asc()).all()
        ]
    finally:
        session.close()


def make_project(api, name="Test Project", **extra):
    body = {"name": name}
    body.update(extra)
    response = api.post("/api/projects", json=body)
    assert response.status_code == 201, response.text
    return response.json()["project"]


def create_tm(api, **body):
    return api.post("/api/tm/units", json=body)


def create_term(api, **body):
    return api.post("/api/terms", json=body)


# ---------------------------------------------------------------------------
# Translation memory CRUD


def test_tm_crud_and_validation(make_client):
    client, app, home = make_client()
    created = create_tm(
        client,
        source_text="  Save changes  ",
        target_text=" احفظ التغييرات ",
        approved=True,
        note="UI button",
    )
    assert created.status_code == 201, created.text
    unit = created.json()["unit"]
    assert unit["source_text"] == "Save changes"
    assert unit["target_text"] == "احفظ التغييرات"
    assert unit["approved"] is True
    assert unit["origin"] == "manual"
    assert unit["client"] == "" and unit["domain"] == "" and unit["project_id"] is None
    uid = unit["id"]

    fetched = client.get("/api/tm/units/%d" % uid)
    assert fetched.status_code == 200
    assert fetched.json()["unit"]["source_text"] == "Save changes"

    listed = client.get("/api/tm/units", params={"search": "save"}).json()
    assert [item["id"] for item in listed["items"]] == [uid]
    assert listed["total"] == 1
    assert listed["stats"] == {"total_units": 1, "approved_units": 1}
    assert client.get("/api/tm/units", params={"search": "not-there"}).json()["total"] == 0

    patched = client.patch(
        "/api/tm/units/%d" % uid, json={"target_text": "خزّن التغييرات", "approved": False}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["unit"]["target_text"] == "خزّن التغييرات"
    assert patched.json()["unit"]["approved"] is False

    # Validation errors.
    assert create_tm(client, source_text="", target_text="x").status_code == 422
    assert create_tm(client, source_text="x", target_text="  ").status_code == 422
    assert create_tm(client, source_text="x", target_text="y", approved="yes").status_code == 422
    assert create_tm(client, source_text="x", target_text="y", project_id=99999).status_code == 404
    assert create_tm(client, source_text="x", target_text="y", source_locale="bad locale!").status_code == 422
    assert create_tm(client, source_text="x", target_text="y", client=123).status_code == 422
    assert client.get("/api/tm/units/99999").status_code == 404
    assert client.get("/api/tm/units/abc").status_code in (404, 422)
    assert client.get("/api/tm/units", params={"page": 0}).status_code == 422
    assert client.get("/api/tm/units", params={"page_size": 500}).status_code == 422

    deleted = client.delete("/api/tm/units/%d" % uid)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": uid}
    assert client.get("/api/tm/units/%d" % uid).status_code == 404

    actions = [row["action"] for row in audit_rows(app)]
    assert actions == ["tm.create", "tm.update", "tm.delete"]
    # Audit never stores text.
    dump = json.dumps(audit_rows(app), ensure_ascii=False)
    assert "Save changes" not in dump and "احفظ" not in dump


# ---------------------------------------------------------------------------
# Translation memory import / export


def test_tm_import_json_csv_tmx_and_dedupe(make_client):
    client, app, home = make_client()
    payload = {
        "units": [
            {"source": "Open file", "target": "افتح الملف", "approved": True},
            {"source": "Open file", "target": "افتح الملف", "approved": True},
            {"source": "Close file", "target": "أغلق الملف", "domain": "desktop"},
        ]
    }
    r = client.post(
        "/api/tm/import",
        files={"file": ("units.json", json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["format"] == "json"
    assert body["added"] == 2 and body["skipped"] == 1 and body["total"] == 3
    assert body["units"][0]["source_text"] == "Open file"
    assert body["units"][1]["domain"] == "desktop"

    # Re-importing skips everything; defaults apply to new rows.
    r = client.post(
        "/api/tm/import",
        files={"file": ("units.json", json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")},
    )
    assert r.json()["added"] == 0 and r.json()["skipped"] == 3

    csv_data = "\ufeffsource,target,approved,note\r\nPrint page,اطبع الصفحة,true,menu\r\n"
    r = client.post(
        "/api/tm/import",
        files={"file": ("units.csv", csv_data.encode("utf-8"), "text/csv")},
        data={"client": "Acme", "domain": "web"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "csv" and r.json()["added"] == 1
    added = r.json()["units"][0]
    assert added["client"] == "Acme" and added["domain"] == "web"
    assert added["note"] == "menu" and added["approved"] is True

    tmx = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<tmx version="1.4"><header creationtool="test" segtype="sentence" adminlang="en" '
        'srclang="en" datatype="plaintext"/><body>'
        '<tu tuid="1"><prop type="x-approved">true</prop><prop type="x-client">Acme</prop>'
        '<note>from tmx</note>'
        '<tuv xml:lang="en"><seg>Welcome aboard</seg></tuv>'
        '<tuv xml:lang="ar"><seg>مرحبًا بك على متن الطائرة</seg></tuv></tu>'
        '<tu tuid="2"><tuv xml:lang="en"><seg>Only one side</seg></tuv></tu>'
        "</body></tmx>"
    )
    r = client.post(
        "/api/tm/import",
        files={"file": ("units.tmx", tmx.encode("utf-8"), "application/xml")},
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "tmx" and r.json()["added"] == 1 and r.json()["skipped"] == 1
    unit = r.json()["units"][0]
    assert unit["source_locale"] == "en" and unit["target_locale"] == "ar"
    assert unit["approved"] is True and unit["client"] == "Acme" and unit["note"] == "from tmx"

    listed = client.get("/api/tm/units", params={"page_size": 100}).json()
    assert listed["total"] == 4
    assert listed["stats"] == {"total_units": 4, "approved_units": 3}


def test_tm_import_rejects_bad_inputs_and_limits(make_client):
    client, app, home = make_client()

    def upload_tm(name, data, **extra):
        return client.post("/api/tm/import", files={"file": (name, data, "application/octet-stream")}, data=extra)

    # Non-UTF-8
    r = upload_tm("bad.csv", "source,target\r\nA,B\r\n".encode("utf-16"))
    assert r.status_code == 422 and r.json()["code"] == "unsupported_encoding"
    # Empty
    assert upload_tm("empty.csv", b"").json()["code"] == "empty_file"
    # Incomplete row → nothing imported
    r = upload_tm("bad.csv", "source,target\r\nOnlySource,\r\n".encode("utf-8"))
    assert r.status_code == 422
    assert client.get("/api/tm/units").json()["total"] == 0
    # CSV missing headers
    r = upload_tm("bad.csv", "foo,bar\r\n1,2\r\n".encode("utf-8"))
    assert r.status_code == 422 and r.json()["code"] == "malformed_csv"
    # DTD / entity declaration is rejected
    evil = b'<?xml version="1.0"?><!DOCTYPE tmx [<!ENTITY x "y">]><tmx version="1.4"><body/></tmx>'
    r = upload_tm("evil.tmx", evil)
    assert r.status_code == 422 and r.json()["code"] == "unsafe_xml"
    # Not TMX
    r = upload_tm("not.tmx", b"<html><body/></html>")
    assert r.status_code == 422 and r.json()["code"] == "malformed_tmx"
    # Unknown extension / format
    r = upload_tm("weird.xyz", b"hello")
    assert r.status_code == 422 and r.json()["code"] == "unsupported_tm_format"
    r = client.post(
        "/api/tm/import",
        files={"file": ("a.json", b"[]", "application/json")},
        data={"format": "xlsx"},
    )
    assert r.status_code == 422 and r.json()["code"] == "unsupported_tm_format"
    # Malformed JSON
    r = upload_tm("bad.json", b"{not json")
    assert r.status_code == 422 and r.json()["code"] == "malformed_json"
    # Bad locale default
    r = upload_tm("a.json", b'[{"source":"a","target":"b"}]', source_locale="not a locale!")
    assert r.status_code == 422
    # Unknown project id
    r = upload_tm("a.json", b'[{"source":"a","target":"b"}]', project_id="99999")
    assert r.status_code == 404
    assert client.get("/api/tm/units").json()["total"] == 0


def test_tm_export_formats_headers_and_roundtrip(make_client):
    client, app, home = make_client()
    create_tm(
        client,
        source_text="Export test <one> & two",
        target_text="اختبار التصدير <واحد> واثنان",
        approved=True,
        client="Acme",
        domain="legal",
        note="note text",
    )
    create_tm(client, source_text="Unapproved unit", target_text="وحدة غير معتمدة", approved=False)

    for fmt in ("json", "csv", "tmx"):
        r = client.get("/api/tm/export", params={"format": fmt})
        assert r.status_code == 200, r.text
        assert r.headers["content-disposition"].startswith("attachment; filename=\"trags-tm-")
        assert r.headers["content-disposition"].endswith('.' + fmt + '"')
        assert r.headers["cache-control"] == "no-store"
        assert "sandbox" in r.headers["content-security-policy"]

    js = client.get("/api/tm/export", params={"format": "json"}).json()
    assert js["format"] == "trags-tm-v1"
    assert [u["source"] for u in js["units"]] == ["Export test <one> & two", "Unapproved unit"]
    assert js["units"][0]["client"] == "Acme" and js["units"][0]["target_locale"] == "ar"

    approved_only = client.get(
        "/api/tm/export", params={"format": "json", "approved": "true"}
    ).json()
    assert [u["source"] for u in approved_only["units"]] == ["Export test <one> & two"]

    csv_export = client.get("/api/tm/export", params={"format": "csv"})
    assert csv_export.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(csv_export.content.decode("utf-8-sig"))))
    assert rows[0]["source"] == "Export test <one> & two"
    assert rows[0]["approved"] == "true" and rows[1]["approved"] == "false"

    tmx_export = client.get("/api/tm/export", params={"format": "tmx"})
    root = ET.fromstring(tmx_export.content)
    assert root.tag == "tmx"
    tus = root.findall("./body/tu")
    assert len(tus) == 2
    segs = ["".join(t.itertext()) for t in tus[0].findall("./tuv/seg")]
    assert segs == ["Export test <one> & two", "اختبار التصدير <واحد> واثنان"]
    props = {p.attrib["type"]: p.text for p in tus[0].findall("./prop")}
    assert props == {"x-client": "Acme", "x-domain": "legal", "x-approved": "true"}
    assert tus[0].findtext("./note") == "note text"

    # Unsupported export format
    r = client.get("/api/tm/export", params={"format": "xlsx"})
    assert r.status_code == 422 and r.json()["code"] == "unsupported_tm_format"

    # Round-trip into a fresh home.
    other, app2, home2 = make_client(subdir="home2")
    exported_json = client.get("/api/tm/export", params={"format": "json"}).content
    r = other.post(
        "/api/tm/import", files={"file": ("roundtrip.json", exported_json, "application/json")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["added"] == 2
    re_exported = other.get("/api/tm/export", params={"format": "json"}).json()
    for key in ("source", "target", "client", "domain", "approved", "note", "source_locale", "target_locale"):
        assert [u[key] for u in js["units"]] == [u[key] for u in re_exported["units"]], key


# ---------------------------------------------------------------------------
# Translation memory lookup / scoping / ranking


def _seed_lookup_units(client, proj_a, proj_b):
    base = {"source_locale": "en", "target_locale": "ar"}
    units = {}

    def add(key, **extra):
        body = dict(base, **extra)
        r = create_tm(client, **body)
        assert r.status_code == 201, r.text
        units[key] = r.json()["unit"]["id"]

    add("shared", source_text="Please save the document.", target_text="يرجى حفظ المستند.", approved=True)
    add("project_a", source_text="Please save the document.", target_text="احفظ المستند من فضلك.", approved=True, project_id=proj_a)
    add("client_acme", source_text="Please save the document.", target_text="من فضلك خزّن المستند.", approved=True, client="Acme")
    add("domain_legal", source_text="Please save the document.", target_text="يرجى تثبيت المستند.", approved=True, domain="legal")
    add("unapproved", source_text="Please save the document.", target_text="حفظ المستند", approved=False)
    add("project_b", source_text="Please save the document.", target_text="مستند المشروع الآخر", approved=True, project_id=proj_b)
    add("client_other", source_text="Please save the document.", target_text="مستند عميل آخر", approved=True, client="Other")
    add("domain_medical", source_text="Please save the document.", target_text="مستند طبي", approved=True, domain="medical")
    add("locale_fr", source_text="Please save the document.", target_text="Enregistrer le document", approved=True, source_locale="en", target_locale="fr")
    add("close", source_text="Please save the documents now.", target_text="يرجى حفظ المستندات الآن.", approved=True)
    add("unrelated", source_text="Completely different sentence about weather.", target_text="جملة مختلفة تمامًا.", approved=True)
    return units


def test_tm_lookup_exact_filters_and_ranking(make_client):
    client, app, home = make_client()
    proj_a = make_project(client, "Project A", client="Acme", domain="legal")["id"]
    proj_b = make_project(client, "Project B", client="Globex", domain="software")["id"]
    units = _seed_lookup_units(client, proj_a, proj_b)

    r = client.post(
        "/api/tm/lookup",
        json={"source_text": "Please save the document.", "project_id": proj_a},
    )
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["client"] == "Acme" and payload["domain"] == "legal"
    exact_ids = [u["id"] for u in payload["exact"]]
    # Out-of-scope units are excluded.
    for key in ("project_b", "client_other", "domain_medical", "locale_fr"):
        assert units[key] not in exact_ids, key
    # In-scope units: project, client, domain, shared, unapproved.
    assert set(exact_ids) == {
        units["project_a"],
        units["client_acme"],
        units["domain_legal"],
        units["shared"],
        units["unapproved"],
    }
    # Ranking: approved first, then most specific scope, unapproved last.
    assert exact_ids[0] == units["project_a"]
    assert exact_ids[1] == units["client_acme"]
    assert exact_ids[2] == units["domain_legal"]
    assert exact_ids[3] == units["shared"]
    assert exact_ids[4] == units["unapproved"]
    assert all(u["match"] == "exact" and u["score"] == 1.0 for u in payload["exact"])
    assert payload["total_fuzzy"] >= 1

    # Fuzzy candidates: "documents now" is similar to "document"; the
    # unrelated sentence is below the default 0.5 min score.
    fuzzy_ids = [u["id"] for u in payload["fuzzy"]]
    assert units["close"] in fuzzy_ids
    assert units["unrelated"] not in fuzzy_ids
    assert all(u["match"] == "fuzzy" and u["score"] >= 0.5 for u in payload["fuzzy"])
    assert payload["fuzzy"] == sorted(payload["fuzzy"], key=lambda u: u["score"], reverse=True)

    # Explicit min_score widens the fuzzy search.
    wide = client.post(
        "/api/tm/lookup",
        json={"source_text": "Please save the document.", "project_id": proj_a, "min_score": 0.0, "limit": 100},
    ).json()
    assert units["unrelated"] in [u["id"] for u in wide["fuzzy"]]

    # Without a project only shared units apply (no project-specific units).
    shared_only = client.post(
        "/api/tm/lookup", json={"source_text": "Please save the document."}
    ).json()
    shared_ids = {u["id"] for u in shared_only["exact"]}
    assert units["project_a"] not in shared_ids and units["project_b"] not in shared_ids
    assert units["shared"] in shared_ids and units["unapproved"] in shared_ids

    # Explicit client/domain filters restrict wildcard matching.
    filtered = client.post(
        "/api/tm/lookup",
        json={"source_text": "Please save the document.", "client": "Acme", "domain": "legal"},
    ).json()
    filtered_ids = {u["id"] for u in filtered["exact"]}
    assert units["shared"] in filtered_ids and units["client_acme"] in filtered_ids
    assert units["client_other"] not in filtered_ids and units["domain_medical"] not in filtered_ids

    # Locale pair filter.
    none = client.post(
        "/api/tm/lookup",
        json={"source_text": "Please save the document.", "source_locale": "de", "target_locale": "ar"},
    ).json()
    assert none["exact"] == [] and none["fuzzy"] == []

    # Limit and validation.
    limited = client.post(
        "/api/tm/lookup", json={"source_text": "Please save the document.", "project_id": proj_a, "limit": 2}
    ).json()
    assert len(limited["exact"]) == 2
    assert client.post("/api/tm/lookup", json={"source_text": ""}).status_code == 422
    assert client.post("/api/tm/lookup", json={"source_text": "x", "limit": 0}).status_code == 422
    assert client.post("/api/tm/lookup", json={"source_text": "x", "min_score": 2}).status_code == 422
    assert client.post("/api/tm/lookup", json={"source_text": "x", "project_id": 99999}).status_code == 404


# ---------------------------------------------------------------------------
# Term base CRUD / import / export / check


def test_term_crud_duplicates_and_validation(make_client):
    client, app, home = make_client()
    r = create_term(client, source_term="Save", target_term="حفظ", note="button label")
    assert r.status_code == 201, r.text
    entry = r.json()["entry"]
    assert entry["source_term"] == "Save" and entry["target_term"] == "حفظ"
    assert entry["approved"] is True and entry["forbidden"] is False
    assert entry["source_locale"] == "en" and entry["target_locale"] == "ar"
    eid = entry["id"]

    # Duplicate under case/diacritic-insensitive normalization → 409.
    dup = create_term(client, source_term="save", target_term="حفظ")
    assert dup.status_code == 409 and dup.json()["code"] == "duplicate_term"
    # Different case_sensitive flag / scope is allowed.
    assert create_term(client, source_term="Save", target_term="حفظ", case_sensitive=True).status_code == 201
    assert create_term(client, source_term="Save", target_term="حفظ", client="Acme").status_code == 201

    forbidden = create_term(client, target_term="احفظ الآن", forbidden=True, note="deprecated")
    assert forbidden.status_code == 201, forbidden.text
    assert forbidden.json()["entry"]["source_term"] == ""
    # Forbidden entries still need target_term.
    assert create_term(client, source_term="Save", target_term="", forbidden=True).status_code == 422
    # Approved entries need source_term.
    assert create_term(client, source_term="", target_term="حفظ").status_code == 422
    assert create_term(client, source_term="Save", target_term="حفظ", approved="true").status_code == 422
    assert create_term(client, source_term="Save", target_term="x" * 501).status_code == 422
    assert create_term(client, source_term="Save", target_term="حفظ", target_locale="ar-EG").status_code == 201

    listed = client.get("/api/terms", params={"search": "save"}).json()
    assert listed["total"] == 4
    assert listed["stats"] == {
        "total_entries": 5,
        "approved_entries": 5,
        "forbidden_entries": 1,
    }
    only_forbidden = client.get("/api/terms", params={"forbidden": "true"}).json()
    assert only_forbidden["total"] == 1 and only_forbidden["items"][0]["forbidden"] is True

    # Patching: duplicate in the same scope is rejected; valid patch updates.
    other = create_term(client, source_term="Print", target_term="طباعة").json()["entry"]
    r = client.patch("/api/terms/%d" % other["id"], json={"source_term": "save", "target_term": "حفظ"})
    assert r.status_code == 409 and r.json()["code"] == "duplicate_term"
    r = client.patch("/api/terms/%d" % other["id"], json={"target_term": "اطبع", "approved": False})
    assert r.status_code == 200, r.text
    assert r.json()["entry"]["target_term"] == "اطبع" and r.json()["entry"]["approved"] is False

    assert client.get("/api/terms/99999").status_code == 404
    assert client.delete("/api/terms/%d" % eid).json() == {"deleted": True, "id": eid}
    assert client.get("/api/terms/%d" % eid).status_code == 404

    actions = [row["action"] for row in audit_rows(app)]
    assert actions.count("term.create") == 6
    assert "term.update" in actions and "term.delete" in actions


def test_term_import_export_and_check(make_client):
    client, app, home = make_client()
    pid = make_project(client, "Banking", client="Acme", domain="finance")["id"]

    csv_text = (
        "\ufeffsource_term,target_term,approved,forbidden,case_sensitive,note\r\n"
        "account,حساب,true,false,false,core term\r\n"
        "interest rate,سعر الفائدة,true,false,true,\r\n"
        "interest rate,سعر الفائدة,true,false,true,duplicate row\r\n"
        "loan,قرض,true,true,false,forbidden word\r\n"
    )
    r = client.post(
        "/api/terms/import",
        files={"file": ("terms.csv", csv_text.encode("utf-8"), "text/csv")},
        data={"client": "Acme", "domain": "finance"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["format"] == "csv" and body["added"] == 3 and body["skipped"] == 1
    assert body["entries"][0]["client"] == "Acme" and body["entries"][0]["domain"] == "finance"
    assert body["entries"][2]["forbidden"] is True

    json_text = json.dumps(
        {
            "terms": [
                {"source": "deposit", "target": "إيداع"},
                {"source_term": "withdraw", "target_term": "سحب", "project_id": pid},
                # Same terms as the CSV rows but different scope (shared): allowed.
                {"source_term": "account", "target_term": "حساب"},
            ]
        }
    )
    r = client.post(
        "/api/terms/import",
        files={"file": ("terms.json", json_text.encode("utf-8"), "application/json")},
    )
    assert r.status_code == 201, r.text
    assert r.json()["added"] == 3  # shared "account" differs in scope from Acme/finance

    # Import rejections.
    def upload_terms(name, data, **extra):
        return client.post("/api/terms/import", files={"file": (name, data, "application/octet-stream")}, data=extra)

    assert upload_terms("bad.csv", "source,target\r\nA,B\r\n".encode("utf-16")).json()["code"] == "unsupported_encoding"
    assert upload_terms("bad.csv", b"foo,bar\r\n1,2\r\n").json()["code"] == "malformed_csv"
    assert upload_terms("bad.csv", b"source_term,target_term\r\nOnlySource,\r\n").status_code == 422
    assert upload_terms("bad.json", b"[not json").json()["code"] == "malformed_json"
    assert upload_terms("bad.json", b'{"foo": 1}').json()["code"] == "malformed_json"
    assert upload_terms("bad.json", b'[{"source_term":"a","target_term":"b"}]', project_id="99999").status_code == 404

    # Export CSV (BOM + headers) and JSON, filtered by scope.
    csv_export = client.get("/api/terms/export", params={"format": "csv", "client": "Acme", "domain": "finance"})
    assert csv_export.status_code == 200
    assert csv_export.headers["content-disposition"].startswith("attachment;")
    assert csv_export.headers["cache-control"] == "no-store"
    assert "sandbox" in csv_export.headers["content-security-policy"]
    assert csv_export.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(csv_export.content.decode("utf-8-sig"))))
    # Scoped export includes Acme/finance entries plus wildcard (shared) rows.
    assert len(rows) == 6
    assert rows[0]["source_term"] == "account" and rows[0]["target_term"] == "حساب"
    assert rows[0]["client"] == "Acme" and rows[0]["domain"] == "finance"
    assert rows[2]["forbidden"] == "true"
    assert [r["source_term"] for r in rows[3:]] == ["deposit", "withdraw", "account"]
    assert rows[3]["client"] == "" and rows[5]["client"] == ""
    scoped_only = client.get(
        "/api/terms/export", params={"format": "json", "client": "Acme", "domain": "finance", "forbidden": "true"}
    ).json()
    assert [t["target_term"] for t in scoped_only["terms"]] == ["قرض"]

    js = client.get("/api/terms/export", params={"format": "json"}).json()
    assert js["format"] == "trags-terms-v1"
    assert len(js["terms"]) == 6
    assert client.get("/api/terms/export", params={"format": "xlsx"}).status_code == 422

    # Term check: required, missing and forbidden usage.
    check = client.post(
        "/api/terms/check",
        json={
            "source_text": "Open a new account and check the Interest Rates. Withdraw cash.",
            "target_text": "افتح حسابًا جديدًا وتحقق من أسعار الفائدة. اسحب النقد بقرض.",
            "project_id": pid,
        },
    )
    assert check.status_code == 200, check.text
    result = check.json()
    # Required: "account" (Acme/finance), "account" (shared), "interest rate", "withdraw" (project).
    assert result["summary"]["required"] == 4
    summary = result["summary"]
    # account => حساب matches "حسابًا"; interest rate => سعر الفائدة does not
    # match the plural "أسعار الفائدة"; withdraw => سحب matches "اسحب".
    assert summary["missing"] == 1
    missing_terms = [t["source_term"] for t in result["missing"]]
    assert missing_terms == ["interest rate"]
    # trial-like: "withdraw" only exists in project scope (source says "Withdraw")
    assert summary["forbidden"] == 1 and summary["used_forbidden"] == 1
    assert result["used_forbidden"][0]["target_term"] == "قرض"
    assert result["used_forbidden"][0]["matched"] == "قرض"

    # Corrected target resolves the missing term.
    ok = client.post(
        "/api/terms/check",
        json={
            "source_text": "Open a new account and check the interest rate.",
            "target_text": "افتح حسابًا جديدًا وتحقق من سعر الفائدة.",
            "project_id": pid,
        },
    ).json()
    assert ok["summary"]["missing"] == 0
    assert ok["required"][0]["in_target"] is True

    assert client.post("/api/terms/check", json={"source_text": 123}).status_code == 422


# ---------------------------------------------------------------------------
# Term QA rules inside documents + approval/TM integration


def test_term_qa_rules_scoping_and_dismissal(make_client):
    client, app, home = make_client()
    project = make_project(client, "Banking", client="Acme", domain="finance")
    pid = project["id"]
    doc = import_ok(
        client,
        pid,
        simple_xliff(
            [
                ("1", "Open a new account.", "افتح حسابًا جديدًا."),
                ("2", "Open a new account now.", "افتح حسابًا جديدًا بقرض."),
            ]
        ),
        "bank.xliff",
    )
    # No terms yet → no term issues.
    listing = list_segments(client, doc["id"], page_size=100, include_tokens="true")
    segs = {item["ordinal"]: get_segment(client, item["id"]) for item in listing["items"]}
    assert not any(i["rule_id"].startswith("term_") for i in segs[1]["issues"])

    # Scoped term (Acme/finance): source "account" → target "حساب" (approved).
    create_term(client, source_term="account", target_term="حساب", client="Acme", domain="finance")
    create_term(client, target_term="قرض", forbidden=True, client="Acme", domain="finance")

    seg1 = get_segment(client, segs[1]["id"])
    assert [i["rule_id"] for i in open_issues(seg1)] == []
    seg2 = get_segment(client, segs[2]["id"])
    issues2 = open_issues(seg2)
    assert [i["rule_id"] for i in issues2] == ["term_forbidden"]
    assert [i["rule_id"] for i in seg2["issues"]] == ["term_forbidden"]
    issue = issue_for(seg2, "term_forbidden")
    assert issue["severity"] == "error" and issue["category"] == "Terminology"
    # Details reference the offending term-base entry, never the segment text.
    assert "افتح حسابًا جديدًا" not in json.dumps(issue["details"], ensure_ascii=False)
    assert issue["details"]["forbidden"][0]["target_term"] == "قرض"
    assert issue["details"]["forbidden"][1:] == []

    # Approved term present in source but missing from target.
    # ("Open" => "افتح" is already in the target, so add a term whose target
    # is not: "new" => "مستحدث").
    missing_term = create_term(
        client, source_term="new", target_term="مستحدث", client="Acme", domain="finance"
    ).json()["entry"]
    seg1 = get_segment(client, segs[1]["id"])
    missing = issue_for(seg1, "term_missing")
    assert missing["severity"] == "error" and missing["details"]["count"] == 1
    assert missing["details"]["missing"][0]["source_term"] == "new"
    assert missing["details"]["missing"][0]["target_term"] == "مستحدث"

    # A term scoped to another client does not apply.
    other = make_project(client, "Other", client="Globex", domain="finance")
    doc_other = import_ok(
        client, other["id"], simple_xliff([("1", "Open a new account.", "افتح حسابًا.")]), "other.xliff"
    )
    other_seg = get_segment(
        client, list_segments(client, doc_other["id"])["items"][0]["id"]
    )
    assert not any(i["rule_id"].startswith("term_") for i in other_seg["issues"])

    # Unapproved term entries never fire.
    create_term(
        client, source_term="account", target_term="حسابات", approved=False, client="Acme", domain="finance"
    )
    # Dismissal with a reason works and is bound to the fingerprint.
    dismissed = client.post(
        "/api/segments/%d/qa/dismiss" % seg1["id"],
        json={
            "rule_id": "term_missing",
            "fingerprint": missing["fingerprint"],
            "reason": "Will be handled by the term owner.",
        },
    )
    assert dismissed.status_code == 200, dismissed.text
    seg1 = dismissed.json()["segment"]
    assert open_issues(seg1) == []
    assert issue_for(seg1, "term_missing")["dismissed"] is True

    # Approval is blocked while an open error remains (seg2 has forbidden term).
    blocked = client.post(
        "/api/segments/%d/approve" % segs[2]["id"],
        json={"base_version": segs[2]["current_version_no"]},
    )
    assert blocked.status_code == 409 and blocked.json()["code"] == "qa_errors"

    # Removing the "new" term clears the term_missing issue on seg2.
    assert client.delete("/api/terms/%d" % missing_term["id"]).status_code == 200
    seg2 = get_segment(client, segs[2]["id"])
    assert [i["rule_id"] for i in open_issues(seg2)] == ["term_forbidden"]

    # Fix seg2; the forbidden term clears and approval succeeds.
    edit_ok(client, seg2, text_tokens("افتح حسابًا جديدًا."))
    seg2 = get_segment(client, segs[2]["id"])
    assert open_issues(seg2) == []
    approved = client.post(
        "/api/segments/%d/approve" % seg2["id"], json={"base_version": seg2["current_version_no"]}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["segment"]["status"] == "approved"


def test_approval_adds_unit_to_tm_and_index(make_client):
    client, app, home = make_client()
    project = make_project(client, "Banking", client="Acme", domain="finance")
    pid = project["id"]
    doc = import_ok(
        client,
        pid,
        simple_xliff(
            [
                ("1", "Save changes.", "احفظ التغييرات."),
                ("2", "Close the account.", "أغلقه الآن."),
            ]
        ),
        "bank.xliff",
    )
    listing = list_segments(client, doc["id"], page_size=100, include_tokens="true")
    segs = {item["ordinal"]: get_segment(client, item["id"]) for item in listing["items"]}
    create_term(client, source_term="account", target_term="الحساب", client="Acme", domain="finance")

    # Segment 1 is clean; approve it → TM unit created in the same transaction.
    assert open_issues(segs[1]) == []
    r = client.post(
        "/api/segments/%d/approve" % segs[1]["id"], json={"base_version": segs[1]["current_version_no"]}
    )
    assert r.status_code == 200, r.text
    units = client.get("/api/tm/units").json()
    assert units["total"] == 1
    unit = units["items"][0]
    assert unit["source_text"] == "Save changes."
    assert unit["target_text"] == "احفظ التغييرات."
    assert unit["approved"] is True and unit["origin"] == "approval"
    assert unit["project_id"] == pid and unit["client"] == "Acme" and unit["domain"] == "finance"

    # Index was updated incrementally without a full rebuild.
    index = client.get("/api/retrieval/index").json()["index"]
    assert index["db_counts"] == {"tm_units": 1, "style_sections": 0}
    assert index["index"]["item_counts"] == {"tm": 1, "style_sections": 0}
    assert index["needs_rebuild"] is False

    # Re-approving after an edit+re-approve does not duplicate the unit; the
    # existing pair is updated when the text changes.
    seg1 = get_segment(client, segs[1]["id"])
    edit_ok(client, seg1, text_tokens("احفظ كل التغييرات."))
    approved2 = client.post(
        "/api/segments/%d/approve" % seg1["id"], json={"base_version": 2}
    )
    assert approved2.status_code == 200, approved2.text
    # Segment 2 initially misses the approved "account" term → approval blocked.
    seg2 = get_segment(client, segs[2]["id"])
    assert "term_missing" in [i["rule_id"] for i in open_issues(seg2)]
    blocked = client.post("/api/segments/%d/approve" % seg2["id"], json={})
    assert blocked.status_code == 409 and blocked.json()["code"] == "qa_errors"
    fixed = edit_ok(client, seg2, text_tokens("أغلق الحساب."))
    assert open_issues(fixed) == []
    ok = client.post("/api/segments/%d/approve" % fixed["id"], json={})
    assert ok.status_code == 200, ok.text
    units = client.get("/api/tm/units").json()
    assert units["total"] == 3
    assert {u["origin"] for u in units["items"]} == {"approval"}

    # Lookup from another project still finds the shared-scope behaviour:
    # these units are project-scoped, so another project must not see them.
    other_pid = make_project(client, "Elsewhere")["id"]
    lookup = client.post(
        "/api/tm/lookup",
        json={"source_text": "Close the account.", "project_id": other_pid},
    ).json()
    assert lookup["exact"] == []
    own = client.post(
        "/api/tm/lookup",
        json={"source_text": "Close the account.", "project_id": pid},
    ).json()
    assert [u["target_text"] for u in own["exact"]] == ["أغلق الحساب."]


def test_qa_rules_engine_term_matching_variants():
    """Direct engine checks for Arabic variants and English inflection."""
    from trags.qa.engine import QaSegment, run_qa

    def seg(source, target):
        return QaSegment(
            db_id=1,
            ordinal=1,
            unit_id="u1",
            segment_id="s1",
            segment_key="k1",
            editable=True,
            locked=False,
            status="pre_translated",
            source_locale="en",
            target_locale="ar",
            source_tokens=[],
            target_tokens=[],
            source_text=source,
            target_text=target,
        )

    entries = [
        {
            "id": 1,
            "source_locale": "en",
            "target_locale": "ar",
            "source_term": "invoice",
            "target_term": "فاتورة",
            "approved": True,
            "forbidden": False,
            "case_sensitive": False,
        },
        {
            "id": 2,
            "source_locale": "en",
            "target_locale": "ar",
            "source_term": "delete",
            "target_term": "امسح",
            "approved": True,
            "forbidden": False,
            "case_sensitive": False,
        },
        {
            "id": 3,
            "source_locale": "en",
            "target_locale": "ar",
            "source_term": "",
            "target_term": "الغاء",
            "approved": True,
            "forbidden": True,
            "case_sensitive": False,
        },
    ]
    # Inflected source ("Invoices", "deleted") + Arabic variants ("الفاتورة", "امسحها").
    ok = run_qa(
        [seg("Invoices were deleted.", "تم حذف الفاتورة القديمة وامسحها.")],
        term_entries=entries,
        project_source_locale="en",
        project_target_locale="ar",
    )
    rules = {i.rule_id for i in ok.issues}
    assert "term_missing" not in rules and "term_forbidden" not in rules

    missing = run_qa(
        [seg("Invoices were deleted.", "تم حذفها.")],
        term_entries=entries,
        project_source_locale="en",
        project_target_locale="ar",
    )
    missing_issue = [i for i in missing.issues if i.rule_id == "term_missing"]
    assert missing_issue and missing_issue[0].details["count"] == 2
    assert {m["source_term"] for m in missing_issue[0].details["missing"]} == {"invoice", "delete"}

    # Forbidden variant with definite article + suffix: "بالغاء" contains "الغاء".
    forbidden = run_qa(
        [seg("Please proceed.", "تم بالغاء العملية.")],
        term_entries=entries,
        project_source_locale="en",
        project_target_locale="ar",
    )
    fb = [i for i in forbidden.issues if i.rule_id == "term_forbidden"]
    assert fb and fb[0].details["count"] == 1

    # Wrong language pair is ignored.
    fr_entries = [dict(entries[0], target_locale="fr")]
    ignored = run_qa(
        [seg("Invoices were deleted.", "تم حذفها.")],
        term_entries=fr_entries,
        project_source_locale="en",
        project_target_locale="ar",
    )
    assert [i for i in ignored.issues if i.rule_id == "term_missing"] == []
    # Empty target is reported by empty_target only (no duplicate term errors).
    empty = run_qa(
        [seg("Invoices were deleted.", "")],
        term_entries=entries,
        project_source_locale="en",
        project_target_locale="ar",
    )
    assert [i.rule_id for i in empty.issues if i.rule_id.startswith("term_")] == []
