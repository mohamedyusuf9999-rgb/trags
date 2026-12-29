"""Phase 3 backend: style/reference docs, embeddings, index and hybrid retrieval."""

from __future__ import annotations

import json

import pytest

from helpers import edit_ok, find_segment, get_segment, import_ok, list_segments, text_tokens
from test_tm_term_base import audit_rows, create_term, create_tm, db_session, make_project, simple_xliff
from trags.db import EmbeddingVector, IndexState, RetrievalRecord
from trags.rag import index as rag_index
from trags.rag.embeddings import (
    BgeM3EmbeddingProvider,
    EmbeddingUnavailable,
    HashingEmbeddingProvider,
    bge_availability,
    resolve_provider,
)
from trags.rag.splitter import split_sections


# ---------------------------------------------------------------------------
# Embedding providers


def test_hashing_provider_is_deterministic_and_normalized():
    p1 = HashingEmbeddingProvider()
    p2 = HashingEmbeddingProvider()
    assert p1.model_id == "trags-hash-v1" and p1.dim == 256 and p1.name == "hash"
    assert p1.info()["detail"]["offline"] is True
    a = p1.embed("Please save the document.")
    b = p2.embed("Please save the document.")
    assert a == b and len(a) == 256
    norm = sum(x * x for x in a) ** 0.5
    assert abs(norm - 1.0) < 1e-3
    # Arabic definite article form shares signal with the bare stem.
    c = p1.embed("احفظ المستند")
    d = p1.embed("احفظ مستند")
    dot = sum(x * y for x, y in zip(c, d))
    assert dot > 0.3
    # Empty input gives the zero vector (no crash).
    assert p1.embed("") == [0.0] * 256


def test_provider_resolution_and_bge_limitations(tmp_path, monkeypatch):
    # auto falls back to the deterministic hash provider when BGE-M3 is absent.
    monkeypatch.setattr("trags.rag.embeddings.bge_availability", lambda path: {
        "model_path": str(path), "path_exists": False, "runtime_installed": False,
        "available": False, "reason": "model directory not found locally",
    })
    auto = resolve_provider({"embedding_provider": "auto", "embedding_model_path": str(tmp_path / "nope")})
    assert isinstance(auto, HashingEmbeddingProvider)
    explicit_hash = resolve_provider({"embedding_provider": "hash"})
    assert isinstance(explicit_hash, HashingEmbeddingProvider)
    with pytest.raises(EmbeddingUnavailable) as exc:
        resolve_provider({"embedding_provider": "bge-m3", "embedding_model_path": str(tmp_path / "nope")})
    assert "nothing was downloaded" in str(exc.value).lower() or "not found" in str(exc.value).lower()
    with pytest.raises(EmbeddingUnavailable):
        resolve_provider({"embedding_provider": "weird"})

    # BGE-M3 never downloads: missing directory or missing runtime is reported.
    info = bge_availability(str(tmp_path / "missing"))
    assert info["available"] is False and info["path_exists"] is False
    empty_dir = tmp_path / "bge"
    empty_dir.mkdir()
    info2 = bge_availability(str(empty_dir))
    assert info2["path_exists"] is True
    if not info2["runtime_installed"]:
        assert info2["available"] is False and "runtime" in info2["reason"]
        with pytest.raises(EmbeddingUnavailable):
            BgeM3EmbeddingProvider(str(empty_dir))


# ---------------------------------------------------------------------------
# Style / reference documents and the splitter


def test_splitter_short_whole_and_long_headings_and_paragraphs():
    short = "Use a friendly tone.\nKeep sentences short."
    sections = split_sections(short, title="Short guide", whole_max_chars=1200)
    assert len(sections) == 1
    assert sections[0]["heading"] == "Short guide"
    assert sections[0]["content"] == short and sections[0]["char_count"] == len(short)
    assert split_sections("   \n  ") == []

    # Even with many headings, a short document stays whole.
    tiny = "# One\nA\n# Two\nB"
    assert len(split_sections(tiny, whole_max_chars=1200)) == 1
    # Lowering the limit forces heading-based splitting.
    split = split_sections(tiny, whole_max_chars=5)
    assert [s["heading"] for s in split] == ["One", "Two"]
    assert split[0]["content"] == "# One\nA" and split[1]["content"] == "# Two\nB"

    md = "Intro line.\n\n# Tone\nUse warm tone. " + ("word " * 40) + "\n\n## Terms\nUse the glossary. " + ("more " * 40)
    split_md = split_sections(md, title="Guide", whole_max_chars=100)
    headings = [s["heading"] for s in split_md]
    assert headings == ["Guide", "Tone", "Terms"]  # preamble uses doc title
    assert split_md[1]["content"].startswith("# Tone")
    assert split_md[2]["content"].startswith("## Terms")
    assert all(s["char_count"] == len(s["content"]) for s in split_md)

    # Plain text without headings falls back to paragraph chunks.
    paras = "\n\n".join("Paragraph %d: %s" % (i, "text " * 60) for i in range(4))
    chunks = split_sections(paras, title="Ref", whole_max_chars=50)
    assert len(chunks) >= 2
    assert all(s["char_count"] <= 1200 for s in chunks)
    assert chunks[0]["heading"].startswith("Ref — section 1")
    # An over-long single paragraph is hard-split.
    long_one = "Sentence one is here. " * 100
    hard = split_sections(long_one, title="Long", whole_max_chars=50)
    assert len(hard) >= 2 and all(len(s["content"]) <= 1200 for s in hard)


