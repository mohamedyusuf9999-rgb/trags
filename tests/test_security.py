"""Localhost guard, static serving/CSP, sanitized errors and logging hygiene."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import fixtures_data as fx
from helpers import (
    create_project,
    edit_ok,
    get_segment,
    import_ok,
    issue_for,
    list_segments,
    text_tokens,
)
from trags.main import _FRONTEND_CSP, create_app
from trags.services import qa_service

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "app" / "frontend" / "dist"


def server_logs(captured_logs) -> str:
    """Only records emitted by the T.R.A.G.S server (not the test HTTP client)."""
    parts = []
    for record in captured_logs.records:
        if record.name.startswith("trags."):
            try:
                parts.append("%s: %s" % (record.name, record.getMessage()))
            except Exception:
                parts.append("%s: %r" % (record.name, record.msg))
    return "\n".join(parts)


def access_logs(captured_logs):
    return [
        record.getMessage()
        for record in captured_logs.records
        if record.name == "trags.access"
    ]


def assert_error_shape(payload, code, status):
    assert set(payload) == {"code", "message"}, payload
    assert payload["code"] == code and payload["message"]
    assert status >= 400


# ---------------------------------------------------------------------------
# Host header allowlist


BAD_HOSTS = [
    "evil.example",
    "evil.example:8765",
    "localhost.evil.example",
    "127.0.0.1.evil.example",
    "127.0.0.1.nip.io",
    "evil-localhost",
    "localhost:8765.evil",
    "localhost:abc",
    "localhost:",
    "192.168.1.50",
    "192.168.1.50:8765",
    "0.0.0.0:8765",
    "[::2]",
    "[::1]evil",
    "[::1]:x",
    "[::1]:8765:1",
    "localhost@evil.example",
]


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_bad_host_headers_are_rejected_everywhere(make_client, captured_logs, host):
    client, app, home = make_client("hosts")
    for method, path, kwargs in [
        ("get", "/", {}),
        ("get", "/api/health", {}),
        ("get", "/api/projects", {}),
        ("post", "/api/projects", {"json": {"name": "Should Not Exist"}}),
        ("post", "/api/projects/1/documents", {"files": {"file": ("a.xliff", fx.RICH_XLIFF12)}}),
        ("get", "/api/projects/1/segments", {}),
    ]:
        response = getattr(client, method)(path, headers={"host": host}, **kwargs)
        assert response.status_code == 400, (method, path, response.text)
        assert response.json() == {
            "code": "invalid_host",
            "message": "T.R.A.G.S only accepts localhost requests.",
        }
        assert response.headers["content-type"] == "application/json"
    # Rejected requests never reached the app: no projects or documents created.
    assert access_logs(captured_logs) == []
    assert len(client.get("/api/projects").json()["items"]) == 1


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost:8765",
        "LOCALHOST:8765",
        "127.0.0.1",
        "127.0.0.1:8765",
        "[::1]",
        "[::1]:8765",
        "::1",
        "testserver",
    ],
)
def test_allowed_loopback_hosts_are_accepted(make_client, host):
    client, app, home = make_client("loopback")
    response = client.get("/api/health", headers={"host": host})
    assert response.status_code == 200, (host, response.text)
    assert response.json()["status"] == "ok"


def test_custom_allowed_hosts_replace_the_default_list(make_client):
    client, app, home = make_client("custom", allowed_hosts={"my-trags.local"})
    allowed = client.get("/api/health", headers={"host": "my-trags.local:8765"})
    assert allowed.status_code == 200, allowed.text
    assert app.state.allowed_hosts == {"my-trags.local"}
    for host in ("localhost", "127.0.0.1", "testserver"):
        blocked = client.get("/api/health", headers={"host": host})
        assert blocked.status_code == 400, (host, blocked.text)
        assert blocked.json()["code"] == "invalid_host"


# ---------------------------------------------------------------------------
# Frontend static serving, CSP and traversal protection


def _index_asset_paths(index_html: str):
    scripts = re.findall(r'<script[^>]*\bsrc="(/assets/[^"]+)"', index_html)
    styles = re.findall(r'<link[^>]*\bhref="(/assets/[^"]+)"', index_html)
    return scripts, styles


def test_frontend_index_assets_and_spa_routes_carry_security_headers(make_client):
    client, app, home = make_client("frontend")
    dist = app.state.paths.frontend_dist
    assert dist == DIST and (dist / "index.html").is_file()
    index_bytes = (dist / "index.html").read_bytes()

    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-security-policy"] == _FRONTEND_CSP
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert response.content == index_bytes
    # The policy blocks inline scripts, plugins, framing and foreign origins.
    csp = _FRONTEND_CSP
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "connect-src 'self'",
        "img-src 'self' data:",
        "font-src 'self'",
    ):
        assert directive in csp
    assert "'unsafe-eval'" not in csp
    assert "script-src 'self' 'unsafe-inline'" not in csp
    assert "http://" not in csp and "https://" not in csp

    scripts, styles = _index_asset_paths(response.text)
    assert len(scripts) >= 1 and len(styles) >= 1
    for asset in scripts + styles:
        fetched = client.get(asset)
        assert fetched.status_code == 200, (asset, fetched.text[:100])
        assert fetched.headers["x-content-type-options"] == "nosniff"
        assert fetched.headers["x-frame-options"] == "DENY"
        assert len(fetched.content) > 500
        assert fetched.content != index_bytes
        if asset in scripts:
            assert "javascript" in fetched.headers["content-type"]
        else:
            assert fetched.headers["content-type"].startswith("text/css")

    # Direct index access and deep SPA links get the same document and CSP.
    for path in ("/index.html", "/projects/1", "/documents/2", "/documents/2?tab=qa", "/review/deep/link"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"] == "text/html; charset=utf-8"
        assert r.headers["content-security-policy"] == _FRONTEND_CSP, path
        assert r.headers["cache-control"] == "no-cache"
        assert r.content == index_bytes, path

    # API responses are never cached and carry the same browser hardening.
    api = client.get("/api/health")
    assert api.status_code == 200
    assert api.headers["cache-control"] == "no-store"
    assert api.headers["x-content-type-options"] == "nosniff"
    assert api.headers["x-frame-options"] == "DENY"
    assert api.headers["referrer-policy"] == "no-referrer"


TRAVERSAL_PATHS = [
    "/assets/%2e%2e/%2e%2e/%2e%2e/README.md",
    "/%2e%2e/%2e%2e/%2e%2e/Windows/win.ini",
    "/%2e%2e/%2e%2e/app/backend/trags/config.py",
    "/..%2f..%2fapp%2fbackend%2ftrags%2fconfig.py",
    "/assets/..%5c..%5c..%5capp%5cbackend%5ctrags%5cmain.py",
    "/%2e%2e%5c%2e%2e%5cpyproject.toml",
    "/%2e%2e/%2e%2e/README.md",
    "/C:%5cWindows%5cwin.ini",
    "/assets/%00.js",
    "/%00",
    "/NUL",
    "/CON",
    "/aux.js",
]


@pytest.mark.parametrize("path", TRAVERSAL_PATHS)
def test_static_handler_never_serves_files_outside_dist(make_client, path):
    client, app, home = make_client("traversal")
    index_bytes = (app.state.paths.frontend_dist / "index.html").read_bytes()
    response = client.get(path)
    assert response.status_code in (200, 404), (path, response.status_code, response.text[:120])
    if response.status_code == 200:
        # Fallback to the SPA shell only; never a file outside dist/.
        assert response.content == index_bytes, path
        assert response.headers["content-type"] == "text/html; charset=utf-8"
        assert response.headers["content-security-policy"] == _FRONTEND_CSP
    else:
        assert response.json()["code"] == "not_found"
    body = response.text
    for marker in (
        "setuptools",
        "DEFAULT_QA_THRESHOLDS",
        "def create_app",
        "_LOOPBACK_HOSTS",
        "[fonts]",
        "[project]",
        "trags-plan",
    ):
        assert marker not in body, (path, marker)


def test_static_handler_does_not_touch_app_data_or_source(make_client, captured_logs):
    client, app, home = make_client("traversal2")
    # Even if a file exists next to the SPA data root, it is never served.
    stray = home / "secret.txt"
    stray.write_text("STRAY-FILE-MARKER", encoding="utf-8")
    for path in ("/secret.txt", "/data/trags.db", "/data/blobs/"):
        r = client.get(path)
        assert r.status_code == 200 and "STRAY-FILE-MARKER" not in r.text
        assert r.headers["content-security-policy"] == _FRONTEND_CSP


def test_docs_redoc_and_openapi_are_not_exposed(make_client):
    client, app, home = make_client("docs")
    index_bytes = (app.state.paths.frontend_dist / "index.html").read_bytes()
    assert app.docs_url is None and app.redoc_url is None and app.openapi_url is None
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = client.get(path)
        # Falls through to the SPA shell, not an API documentation page/schema.
        assert r.status_code == 200, path
        assert r.headers["content-type"] == "text/html; charset=utf-8"
        assert r.content == index_bytes
        assert r.headers["content-security-policy"] == _FRONTEND_CSP
        lowered = r.text.lower()
        assert "swagger" not in lowered and "redoc" not in lowered and "openapi" not in lowered
    api_schema = client.get("/api/openapi.json")
    assert api_schema.status_code == 404
    assert api_schema.json() == {"code": "not_found", "message": "API endpoint not found."}


def test_custom_home_uses_repo_frontend_and_missing_build_falls_back(make_client):
    client, app, home = make_client("custom-home")
    assert app.state.paths.root == home.resolve()
    assert not (home / "app" / "frontend" / "dist").exists()
    assert app.state.paths.frontend_dist == DIST
    page = client.get("/")
    assert page.status_code == 200 and '<div id="root"></div>' in page.text
    assert page.headers["content-security-policy"] == _FRONTEND_CSP

    # Simulate a checkout where the frontend has not been built yet.
    app.state.paths = SimpleNamespace(frontend_dist=home / "missing-dist")
    fallback = client.get("/")
    assert fallback.status_code == 200
    assert fallback.headers["content-type"] == "text/html; charset=utf-8"
    assert "T.R.A.G.S" in fallback.text and "frontend has not been built yet" in fallback.text
    assert "/api/health" in fallback.text
    assert "npm run build" in fallback.text
    assert client.get("/index.html").text == fallback.text
    missing = client.get("/some/spa/route")
    assert missing.status_code == 404
    assert missing.json() == {"code": "not_found", "message": "File not found"}


# ---------------------------------------------------------------------------
# Unknown routes, wrong methods, huge / unknown ids


def test_unknown_api_routes_return_json_404(make_client):
    client, app, home = make_client("api404")
    for path in (
        "/api",
        "/api/",
        "/api/unknown",
        "/api/health/extra",
        "/api/projects/1/unknown",
        "/api/documents/1/whatever",
        "/api/segments/1/foo",
        "/api/exports/1/unknown",
        "/api/reports/1/unknown",
        "/api/openapi.json",
    ):
        r = client.get(path)
        assert r.status_code == 404, (path, r.status_code, r.text[:120])
        assert r.headers["content-type"] == "application/json"
        assert r.headers["cache-control"] == "no-store"
        assert r.json() == {"code": "not_found", "message": "API endpoint not found."}


def test_wrong_methods_and_unknown_resources_return_safe_json(make_client):
    client, app, home = make_client("methods")
    for method, path in (
        ("post", "/api/unknown"),
        ("put", "/api/unknown"),
        ("delete", "/api/unknown"),
        ("delete", "/api/projects"),
        ("put", "/api/projects"),
        ("patch", "/api/health"),
        ("post", "/api/health"),
    ):
        r = getattr(client, method)(path)
        assert r.status_code == 405, (method, path, r.status_code, r.text)
        assert r.headers["content-type"] == "application/json"
        assert r.json() == {"code": "http_error", "message": "Method Not Allowed"}

    for path, message in (
        ("/api/projects/424242", "Project not found"),
        ("/api/documents/424242", "Document not found"),
        ("/api/segments/424242", "Segment not found"),
        ("/api/exports/424242/download", "Export not found"),
        ("/api/reports/424242/download", "Report not found"),
    ):
        r = client.get(path)
        assert r.status_code == 404, (path, r.text)
        assert r.json() == {"code": "not_found", "message": message}

    # Ids outside SQLite's 64-bit integer range are simply not found (no 500).
    for prefix, message in (
        ("/api/projects/", "Project not found"),
        ("/api/documents/", "Document not found"),
        ("/api/segments/", "Segment not found"),
        ("/api/exports/", "Export not found"),
        ("/api/reports/", "Report not found"),
    ):
        huge = prefix + "9" * 29 + ("/download" if "exports" in prefix or "reports" in prefix else "")
        r = client.get(huge)
        assert r.status_code == 404, (huge, r.status_code, r.text)
        assert r.json() == {"code": "not_found", "message": message}
    for prefix, message in (
        ("/api/projects/", "Project not found"),
        ("/api/documents/", "Document not found"),
        ("/api/segments/", "Segment not found"),
    ):
        for value in ("0", "-1"):
            r = client.get(prefix + value)
            assert r.status_code == 404, (prefix + value, r.text)
            assert r.json() == {"code": "not_found", "message": message}
    # Mutating routes with out-of-range ids behave the same way.
    r = client.put(
        "/api/segments/" + "9" * 29,
        json={"base_version": 1, "target_tokens": [{"kind": "text", "text": "x"}]},
    )
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    r = client.post("/api/segments/" + "9" * 29 + "/approve")
    assert r.status_code == 404 and r.json()["code"] == "not_found"


# ---------------------------------------------------------------------------
# Sanitized validation / error handlers


def test_validation_errors_are_sanitized_and_never_echo_input(make_client, captured_logs):
    client, app, home = make_client("validation")
    pid = create_project(client, "Validation")["id"]
    markers = [
        "PRIVATE-PATH-MARKER-987",
        "PRIVATE-QUERY-MARKER-111",
        "PRIVATE-BODY-MARKER-222",
        "PRIVATE-BODY-MARKER-333",
        "PRIVATE-PATH-MARKER-334",
        "PRIVATE-VALUE-MARKER-444",
        "PRIVATE-FILE-MARKER-555",
    ]

    def check_sanitized(response, expected_loc_prefix):
        assert response.status_code == 422, response.text
        payload = response.json()
        assert set(payload) == {"code", "message", "errors"}, payload
        assert payload["code"] == "validation_error"
        assert payload["message"] == "Invalid request."
        assert isinstance(payload["errors"], list) and payload["errors"]
        for err in payload["errors"]:
            assert set(err) == {"loc", "msg", "type"}, err
            assert isinstance(err["loc"], list) and all(isinstance(p, str) for p in err["loc"])
            assert isinstance(err["msg"], str) and isinstance(err["type"], str)
        assert payload["errors"][0]["loc"][0] == expected_loc_prefix
        for marker in markers:
            assert marker not in response.text, (marker, response.text)

    # Path parameters.
    check_sanitized(client.get("/api/projects/PRIVATE-PATH-MARKER-987"), "path")
    check_sanitized(client.patch("/api/projects/PRIVATE-PATH-MARKER-334", json={"name": "ok"}), "path")
    check_sanitized(client.get("/api/segments/PRIVATE-PATH-MARKER-987"), "path")

    # Query parameters (FastAPI's own bool/int parsing errors).
    check_sanitized(
        client.get("/api/documents/1/segments", params={"page": "PRIVATE-QUERY-MARKER-111"}), "query"
    )
    check_sanitized(
        client.get("/api/documents/1/segments", params={"include_tokens": "PRIVATE-QUERY-MARKER-111"}),
        "query",
    )
    check_sanitized(
        client.get("/api/documents/1/audit", params={"page_size": "PRIVATE-QUERY-MARKER-111"}), "query"
    )

    # Malformed JSON bodies, raw and via httpx json= (non-serialisable marker).
    malformed = client.post(
        "/api/projects",
        content=b'{"name": "PRIVATE-BODY-MARKER-222", ',
        headers={"Content-Type": "application/json"},
    )
    check_sanitized(malformed, "body")
    missing = client.post("/api/projects/%d/documents" % pid, data={})
    check_sanitized(missing, "body")
    assert missing.json()["errors"][0]["loc"] == ["body", "file"]
    bad_edit = client.put(
        "/api/segments/1",
        content=b'{"base_version": 1, "target_tokens": [{"kind": "text", "text": "PRIVATE-BODY-MARKER-333"}]',
        headers={"Content-Type": "application/json"},
    )
    check_sanitized(bad_edit, "body")
    bad_report = client.post(
        "/api/documents/1/reports",
        content=b'{"kind": "html", ',
        headers={"Content-Type": "application/json"},
    )
    check_sanitized(bad_report, "body")

    # Service-level validation produces a short message with no echoed values.
    svc = client.post(
        "/api/projects",
        json={"name": 123, "source_locale": {"nested": "PRIVATE-VALUE-MARKER-444"}},
    )
    assert svc.status_code == 422
    assert_error_shape(svc.json(), "validation_error", svc.status_code)
    for marker in markers:
        assert marker not in svc.text
    assert "PRIVATE-VALUE-MARKER-444" not in svc.text

    # None of the rejected request bodies/query values reached the server logs.
    written = server_logs(captured_logs)
    for marker in (
        "PRIVATE-QUERY-MARKER-111",
        "PRIVATE-BODY-MARKER-222",
        "PRIVATE-BODY-MARKER-333",
        "PRIVATE-VALUE-MARKER-444",
        "PRIVATE-FILE-MARKER-555",
    ):
        assert marker not in written, marker
    # Bodies are not logged; only sanitized route paths can appear in access logs.
    assert "POST /api/projects -> 422" in written


def test_unhandled_exceptions_return_generic_json_and_log_only_type_and_path(
    tmp_path, captured_logs, monkeypatch
):
    marker = "PRIVATE-EXC-MARKER-555"
    home = tmp_path / "errors-home"
    app = create_app(home=home)
    with TestClient(app, base_url="http://localhost", raise_server_exceptions=False) as client:
        pid = create_project(client, "Errors")["id"]
        doc = import_ok(client, pid, fx.RICH_XLIFF12, "rich.xliff")
        did = doc["id"]

        def boom(*args, **kwargs):
            raise RuntimeError("database failure containing " + marker)

        monkeypatch.setattr(qa_service, "list_segments", boom)
        r = client.get("/api/documents/%d/segments" % did, params={"search": "QUERY-" + marker})
        assert r.status_code == 500
        assert r.headers["content-type"] == "application/json"
        payload = r.json()
        assert payload == {
            "code": "internal_error",
            "message": "Unexpected server error. No document text was logged.",
        }
        assert marker not in r.text and "RuntimeError" not in r.text and "Traceback" not in r.text

    written = server_logs(captured_logs)
    assert "unhandled error type=RuntimeError path=/api/documents/%d/segments" % did in written
    assert marker not in written
    assert "database failure" not in written
    assert "Traceback" not in written
    assert "QUERY-" + marker not in written


# ---------------------------------------------------------------------------
# Logging and audit hygiene with private-looking content


def test_logs_and_audit_never_contain_client_text_or_secrets(make_client, captured_logs):
    client, app, home = make_client("privacy")
    pid = create_project(client, "PROJECT-NAME-MARKER-111")["id"]
    data = fx.make_xliff12(
        '      <trans-unit id="m1"><source>SOURCE-TEXT-MARKER-333.</source>'
        "<target>TARGET-TEXT-MARKER-444.</target></trans-unit>\n"
        '      <trans-unit id="m2"><source>Empty unit.</source></trans-unit>'
    )
    doc = import_ok(client, pid, data, "CLIENT-FILENAME-MARKER-222.xliff")
    did = doc["id"]
    listing = list_segments(client, did, page_size=200, include_tokens="true")
    item1 = next(i for i in listing["items"] if i["unit_id"] == "m1")
    item2 = next(i for i in listing["items"] if i["unit_id"] == "m2")
    seg1 = get_segment(client, item1["id"])
    seg2 = get_segment(client, item2["id"])

    # Edit with private marker text; dismiss with a private rationale.
    edit_ok(client, seg1, text_tokens("نص TARGET-TEXT-MARKER-444 محدث."))
    issue = issue_for(seg2, "empty_target")
    reason = "REASON-MARKER-555 private reviewer rationale"
    dismissed = client.post(
        "/api/segments/%d/qa/dismiss" % seg2["id"],
        json={"rule_id": "empty_target", "fingerprint": issue["fingerprint"], "reason": reason},
    )
    assert dismissed.status_code == 200, dismissed.text

    # Search query (lives in the query string, must not be logged).
    client.get("/api/documents/%d/segments" % did, params={"search": "SEARCH-QUERY-MARKER-666"})
    # Export and all three reports.
    export = client.post("/api/documents/%d/exports" % did).json()["export"]
    assert client.get(export["download_url"]).status_code == 200
    for kind in ("html", "xlsx", "csv"):
        report = client.post("/api/documents/%d/reports" % did, json={"kind": kind}).json()["report"]
        assert client.get(report["download_url"]).status_code == 200
        assert client.get(report["download_url"]).status_code == 200
    # Project rename marker.
    renamed = client.patch(
        "/api/projects/%d" % pid,
        json={"name": "RENAMED-PROJECT-MARKER-777", "offline_locked": True},
    )
    assert renamed.status_code == 200
    audit = client.get("/api/documents/%d/audit" % did, params={"page_size": 200}).json()

    markers = [
        "PROJECT-NAME-MARKER-111",
        "RENAMED-PROJECT-MARKER-777",
        "CLIENT-FILENAME-MARKER-222",
        "SOURCE-TEXT-MARKER-333",
        "TARGET-TEXT-MARKER-444",
        "REASON-MARKER-555",
        "SEARCH-QUERY-MARKER-666",
        "private reviewer rationale",
        "SOURCE-TEXT",
        "TARGET-TEXT",
        "Empty unit",
    ]
    written = server_logs(captured_logs)
    assert written  # logs were produced and are being inspected
    assert "trags.access:" in written
    for marker in markers:
        assert marker not in written, marker
    # No Arabic source/target text anywhere in the logs.
    assert not re.search(r"[\u0600-\u06FF]", written)
    # Access log records only method, path, status and timing.
    access = access_logs(captured_logs)
    assert access, "access logs missing"
    for line in access:
        assert re.match(r"^[A-Z]+ \S+ -> \d{3} \(\d+(\.\d+)? ms\)$", line), line
        assert "?" not in line and "=" not in line
    assert any(line.startswith("GET /api/documents/%d/segments -> 200 " % did) for line in access)
    assert any(line.startswith("POST /api/segments/%d/qa/dismiss -> 200 " % seg2["id"]) for line in access)

    # Audit entries coming back over the API contain IDs/counts/hashes only.
    serialized_audit = json.dumps(audit, ensure_ascii=False)
    for marker in markers:
        assert marker not in serialized_audit, marker
    assert not re.search(r"[\u0600-\u06FF]", serialized_audit)
    actions = [item["action"] for item in audit["items"]]
    assert "qa.dismiss" in actions and "document.export" in actions and "report.create" in actions
    for item in audit["items"]:
        assert set(item) == {
            "id", "action", "project_id", "document_id", "segment_id", "actor", "details", "created_at"
        }
        # Details are small structured scalars (ids, counts, hashes, labels).
        encoded = json.dumps(item["details"], ensure_ascii=False)
        assert len(encoded) < 400, (item["action"], encoded)

    # Also confirm nothing sensitive landed in the SQLite audit table beyond
    # what the API already shows (audit serializer adds nothing).
    assert "CLIENT-FILENAME-MARKER-222" not in serialized_audit
    assert "REASON-MARKER-555" not in serialized_audit


def test_import_error_responses_do_not_echo_private_text(make_client, captured_logs):
    client, app, home = make_client("importerr")
    pid = create_project(client, "Imports")["id"]
    marker = "PRIVATE-XLIFF-TEXT-MARKER-999"
    bad_docs = [
        b'<?xml version="1.0" encoding="UTF-8"?><xliff version="1.2"><file><body><trans-unit id="1"><source>'
        + marker.encode("ascii")
        + b"</source></trans-unit>",
        b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xliff [<!ENTITY x SYSTEM "file:///etc/hosts">]>'
        b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"><file><body>'
        b'<trans-unit id="1"><source>&x;</source><note>' + marker.encode("ascii") + b"</note></trans-unit></body></file></xliff>",
    ]
    for index, data in enumerate(bad_docs):
        r = client.post(
            "/api/projects/%d/documents" % pid,
            files={"file": ("bad%d.xliff" % index, data, "application/xliff+xml")},
        )
        assert r.status_code == 400, r.text
        assert marker not in r.text
        assert set(r.json()) == {"code", "message"}
    written = server_logs(captured_logs)
    assert marker not in written
    assert not re.search(r"[\u0600-\u06FF]", written)