def test_style_document_create_list_get_delete_and_validation(make_client):
    client, app, home = make_client()
    pid = make_project(client, "Legal", client="Acme", domain="legal")["id"]
    short = "# Tone\nUse a warm, formal tone. Keep the approved terms."
    r = client.post(
        "/api/style-documents",
        data={"title": "Short style guide", "kind": "style", "project_id": str(pid), "client": "Acme", "domain": "legal", "content": short},
    )
    assert r.status_code == 201, r.text
    doc = r.json()["document"]
    assert doc["title"] == "Short style guide" and doc["kind"] == "style"
    assert doc["project_id"] == pid and doc["client"] == "Acme" and doc["domain"] == "legal"
    assert doc["section_count"] == 1 and doc["char_count"] == len(short)
    assert doc["sections"][0]["content"] == short
    assert doc["sections"][0]["ordinal"] == 1
    assert doc["filename"] == ""

    # Multipart upload of a long markdown reference document.
    long_md = (
        "# Overview\n" + ("General reference material about translation workflow. " * 10) + "\n\n"
        "# Billing\nUse the term invoice for فاتورة consistently. " + ("Billing details. " * 20) + "\n\n"
        "# Shipping\nShipping section. " + ("Shipping details. " * 20)
    )
    up = client.post(
        "/api/style-documents",
        files={"file": ("handbook.md", long_md.encode("utf-8"), "text/markdown")},
        data={"kind": "reference", "title": "Reference handbook", "client": "Acme"},
    )
    assert up.status_code == 201, up.text
    ref = up.json()["document"]
    assert ref["kind"] == "reference" and ref["filename"] == "handbook.md"
    assert ref["section_count"] >= 3 and ref["title"] == "Reference handbook"
    assert [s["heading"] for s in ref["sections"]][:3] == ["Overview", "Billing", "Shipping"]

    # Title derived from the filename when omitted; UTF-8 BOM accepted.
    up2 = client.post(
        "/api/style-documents",
        files={"file": ("notes.txt", b"\xef\xbb\xbfUse short sentences.", "text/plain")},
        data={"kind": "style"},
    )
    assert up2.status_code == 201, up2.text
    assert up2.json()["document"]["title"] == "notes" and up2.json()["document"]["section_count"] == 1

    other_doc = client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Medical style", "content": "Medical tone only.", "domain": "medical"},
    ).json()["document"]
    listed = client.get("/api/style-documents").json()["items"]
    assert {d["id"] for d in listed} == {
        doc["id"], ref["id"], up2.json()["document"]["id"], other_doc["id"]
    }
    only_style = client.get("/api/style-documents", params={"kind": "style"}).json()["items"]
    assert {d["id"] for d in only_style} == {doc["id"], up2.json()["document"]["id"], other_doc["id"]}
    scoped = client.get(
        "/api/style-documents", params={"project_id": pid, "client": "Acme", "domain": "legal"}
    ).json()["items"]
    # Project-, client- and domain-scoped rows apply; shared rows apply too;
    # the "medical" domain document is out of scope.
    assert {d["id"] for d in scoped} == {doc["id"], ref["id"], up2.json()["document"]["id"]}
    assert client.get("/api/style-documents", params={"kind": "bogus"}).status_code == 422
    fetched = client.get("/api/style-documents/%d" % ref["id"]).json()["document"]
    assert len(fetched["sections"]) == ref["section_count"]
    assert fetched["sections"][0]["content_hash"]

    # Validation and limits.
    assert client.post("/api/style-documents", data={"kind": "style"}).status_code == 422  # empty
    assert client.post("/api/style-documents", data={"kind": "style", "content": "   "}).status_code == 422
    assert client.post("/api/style-documents", data={"kind": "other", "content": "text"}).status_code == 422
    assert client.post("/api/style-documents", data={"kind": "style", "content": "text", "project_id": "999"}).status_code == 404
    assert client.post("/api/style-documents", data={"kind": "style", "content": "text", "title": "x" * 301}).status_code == 422
    bad_utf = client.post(
        "/api/style-documents",
        files={"file": ("bad.txt", "café".encode("utf-16"), "text/plain")},
        data={"kind": "style"},
    )
    assert bad_utf.status_code == 422 and bad_utf.json()["code"] == "unsupported_encoding"
    too_big = client.post(
        "/api/style-documents",
        files={"file": ("big.txt", b"a" * (2 * 1024 * 1024 + 10), "text/plain")},
        data={"kind": "style"},
    )
    assert too_big.status_code == 422 and too_big.json()["code"] == "file_too_large"
    null_byte = client.post(
        "/api/style-documents",
        files={"file": ("nul.txt", b"abc\x00def", "text/plain")},
        data={"kind": "style"},
    )
    assert null_byte.status_code == 422
    assert client.get("/api/style-documents/99999").status_code == 404

    deleted = client.delete("/api/style-documents/%d" % ref["id"])
    assert deleted.status_code == 200 and deleted.json() == {"deleted": True, "id": ref["id"]}
    assert client.get("/api/style-documents/%d" % ref["id"]).status_code == 404

    actions = [row["action"] for row in audit_rows(app)]
    assert actions.count("style.create") == 4 and actions.count("style.delete") == 1
    dump = json.dumps(audit_rows(app), ensure_ascii=False)
    assert "warm, formal tone" not in dump and "Billing details" not in dump


# ---------------------------------------------------------------------------
# Index maintenance


class _AltProvider(HashingEmbeddingProvider):
    """Second deterministic provider used to simulate an embedding model change."""

    def __init__(self, model_id="trags-hash-v2", dim=128):
        super().__init__(dim=dim)
        self.model_id = model_id
        self.name = "hash-v2"


def test_index_updates_incrementally_and_rebuilds_on_model_change(make_client):
    client, app, home = make_client()
    # Empty index status before anything is indexed.
    status0 = client.get("/api/retrieval/index").json()["index"]
    assert status0["active_provider"]["model_id"] == "trags-hash-v1"
    assert status0["index"] is None and status0["needs_rebuild"] is True
    assert status0["bge_m3"]["available"] is False

    unit = create_tm(client, source_text="First memory unit.", target_text="أول وحدة ذاكرة.", approved=True).json()["unit"]
    r = client.post("/api/style-documents", data={"kind": "style", "title": "Guide", "content": "Always be concise."})
    doc_id = r.json()["document"]["id"]

    session = db_session(app)
    try:
        vecs = session.query(EmbeddingVector).all()
        assert sorted((v.item_type, v.model, v.dim) for v in vecs) == [
            ("style_section", "trags-hash-v1", 256),
            ("tm", "trags-hash-v1", 256),
        ]
        state = session.get(IndexState, 1)
        assert state.embedding_model == "trags-hash-v1" and state.provider == "hash"
        assert json.loads(state.item_counts_json) == {"tm": 1, "style_sections": 1}
        first_count = state.rebuild_count
        first_hash = [v.content_hash for v in vecs if v.item_type == "tm"][0]
    finally:
        session.close()

    # Updating a unit updates just its vector (no rebuild, revision bumps).
    patched = client.patch("/api/tm/units/%d" % unit["id"], json={"source_text": "Updated memory unit."})
    assert patched.status_code == 200
    session = db_session(app)
    try:
        state = session.get(IndexState, 1)
        assert state.rebuild_count == first_count  # incremental, not a rebuild
        assert state.tm_revision == 2  # initial build (1) + incremental update (1)
        tm_vec = session.query(EmbeddingVector).filter(EmbeddingVector.item_type == "tm").one()
        assert tm_vec.content_hash != first_hash
        assert tm_vec.item_id == unit["id"]
    finally:
        session.close()

    # Deleting the style document removes its vector.
    assert client.delete("/api/style-documents/%d" % doc_id).status_code == 200
    session = db_session(app)
    try:
        assert session.query(EmbeddingVector).filter(EmbeddingVector.item_type == "style_section").count() == 0
        assert json.loads(session.get(IndexState, 1).item_counts_json) == {"tm": 1, "style_sections": 0}
    finally:
        session.close()

    status = client.get("/api/retrieval/index").json()["index"]
    assert status["db_counts"] == {"tm_units": 1, "style_sections": 0}
    assert status["needs_rebuild"] is False
    assert status["index"]["item_counts"] == {"tm": 1, "style_sections": 0}

    # Explicit rebuild endpoint audits and counts.
    rebuilt = client.post("/api/retrieval/index/rebuild")
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["index"]["index"]["rebuild_count"] == first_count + 1
    assert rebuilt.json()["index"]["index"]["last_rebuild_reason"] == "manual"
    assert "index.rebuild" in [row["action"] for row in audit_rows(app)]

    # Simulate a different embedding model: ensure_index rebuilds everything.
    session = db_session(app)
    try:
        alt = _AltProvider()
        p, state = rag_index.ensure_index(session, provider=alt)
        session.commit()
        assert p.model_id == "trags-hash-v2"
        assert state.embedding_model == "trags-hash-v2" and state.dim == 128
        assert state.previous_model == "trags-hash-v1"
        assert state.last_rebuild_reason == "model_changed"
        vecs = session.query(EmbeddingVector).all()
        assert [(v.item_type, v.model, v.dim) for v in vecs] == [("tm", "trags-hash-v2", 128)]
        assert state.rebuild_count == first_count + 2
        # Switching back rebuilds again; the old model's vectors are not kept.
        _p, state = rag_index.ensure_index(session, provider=HashingEmbeddingProvider())
        session.commit()
        assert state.embedding_model == "trags-hash-v1" and state.dim == 256
        assert session.query(EmbeddingVector).filter(EmbeddingVector.model != "trags-hash-v1").count() == 0
    finally:
        session.close()

    # Drift (a vector deleted behind the index's back) triggers a rebuild.
    session = db_session(app)
    try:
        session.query(EmbeddingVector).delete()
        session.commit()
        before = session.get(IndexState, 1).rebuild_count
        _p, state = rag_index.ensure_index(session)
        session.commit()
        assert state.rebuild_count == before + 1 and state.last_rebuild_reason == "revision_mismatch"
        assert session.query(EmbeddingVector).count() == 1
    finally:
        session.close()


def test_retrieval_settings_validate_and_rebuild_on_provider_change(make_client, monkeypatch):
    client, app, home = make_client()
    r = client.get("/api/retrieval/settings")
    assert r.status_code == 200
    settings = r.json()["settings"]
    assert settings == {
        "embedding_provider": "auto",
        "embedding_model_path": r.json()["settings"]["embedding_model_path"],
        "max_examples": 5,
        "relevance_threshold": 0.35,
        "context_budget_chars": 6000,
        "fuzzy_min_score": 0.5,
        "style_whole_max_chars": 1200,
        "max_style_rules": 3,
    }

    # Invalid values are rejected and nothing is stored.
    bad_payloads = [
        {"unknown": 1},
        {"embedding_provider": "openai"},
        {"max_examples": 0},
        {"max_examples": 21},
        {"max_examples": True},
        {"max_examples": 2.5},
        {"relevance_threshold": 1.5},
        {"relevance_threshold": -0.1},
        {"context_budget_chars": 100},
        {"fuzzy_min_score": "high"},
        {"max_style_rules": 11},
        {"max_style_rules": -1},
        {"style_whole_max_chars": 50},
        [1, 2, 3],
    ]
    for payload in bad_payloads:
        rr = client.put("/api/retrieval/settings", json=payload)
        assert rr.status_code == 422, (payload, rr.text)
    # BGE-M3 cannot be selected when it is not installed locally; no download.
    rr = client.put("/api/retrieval/settings", json={"embedding_provider": "bge-m3"})
    assert rr.status_code == 422 and rr.json()["code"] == "embedding_unavailable"
    assert "downloaded" in rr.json()["message"]
    assert client.get("/api/retrieval/settings").json()["settings"]["embedding_provider"] == "auto"

    # Valid partial update keeps the other values.
    create_tm(client, source_text="Alpha unit", target_text="وحدة ألفا", approved=True)
    ok = client.put(
        "/api/retrieval/settings",
        json={"max_examples": 3, "relevance_threshold": 0.4, "context_budget_chars": 4000, "max_style_rules": 1},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["settings"]["max_examples"] == 3
    assert body["settings"]["relevance_threshold"] == 0.4
    assert body["settings"]["embedding_provider"] == "auto"
    assert body["rebuilt"] is False
    assert body["index"]["needs_rebuild"] is False
    stored = client.get("/api/retrieval/settings").json()["settings"]
    assert stored["max_examples"] == 3 and stored["context_budget_chars"] == 4000
    events = [row for row in audit_rows(app) if row["action"] == "settings.retrieval"]
    assert len(events) >= 1

    # Simulate switching to a different embedding model: settings apply triggers a rebuild.
    from trags.rag import embeddings as embeddings_module

    calls = {"alt": False}

    def fake_resolve_provider(settings=None):
        pref = (settings or {}).get("embedding_provider", "auto")
        if pref == "hash" and calls["alt"]:
            return _AltProvider()
        return HashingEmbeddingProvider()

    monkeypatch.setattr(embeddings_module, "resolve_provider", fake_resolve_provider)
    calls["alt"] = True
    switched = client.put("/api/retrieval/settings", json={"embedding_provider": "hash"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["rebuilt"] is True
    assert switched.json()["index"]["index"]["embedding_model"] == "trags-hash-v2"
    assert switched.json()["index"]["index"]["last_rebuild_reason"] == "model_changed"
    assert switched.json()["index"]["index"]["dim"] == 128


# ---------------------------------------------------------------------------
# Hybrid retrieval for segments


QUERY = "Please save the document before closing the account."

STYLE_SHORT = (
    "Tone: warm and professional. Always keep the approved terminology for "
    "document and account, and save a copy of the final wording."
)
STYLE_LONG = (
    "# Formatting\n"
    + ("Formatting rules about headings, lists and tables. " * 30)
    + "\n\n# Terminology\n"
    "When you save the document or close the account, use the approved term. "
    + ("Terminology notes for document and account. " * 15)
    + "\n\n# Numbers\n"
    + ("Use western digits in tables according to the reference. " * 25)
)
REFERENCE_LONG = (
    "# Billing reference\n"
    + ("Billing background material without matching words. " * 25)
    + "\n\n# Account closing\n"
    "To close the account, save the document first and follow the checklist. "
    + ("Checklist details for account closing. " * 20)
)
UNRELATED_STYLE = (
    "# Dark mode palette\n"
    + ("Colors for charts and dashboards in dark mode. " * 30)
)


def _setup_retrieval_world(client):
    proj_a = make_project(client, "Legal", client="Acme", domain="legal")["id"]
    proj_b = make_project(client, "Medical", client="Globex", domain="medical")["id"]
    doc = import_ok(
        client,
        proj_a,
        simple_xliff(
            [
                ("1", "Welcome to the portal.", "مرحبًا بك في البوابة."),
                ("2", QUERY, ""),
                ("3", "Thank you for your patience.", "شكرًا على صبرك."),
            ]
        ),
        "legal.xliff",
    )
    listing = list_segments(client, doc["id"], page_size=100, include_tokens="true")
    segs = {item["ordinal"]: item for item in listing["items"]}
    return proj_a, proj_b, doc, segs


def test_retrieval_filters_ranking_terms_rules_neighbors_and_persistence(make_client):
    client, app, home = make_client()
    proj_a, proj_b, doc, segs = _setup_retrieval_world(client)
    seg2_id = segs[2]["id"]

    # --- TM units in and out of scope ------------------------------------
    units = {}

    def add_tm(key, **body):
        r = create_tm(client, **body)
        assert r.status_code == 201, r.text
        units[key] = r.json()["unit"]["id"]

    add_tm("project", source_text=QUERY, target_text="يرجى حفظ المستند قبل إغلاق الحساب.", approved=True, project_id=proj_a)
    add_tm("client", source_text=QUERY, target_text="من فضلك احفظ المستند قبل إغلاق الحساب.", approved=True, client="Acme")
    add_tm("domain", source_text=QUERY, target_text="يرجى تثبيت المستند قبل إغلاق الحساب.", approved=True, domain="legal")
    add_tm("shared_approved", source_text=QUERY, target_text="احفظ المستند قبل إغلاق الحساب.", approved=True)
    add_tm("shared_unapproved", source_text=QUERY, target_text="احفظ المستند قبل إغلاق الحساب من فضلك.", approved=False)
    add_tm("other_project", source_text=QUERY, target_text="مستند مشروع آخر", approved=True, project_id=proj_b)
    add_tm("other_client", source_text=QUERY, target_text="مستند عميل آخر", approved=True, client="Other")
    add_tm("other_domain", source_text=QUERY, target_text="مستند مجال آخر", approved=True, domain="medical")
    add_tm("other_locale", source_text=QUERY, target_text="Enregistrer le document", approved=True, target_locale="fr")
    add_tm("fuzzy", source_text="Please save the document before you close the account.", target_text="يرجى حفظ المستند قبل أن تغلق الحساب.", approved=True)
    add_tm("fuzzy_unrelated", source_text="The weather is nice today.", target_text="الطقس جميل اليوم.", approved=True)

    # --- Terms -------------------------------------------------------------
    create_term(client, source_term="document", target_term="المستند", client="Acme", domain="legal")
    create_term(client, target_term="ملف", forbidden=True, client="Acme", domain="legal")
    create_term(client, source_term="invoice", target_term="فاتورة", client="Acme", domain="legal")  # not in source
    create_term(client, source_term="account", target_term="حساب", client="Other")  # other client → excluded

    # --- Style / reference documents -------------------------------------
    short = client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Short house style", "content": STYLE_SHORT, "project_id": str(proj_a)},
    ).json()["document"]
    long_style = client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Long style guide", "content": STYLE_LONG},
    ).json()["document"]
    unrelated = client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Unrelated guide", "content": UNRELATED_STYLE},
    ).json()["document"]
    reference = client.post(
        "/api/style-documents",
        data={"kind": "reference", "title": "Reference doc", "content": REFERENCE_LONG},
    ).json()["document"]
    other_scope_style = client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Medical style", "content": "Medical style only. " * 80, "domain": "medical"},
    ).json()["document"]

    r = client.get("/api/segments/%d/retrieval" % seg2_id)
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["cached"] is False
    assert first["segment_id"] == seg2_id and first["segment_version"] == 1
    assert first["embedding_model"] == "trags-hash-v1"
    payload = first["retrieval"]
    assert payload["format"] == "trags-retrieval-v1"
    assert payload["source_locale"] == "en" and payload["target_locale"] == "ar"
    assert payload["query"] == {
        "project_id": proj_a,
        "client": "Acme",
        "domain": "legal",
        "source_locale": "en",
        "target_locale": "ar",
    }
    assert payload["relevance_threshold"] == 0.35 and payload["max_examples"] == 5
    assert payload["max_style_rules"] == 3

    # --- Examples ----------------------------------------------------------
    # In scope: 5 exact units (approved project/client/domain/shared + one
    # unapproved shared) and 1 fuzzy unit.  Default max_examples=5 drops the
    # fuzzy unit (ranked below all exact matches).
    examples = payload["examples"]
    assert len(examples) == 5
    ids = [e["unit_id"] for e in examples]
    # Out-of-scope units never appear.
    for key in ("other_project", "other_client", "other_domain", "other_locale"):
        assert units[key] not in ids, key
    assert units["fuzzy_unrelated"] not in ids
    assert ids == [
        units["project"],
        units["client"],
        units["domain"],
        units["shared_approved"],
        units["shared_unapproved"],
    ]
    assert all(e["exact"] is True and e["score"] == 1.0 for e in examples)
    assert examples[0]["scope"] == {"project": True, "client": False, "domain": False}
    assert examples[1]["scope"] == {"project": False, "client": True, "domain": False}
    assert examples[2]["scope"] == {"project": False, "client": False, "domain": True}
    assert examples[3]["scope"] == {"project": False, "client": False, "domain": False}
    assert examples[3]["approved"] is True
    assert examples[4]["approved"] is False
    fuzzy = None  # checked below once max_examples is raised

    # --- Terms -------------------------------------------------------------
    terms = payload["terms"]
    assert [t["source_term"] for t in terms["required"]] == ["document"]
    assert terms["required"][0]["target_term"] == "المستند"
    assert [t["target_term"] for t in terms["forbidden"]] == ["ملف"]
    assert "invoice" not in [t["source_term"] for t in terms["required"]]
    assert terms["summary"]["required"] == 1 and terms["summary"]["forbidden"] == 1

    # --- Style rules / references -----------------------------------------
    style_rules = payload["style_rules"]
    style_by_doc = {s["document_id"]: s for s in style_rules}
    # Standing short style guide is always included, first.
    assert style_rules[0]["document_id"] == short["id"]
    assert style_rules[0]["standing"] is True and style_rules[0]["kind"] == "style"
    # Relevant section of the long guide qualifies; unrelated sections do not.
    if long_style["id"] in style_by_doc:
        assert "Terminology" in style_by_doc[long_style["id"]]["heading"]
    assert all(
        s["heading"] != "Formatting" and s["heading"] != "Numbers"
        for s in style_rules
        if s["document_id"] == long_style["id"]
    )
    assert unrelated["id"] not in style_by_doc or style_by_doc[unrelated["id"]]["standing"] is False
    assert all(s["document_id"] != unrelated["id"] for s in style_rules)
    assert all(s["document_id"] != other_scope_style["id"] for s in style_rules)
    assert len(style_rules) <= 3

    refs = payload["reference_sections"]
    assert refs and refs[0]["document_id"] == reference["id"]
    assert refs[0]["heading"] == "Account closing" and refs[0]["kind"] == "reference"
    assert refs[0]["content"].startswith("# Account closing")
    assert len(refs) <= 2

    # --- Neighbors ----------------------------------------------------------
    neighbors = payload["neighbors"]
    assert [(n["ordinal"], n["relation"]) for n in neighbors] == [(1, "prev"), (3, "next")]
    assert neighbors[0]["source_text"] == "Welcome to the portal."
    assert neighbors[0]["target_text"] == "مرحبًا بك في البوابة."
    assert neighbors[0]["status"] == "pre_translated"
    assert neighbors[1]["ordinal"] == 3 and neighbors[1]["target_text"] == "شكرًا على صبرك."

    stats = payload["stats"]
    assert stats["examples"] == 5
    assert stats["style_rules"] == len(style_rules) and stats["reference_sections"] == len(refs)
    assert stats["terms_required"] == 1 and stats["terms_forbidden"] == 1
    assert stats["neighbors"] == 2

    # --- Persistence / cache ----------------------------------------------
    second = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert second["cached"] is True and second["id"] == first["id"]
    refreshed = client.post("/api/segments/%d/retrieval" % seg2_id).json()
    assert refreshed["cached"] is False and refreshed["id"] != first["id"]
    # ?refresh=true also recomputes.
    refreshed2 = client.get("/api/segments/%d/retrieval" % seg2_id, params={"refresh": "true"}).json()
    assert refreshed2["cached"] is False and refreshed2["id"] != refreshed["id"]
    session = db_session(app)
    try:
        # initial GET + POST refresh + GET refresh=true
        assert session.query(RetrievalRecord).filter(RetrievalRecord.segment_id == seg2_id).count() == 3
    finally:
        session.close()

    # --- Settings changes -------------------------------------------------
    # Raise max_examples to 6: the fuzzy unit now appears, ranked last.
    r = client.put("/api/retrieval/settings", json={"max_examples": 6})
    assert r.status_code == 200, r.text
    after_settings = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert after_settings["cached"] is False  # settings digest changed → recomputed
    wide = after_settings["retrieval"]
    assert [e["unit_id"] for e in wide["examples"]] == [
        units["project"],
        units["client"],
        units["domain"],
        units["shared_approved"],
        units["shared_unapproved"],
        units["fuzzy"],
    ]
    assert wide["max_examples"] == 6
    fuzzy = wide["examples"][5]
    assert fuzzy["exact"] is False and fuzzy["approved"] is True
    assert 0.35 <= fuzzy["score"] < 1.0
    assert "fuzzy" in fuzzy["matched_by"]
    assert fuzzy["rank_score"] >= fuzzy["score"]
    # Cached again.
    assert client.get("/api/segments/%d/retrieval" % seg2_id).json()["cached"] is True

    # Narrowing max_examples trims the examples list.
    r = client.put("/api/retrieval/settings", json={"max_examples": 2})
    assert r.status_code == 200, r.text
    after_settings = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert after_settings["cached"] is False
    assert [e["unit_id"] for e in after_settings["retrieval"]["examples"]] == [
        units["project"],
        units["client"],
    ]
    assert after_settings["retrieval"]["max_examples"] == 2

    # A high threshold removes fuzzy matches but keeps exact ones.
    client.put("/api/retrieval/settings", json={"relevance_threshold": 0.999, "max_examples": 6})
    high = client.get("/api/segments/%d/retrieval" % seg2_id).json()["retrieval"]
    assert len(high["examples"]) == 5 and all(e["exact"] for e in high["examples"])
    assert units["fuzzy"] not in [e["unit_id"] for e in high["examples"]]
    # Zero max_style_rules drops style rules but keeps references.
    client.put("/api/retrieval/settings", json={"relevance_threshold": 0.35, "max_style_rules": 0})
    no_style = client.get("/api/segments/%d/retrieval" % seg2_id).json()["retrieval"]
    assert no_style["style_rules"] == []

    # Knowledge changes invalidate the cached retrieval payload.
    client.put("/api/retrieval/settings", json={"max_style_rules": 3})
    warm = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert client.get("/api/segments/%d/retrieval" % seg2_id).json()["cached"] is True
    create_tm(client, source_text="New shared exact unit.", target_text="وحدة مشتركة جديدة.", approved=True)
    after_tm = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert after_tm["cached"] is False and after_tm["id"] != warm["id"]
    create_term(client, source_term="closing", target_term="إغلاق", client="Acme")
    after_term = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert after_term["cached"] is False
    assert "closing" in [t["source_term"] for t in after_term["retrieval"]["terms"]["required"]]

    # Editing the segment bumps its version → cached retrieval is stale.
    before_edit = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert before_edit["cached"] is True and before_edit["segment_version"] == 1
    seg = get_segment(client, seg2_id)
    edit_ok(client, seg, text_tokens("يرجى حفظ المستند قبل إغلاق الحساب."))
    after_edit = client.get("/api/segments/%d/retrieval" % seg2_id).json()
    assert after_edit["cached"] is False
    assert after_edit["segment_version"] == 2
    # Target now contains the required term and no forbidden term.
    assert after_edit["retrieval"]["terms"]["summary"]["missing"] == 0

    assert "settings.retrieval" in [row["action"] for row in audit_rows(app)]


def test_retrieval_with_empty_knowledge_base_and_validation(make_client):
    client, app, home = make_client()
    proj_a, _proj_b, doc, segs = _setup_retrieval_world(client)
    r = client.get("/api/segments/%d/retrieval" % segs[2]["id"])
    assert r.status_code == 200, r.text
    payload = r.json()["retrieval"]
    assert payload["examples"] == [] and payload["style_rules"] == [] and payload["reference_sections"] == []
    assert payload["terms"] == {"required": [], "forbidden": [], "other": [], "summary": {
        "applicable_terms": 0, "required": 0, "missing": 0, "forbidden": 0, "used_forbidden": 0,
    }}
    assert [n["relation"] for n in payload["neighbors"]] == ["prev", "next"]
    assert payload["stats"]["tm_candidates_in_scope"] == 0
    assert client.get("/api/segments/99999/retrieval").status_code == 404
    assert client.post("/api/segments/99999/retrieval").status_code == 404
    # Index was created (empty) on first retrieval.
    status = client.get("/api/retrieval/index").json()["index"]
    assert status["index"]["embedding_model"] == "trags-hash-v1"
    assert status["index"]["item_counts"] == {"tm": 0, "style_sections": 0}
    assert status["needs_rebuild"] is False


def test_retrieval_threshold_and_scope_for_shared_only(make_client):
    client, app, home = make_client()
    proj_a, proj_b, doc, segs = _setup_retrieval_world(client)
    # Only a shared unit in another language pair + a project-B unit exist.
    create_tm(client, source_text=QUERY, target_text="Enregistrer", target_locale="fr", approved=True)
    create_tm(client, source_text=QUERY, target_text="مستند ب", project_id=proj_b, approved=True)
    payload = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    assert payload["examples"] == []
    # A similar shared unit becomes eligible once created and picked by fuzzy.
    u = create_tm(
        client,
        source_text="Please save the document before closing the account now.",
        target_text="يرجى حفظ المستند قبل إغلاق الحساب الآن.",
        approved=True,
    ).json()["unit"]
    payload2 = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    assert [e["unit_id"] for e in payload2["examples"]] == [u["id"]]
    assert payload2["examples"][0]["exact"] is False


def test_style_document_sections_are_retrieved_by_relevance_floor(make_client):
    client, app, home = make_client()
    proj_a, _proj_b, doc, segs = _setup_retrieval_world(client)
    # Two long style guides; only the relevant section should survive the floor.
    client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Long style guide", "content": STYLE_LONG},
    )
    client.post(
        "/api/style-documents",
        data={"kind": "reference", "title": "Reference doc", "content": REFERENCE_LONG},
    )
    client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Dark", "content": UNRELATED_STYLE},
    )
    payload = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    assert [s["heading"] for s in payload["style_rules"]] == ["Terminology"]
    assert all(s["standing"] is False for s in payload["style_rules"])
    assert payload["style_rules"][0]["score"] >= 0.2
    assert [r["heading"] for r in payload["reference_sections"]] == ["Account closing"]
    # The style/reference floor is capped at 0.2 (min(threshold, 0.2)): raising
    # the main relevance threshold does not drop relevant style rules.
    client.put("/api/retrieval/settings", json={"relevance_threshold": 0.9})
    raised = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    assert [s["heading"] for s in raised["style_rules"]] == ["Terminology"]
    assert [r["heading"] for r in raised["reference_sections"]] == ["Account closing"]
    # Standing short guides are included as well and come first, even at a
    # very high main threshold.
    client.post(
        "/api/style-documents",
        data={"kind": "style", "title": "Short house style", "content": STYLE_SHORT},
    )
    high = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    assert [s["heading"] for s in high["style_rules"]] == ["Short house style", "Terminology"]
    assert high["style_rules"][0]["standing"] is True
    assert high["style_rules"][1]["standing"] is False
    # Lowering the main threshold below 0.2 lowers the style floor too.
    client.put(
        "/api/retrieval/settings",
        json={"relevance_threshold": 0.0, "max_style_rules": 10, "max_examples": 20},
    )
    low = client.get("/api/segments/%d/retrieval" % segs[2]["id"]).json()["retrieval"]
    headings = [s["heading"] for s in low["style_rules"]]
    assert "Formatting" in headings and "Numbers" in headings and "Dark mode palette" in headings
    assert headings[0] == "Short house style"
