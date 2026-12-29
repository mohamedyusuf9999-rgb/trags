"""Editing rules, approvals, QA dismissals, versions, concurrency and audit."""

from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor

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
    tag_tokens,
    text_tokens,
    upload,
)
from trags.db import Document, Project, Segment, SegmentVersion
from trags.services import qa_service
from trags.services.errors import ConflictError


def setup_rich(client):
    pid = create_project(client, "Workflow")["id"]
    doc = import_ok(client, pid, fx.RICH_XLIFF12, "rich.xliff")
    listing = list_segments(client, doc["id"], page_size=200, include_tokens="true")
    segs = {item["ordinal"]: get_segment(client, item["id"]) for item in listing["items"]}
    return pid, doc, segs


def audit_actions(client, document_id):
    response = client.get("/api/documents/%d/audit" % document_id, params={"page_size": 200})
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Editing


def test_first_edit_creates_version_and_sets_reviewed(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg5 = segs[5]
    assert seg5["status"] == "untranslated"
    assert seg5["current_version_no"] == 1
    assert seg5["editable"] is True and seg5["locked"] is False
    assert [v["version_no"] for v in seg5["versions"]] == [1]
    assert seg5["versions"][0]["action"] == "import" and seg5["versions"][0]["author"] == "import"

    new_text = "وحدة بلا هدف."
    response = edit_segment(client, seg5, text_tokens(new_text))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["changed"] is True
    edited = payload["segment"]
    assert edited["target_text"] == new_text
    assert edited["target_tokens"] == text_tokens(new_text)
    assert edited["status"] == "reviewed"
    assert edited["current_version_no"] == 2
    assert edited["approved_version_no"] is None and edited["approved_at"] is None
    assert edited["approved_by"] is None
    assert [v["version_no"] for v in edited["versions"]] == [1, 2]
    v2 = edited["versions"][1]
    assert v2["action"] == "edit" and v2["author"] == "local-user"
    assert v2["target_text"] == new_text and v2["target_tokens"] == text_tokens(new_text)
    assert edited["issues"] == [] and edited["issue_counts"]["open"] == 0
    assert edited["qa_summary"]["open_errors"] == 2  # units 3 and 6 remain
    # v1 snapshot is untouched.
    assert edited["versions"][0]["target_text"] == ""

    persisted = get_segment(client, seg5["id"])
    assert persisted["target_text"] == new_text
    assert persisted["current_version_no"] == 2

    audit = audit_actions(client, doc["id"])
    edits = [item for item in audit["items"] if item["action"] == "segment.edit"]
    assert len(edits) == 1
    details = edits[0]["details"]
    assert details == {
        "segment_id": seg5["id"],
        "old_version": 1,
        "new_version": 2,
        "char_delta": len(new_text),
        "tag_count": 0,
        "tag_order_changed": False,
        "status": "reviewed",
        "approval_cleared": False,
    }
    assert edits[0]["segment_id"] == seg5["id"] and edits[0]["actor"] == "local-user"


def test_noop_edit_returns_changed_false_without_new_version(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    current = [copy.deepcopy(t) for t in seg1["target_tokens"]]
    # Empty text token and an unknown extra key do not change content.
    tokens = [text_tokens("")[0]] + current
    tokens[1] = dict(tokens[1], extra="ignored")
    response = edit_segment(client, seg1, tokens)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["changed"] is False
    assert payload["segment"]["current_version_no"] == 1
    assert payload["segment"]["status"] == "pre_translated"
    assert len(payload["segment"]["versions"]) == 1
    audit = audit_actions(client, doc["id"])
    assert [i for i in audit["items"] if i["action"] == "segment.edit"] == []

    # Splitting a text run into adjacent pieces is also content-equal.
    tokens = seg1["target_tokens"]
    first_text = next(t for t in tokens if t["kind"] == "text")
    split = [t for t in tokens if t is not first_text]
    idx = tokens.index(first_text)
    split[idx:idx] = text_tokens(first_text["text"][:3]) + text_tokens(first_text["text"][3:])
    response = edit_segment(client, seg1, split)
    assert response.status_code == 200 and response.json()["changed"] is False
    assert response.json()["segment"]["current_version_no"] == 1


def test_text_only_edit_keeps_all_tags_in_place(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg2 = segs[2]
    current = seg2["target_tokens"]
    assert [t["raw"] for t in tag_tokens(current)] == ['<g id="1">', "</g>", '<x id="2"/>']
    tokens = [
        text_tokens("افتح ")[0],
        tag_tokens(current)[0],
        text_tokens("الإعدادات")[0],
        tag_tokens(current)[1],
        text_tokens(" واضغط ")[0],
        tag_tokens(current)[2],
        text_tokens(" هنا.")[0],
    ]
    response = edit_segment(client, seg2, tokens)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["changed"] is True
    edited = payload["segment"]
    expected_text = "افتح الإعدادات واضغط  هنا."
    assert edited["target_text"] == expected_text
    assert edited["current_version_no"] == 2 and edited["status"] == "reviewed"
    assert [t["raw"] for t in tag_tokens(edited["target_tokens"])] == ['<g id="1">', "</g>", '<x id="2"/>']
    assert edited["target_tokens"] == tokens
    assert edited["issues"] == []
    # Source and source tags are untouched.
    assert edited["source_tokens"] == seg2["source_tokens"]
    assert edited["source_text"] == seg2["source_text"]
    # An unknown field on a tag token is stripped and does not bypass guards.
    tokens_extra = [dict(t) for t in tokens]
    tokens_extra[1]["unexpected"] = {"nested": True}
    tokens_extra[-1] = text_tokens(" هنا أيضًا.")[0]
    r2 = edit_segment(client, edited, tokens_extra)
    assert r2.status_code == 200, r2.text
    assert r2.json()["segment"]["current_version_no"] == 3
    assert "unexpected" not in r2.json()["segment"]["target_tokens"][1]


def test_tag_repositioning_is_allowed_and_keeps_tags_byte_exact(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg2 = segs[2]
    original_tags = tag_tokens(seg2["target_tokens"])
    g_open, g_close, x = original_tags
    # Move <x id="2"/> before the <g> container and rewrite the text around it.
    tokens = [
        text_tokens("اضغط ")[0],
        x,
        text_tokens(" ثم افتح ")[0],
        g_open,
        text_tokens("الإعدادات")[0],
        g_close,
        text_tokens(".")[0],
    ]
    response = edit_segment(client, seg2, tokens)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["changed"] is True
    edited = payload["segment"]
    assert edited["current_version_no"] == 2 and edited["status"] == "reviewed"
    assert edited["target_tokens"] == tokens
    assert edited["target_text"] == "اضغط  ثم افتح الإعدادات."
    assert [t["raw"] for t in tag_tokens(edited["target_tokens"])] == [
        '<x id="2"/>',
        '<g id="1">',
        "</g>",
    ]
    # Every moved tag is the very same token (raw markup, attrs, role, code,
    # ns), only its position in the sequence changed.
    assert sorted(tag_tokens(edited["target_tokens"]), key=lambda t: t["raw"]) == sorted(
        original_tags, key=lambda t: t["raw"]
    )
    # Moving code tags does not trigger tag_mismatch: the tag multiset still
    # matches the source, and the new nesting is valid.
    assert edited["issues"] == []
    assert edited["qa_summary"]["open_errors"] == 3  # units 3, 5 and 6 remain
    # Source is untouched.
    assert edited["source_tokens"] == seg2["source_tokens"]

    audit = audit_actions(client, doc["id"])
    edits = [i for i in audit["items"] if i["action"] == "segment.edit"]
    assert len(edits) == 1
    assert edits[0]["details"] == {
        "segment_id": seg2["id"],
        "old_version": 1,
        "new_version": 2,
        "char_delta": len(edited["target_text"]) - len(seg2["target_text"]),
        "tag_count": 3,
        "tag_order_changed": True,
        "status": "reviewed",
        "approval_cleared": False,
    }

    # The moved target can be approved once QA is clean (no errors here).
    approved = client.post("/api/segments/%d/approve" % seg2["id"], json={"base_version": 2})
    assert approved.status_code == 200, approved.text
    assert approved.json()["segment"]["status"] == "approved"

    # Moving a tag again after approval creates a new version and clears approval.
    moved_again = [
        text_tokens("افتح ")[0],
        g_open,
        text_tokens("الإعدادات ")[0],
        x,
        g_close,
        text_tokens(" ثم اضغط هنا.")[0],
    ]
    r2 = edit_segment(client, approved.json()["segment"], moved_again, base_version=2)
    assert r2.status_code == 200, r2.text
    edited2 = r2.json()["segment"]
    assert edited2["current_version_no"] == 3
    assert edited2["status"] == "reviewed"
    assert edited2["approved_version_no"] is None
    assert [t["raw"] for t in tag_tokens(edited2["target_tokens"])] == [
        '<g id="1">',
        '<x id="2"/>',
        "</g>",
    ]
    assert edited2["issues"] == []


def test_moving_tags_that_break_nesting_is_rejected(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg2 = segs[2]
    g_open, g_close, x = tag_tokens(seg2["target_tokens"])
    # Same tags, valid text, but the closing tag now precedes its opening tag.
    tokens = [
        text_tokens("افتح ")[0],
        g_close,
        text_tokens("الإعدادات ")[0],
        g_open,
        text_tokens(" واضغط ")[0],
        x,
        text_tokens(" هنا.")[0],
    ]
    r = edit_segment(client, seg2, tokens)
    assert r.status_code == 422, r.text
    payload = r.json()
    assert payload["code"] == "inline_tags_unbalanced"
    assert "nested" in payload["message"]
    fresh = get_segment(client, seg2["id"])
    assert fresh["current_version_no"] == 1
    assert fresh["target_tokens"] == seg2["target_tokens"]
    assert fresh["status"] == "pre_translated"
    assert [i for i in audit_actions(client, doc["id"])["items"] if i["action"] == "segment.edit"] == []


def test_tag_reposition_without_text_change_creates_version(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Reposition")["id"]
    data = fx.make_xliff12(
        '      <trans-unit id="r1"><source>Hello <x id="1"/><x id="2"/>!</source>'
        '<target>مرحبا <x id="1"/><x id="2"/>!</target></trans-unit>\n'
    )
    doc = import_ok(client, pid, data, "reposition.xliff")
    listing = list_segments(client, doc["id"], page_size=200, include_tokens="true")
    seg = get_segment(client, listing["items"][0]["id"])
    x1, x2 = tag_tokens(seg["target_tokens"])
    original_text = seg["target_text"]
    assert original_text == "مرحبا !"
    tokens = [
        text_tokens("مرحبا ")[0],
        x2,
        x1,
        text_tokens("!")[0],
    ]
    edited = edit_ok(client, seg, tokens)
    assert edited["target_text"] == original_text  # text unchanged, tag order changed
    assert edited["current_version_no"] == 2 and edited["status"] == "reviewed"
    assert [t["raw"] for t in tag_tokens(edited["target_tokens"])] == [
        '<x id="2"/>',
        '<x id="1"/>',
    ]
    # Re-sending the same order is a no-op; sending back the original order is a new version.
    noop = edit_segment(client, edited, tokens)
    assert noop.status_code == 200 and noop.json()["changed"] is False
    reverted = edit_ok(client, edited, seg["target_tokens"])
    assert reverted["current_version_no"] == 3
    assert reverted["target_tokens"] == seg["target_tokens"]
    assert [t["raw"] for t in tag_tokens(reverted["target_tokens"])] == [
        '<x id="1"/>',
        '<x id="2"/>',
    ]
    audit = audit_actions(client, doc["id"])
    edits = [i for i in audit["items"] if i["action"] == "segment.edit"]
    assert [e["details"]["tag_order_changed"] for e in edits] == [True, True]
    assert all(e["details"]["char_delta"] == 0 for e in edits)


def test_moving_tags_changes_qa_fingerprint_and_reopens_dismissed_issue(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Fingerprint")["id"]
    data = fx.make_xliff12(
        '      <trans-unit id="m1"><source>Press <x id="1"/> then <x id="2"/>.</source>'
        '<target>اضغط <x id="1"/> ثم <x id="3"/>.</target></trans-unit>\n'
    )
    doc = import_ok(client, pid, data, "fingerprint.xliff")
    listing = list_segments(client, doc["id"], page_size=200, include_tokens="true")
    seg = get_segment(client, listing["items"][0]["id"])
    issue = issue_for(seg, "tag_mismatch")
    fp = issue["fingerprint"]
    dismissed = client.post(
        "/api/segments/%d/qa/dismiss" % seg["id"],
        json={"rule_id": "tag_mismatch", "fingerprint": fp, "reason": "Extra tag is intentional"},
    )
    assert dismissed.status_code == 200, dismissed.text
    assert issue_for(dismissed.json()["segment"], "tag_mismatch")["dismissed"] is True

    # Reposition the tags without changing the text: the dismissal was bound to
    # the previous tag order, so the issue reopens with a new fingerprint.
    x1, x3 = tag_tokens(seg["target_tokens"])
    moved = [
        text_tokens("اضغط ")[0],
        x3,
        text_tokens(" ثم ")[0],
        x1,
        text_tokens(".")[0],
    ]
    edited = edit_ok(client, dismissed.json()["segment"], moved)
    assert edited["current_version_no"] == 2 and edited["status"] == "reviewed"
    assert edited["target_text"] == seg["target_text"]
    reopened = issue_for(edited, "tag_mismatch")
    assert reopened["dismissed"] is False
    assert reopened["dismiss_reason"] is None and reopened["dismissed_at"] is None
    assert reopened["fingerprint"] != fp
    assert edited["qa_summary"]["open_errors"] == 1
    assert edited["qa_summary"]["dismissed_issues"] == 0
    blocked = client.post("/api/segments/%d/approve" % seg["id"], json={"base_version": 2})
    assert blocked.status_code == 409 and blocked.json()["code"] == "qa_errors"
    assert blocked.json()["issues"][0]["fingerprint"] == reopened["fingerprint"]


@pytest.mark.parametrize(
    "mutation",
    [
        "change_raw",
        "change_attrs",
        "change_name",
        "change_code_flag",
        "change_role",
        "remove_tag",
        "add_tag",
        "duplicate_with_metadata_change",
        "drop_all_tags",
    ],
)
def test_tag_tampering_is_rejected(make_client, mutation):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg2 = segs[2]
    tokens = copy.deepcopy(seg2["target_tokens"])
    tag_positions = [i for i, t in enumerate(tokens) if t["kind"] == "tag"]
    assert len(tag_positions) == 3
    if mutation == "change_raw":
        i = tag_positions[2]
        tokens[i]["raw"] = '<x id="9"/>'
        tokens[i]["attrs"] = {"id": "9"}
    elif mutation == "change_attrs":
        tokens[tag_positions[2]]["attrs"] = {"id": "9"}
    elif mutation == "change_name":
        tokens[tag_positions[0]]["name"] = "ph"
    elif mutation == "change_code_flag":
        tokens[tag_positions[2]]["code"] = False
    elif mutation == "change_role":
        tokens[tag_positions[2]]["role"] = "open"
    elif mutation == "remove_tag":
        del tokens[tag_positions[1]]
    elif mutation == "add_tag":
        tokens.insert(tag_positions[2], copy.deepcopy(tokens[tag_positions[2]]))
    elif mutation == "duplicate_with_metadata_change":
        clone = copy.deepcopy(tokens[tag_positions[2]])
        clone["ns"] = "urn:other"
        tokens.insert(tag_positions[0], clone)
    elif mutation == "drop_all_tags":
        tokens = [t for t in tokens if t["kind"] == "text"]
    r = edit_segment(client, seg2, tokens)
    assert r.status_code == 422, (mutation, r.text)
    assert r.json()["code"] == "inline_tags_protected"
    # Nothing changed.
    fresh = get_segment(client, seg2["id"])
    assert fresh["current_version_no"] == 1
    assert fresh["target_tokens"] == seg2["target_tokens"]
    assert fresh["status"] == "pre_translated"


@pytest.mark.parametrize(
    "tokens,code",
    [
        (None, "invalid_tokens"),
        ("not-a-list", "invalid_tokens"),
        ({"kind": "text", "text": "x"}, "invalid_tokens"),
        ([42], "invalid_tokens"),
        ([{"kind": "unknown"}], "invalid_tokens"),
        ([{"kind": "text"}], "invalid_tokens"),
        ([{"kind": "text", "text": 5}], "invalid_tokens"),
        ([{"kind": "text", "text": "ok\x00"}], "invalid_tokens"),
        ([{"kind": "text", "text": "ok\ufffe"}], "invalid_tokens"),
        ([{"kind": "text", "text": "x" * 200_001}], "invalid_tokens"),
        ([{"kind": "text", "text": "x"}] * 5001, "invalid_tokens"),
        ([{"kind": "tag", "raw": "plain text", "name": "x", "role": "single"}], "invalid_tokens"),
        ([{"kind": "tag", "raw": "<x", "name": "x", "role": "single"}], "invalid_tokens"),
        ([{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "bogus"}], "invalid_tokens"),
        ([{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "single", "attrs": []}], "invalid_tokens"),
        ([{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "single", "code": "yes"}], "invalid_tokens"),
    ],
)
def test_invalid_token_payloads_are_rejected(make_client, tokens, code):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    r = edit_segment(client, seg1, tokens)
    assert r.status_code == 422, r.text
    assert r.json()["code"] == code
    fresh = get_segment(client, seg1["id"])
    assert fresh["current_version_no"] == 1
    assert fresh["target_tokens"] == seg1["target_tokens"]


@pytest.mark.parametrize("bad_version", ["1", None, 1.5, True, [1]])
def test_base_version_must_be_an_integer(make_client, bad_version):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    r = client.put(
        "/api/segments/%d" % seg1["id"],
        json={"base_version": bad_version, "target_tokens": text_tokens("نص جديد.")},
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "invalid_base_version"
    # Missing body fields are rejected by the same path.
    r_missing = client.put("/api/segments/%d" % seg1["id"], json={})
    assert r_missing.status_code == 422
    # Raw JSON null base_version is also rejected.
    r_null = client.put(
        "/api/segments/%d" % seg1["id"],
        json={"base_version": None, "target_tokens": text_tokens("نص جديد.")},
    )
    assert r_null.status_code == 422 and r_null.json()["code"] == "invalid_base_version"


def test_stale_base_version_conflicts_and_preserves_winner(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    winner = edit_segment(client, seg1, text_tokens("أهلًا {name}! لديك %d رسالة جديدة."))
    assert winner.status_code == 200 and winner.json()["segment"]["current_version_no"] == 2

    loser = edit_segment(client, seg1, text_tokens("نص مختلف تمامًا."), base_version=1)
    assert loser.status_code == 409, loser.text
    payload = loser.json()
    assert payload["code"] == "version_conflict"
    assert payload["current_version_no"] == 2
    assert "Reload" in payload["message"]
    fresh = get_segment(client, seg1["id"])
    assert fresh["target_text"] == "أهلًا {name}! لديك %d رسالة جديدة."
    assert fresh["current_version_no"] == 2
    assert len(fresh["versions"]) == 2

    # Retrying with the fresh version succeeds.
    retry = edit_segment(client, fresh, text_tokens("نص مختلف تمامًا."), base_version=2)
    assert retry.status_code == 200
    assert retry.json()["segment"]["current_version_no"] == 3
    assert retry.json()["segment"]["target_text"] == "نص مختلف تمامًا."


def test_locked_segments_are_read_only(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg4 = segs[4]
    assert seg4["locked"] is True and seg4["editable"] is False
    r = edit_segment(client, seg4, text_tokens("محاولة تعديل."))
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "locked_segment"
    assert r.json()["message"] == "This segment is locked and read-only."
    a = client.post("/api/segments/%d/approve" % seg4["id"], json={"base_version": 1})
    assert a.status_code == 403 and a.json()["code"] == "locked_segment"
    d = client.post(
        "/api/segments/%d/qa/dismiss" % seg4["id"],
        json={"rule_id": "empty_target", "fingerprint": "0" * 32, "reason": "not applicable"},
    )
    assert d.status_code == 409 and d.json()["code"] == "issue_not_found"
    fresh = get_segment(client, seg4["id"])
    assert fresh["target_text"] == "ملاحظة مقفلة"
    assert fresh["current_version_no"] == 1 and fresh["status"] == "pre_translated"
    assert fresh["issues"] == []
    audit = audit_actions(client, doc["id"])
    assert audit["items"][0]["action"] == "document.import"  # no mutation was logged


def test_saving_empty_tokens_sets_untranslated_and_blocks_approval(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg5 = segs[5]
    edited = edit_ok(client, seg5, text_tokens("نص مؤقت."))
    assert edited["status"] == "reviewed" and edited["current_version_no"] == 2
    cleared = edit_ok(client, edited, [])
    assert cleared["target_text"] == "" and cleared["target_tokens"] == []
    assert cleared["status"] == "untranslated"
    assert cleared["current_version_no"] == 3
    assert [v["version_no"] for v in cleared["versions"]] == [1, 2, 3]
    assert cleared["versions"][2]["target_text"] == ""
    assert open_issues(cleared)[0]["rule_id"] == "empty_target"
    r = client.post("/api/segments/%d/approve" % seg5["id"], json={"base_version": 3})
    assert r.status_code == 422
    assert r.json()["code"] == "empty_target"
    assert "empty translation" in r.json()["message"]


# ---------------------------------------------------------------------------
# Approval


def test_approve_is_separate_explicit_and_idempotent(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    r = client.post("/api/segments/%d/approve" % seg1["id"], json={"base_version": 1})
    assert r.status_code == 200, r.text
    approved = r.json()["segment"]
    assert approved["status"] == "approved"
    assert approved["approved_version_no"] == 1
    assert approved["current_version_no"] == 1
    assert approved["approved_by"] == "local-user"
    assert approved["approved_at"].endswith("Z")
    assert len(approved["versions"]) == 1  # approval never bumps the version
    first_approved_at = approved["approved_at"]

    again = client.post("/api/segments/%d/approve" % seg1["id"], json={"base_version": 1})
    assert again.status_code == 200
    assert again.json()["segment"]["approved_at"] == first_approved_at
    assert again.json()["segment"]["status"] == "approved"

    audit = audit_actions(client, doc["id"])
    approvals = [item for item in audit["items"] if item["action"] == "segment.approve"]
    assert len(approvals) == 1
    assert approvals[0]["details"] == {"segment_id": seg1["id"], "version_no": 1}
    assert approvals[0]["segment_id"] == seg1["id"]

    # Approval without a body uses the current version.
    seg7 = segs[7]
    no_body = client.post("/api/segments/%d/approve" % seg7["id"])
    assert no_body.status_code == 200, no_body.text
    assert no_body.json()["segment"]["status"] == "approved"

    # Document counters reflect approvals.
    refreshed = client.get("/api/documents/%d" % doc["id"]).json()["document"]
    assert refreshed["status_counts"]["approved"] == 2
    assert refreshed["status_counts"]["pre_translated"] == 3
    assert refreshed["editable_status_counts"]["approved"] == 2


def test_editing_after_approval_clears_approval_and_returns_to_reviewed(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1 = segs[1]
    approved = client.post("/api/segments/%d/approve" % seg1["id"], json={"base_version": 1}).json()["segment"]
    assert approved["status"] == "approved"

    new_text = "أهلًا {name}! لديك %d رسالة جديدة."
    r = edit_segment(client, approved, text_tokens(new_text), base_version=1)
    assert r.status_code == 200, r.text
    edited = r.json()["segment"]
    assert edited["status"] == "reviewed"
    assert edited["current_version_no"] == 2
    assert edited["approved_version_no"] is None
    assert edited["approved_at"] is None and edited["approved_by"] is None
    # Editing after approval creates a new version number (approval did not).
    assert [v["version_no"] for v in edited["versions"]] == [1, 2]

    audit = audit_actions(client, doc["id"])
    edit_events = [i for i in audit["items"] if i["action"] == "segment.edit"]
    assert len(edit_events) == 1
    assert edit_events[0]["details"]["approval_cleared"] is True
    assert edit_events[0]["details"]["old_version"] == 1
    assert edit_events[0]["details"]["new_version"] == 2

    stale = client.post("/api/segments/%d/approve" % seg1["id"], json={"base_version": 1})
    assert stale.status_code == 409 and stale.json()["code"] == "version_conflict"
    reapproved = client.post("/api/segments/%d/approve" % seg1["id"], json={"base_version": 2})
    assert reapproved.status_code == 200
    assert reapproved.json()["segment"]["approved_version_no"] == 2
    assert reapproved.json()["segment"]["status"] == "approved"


def test_approval_is_blocked_by_open_error_issues(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    # Unit 3 has an open tag_mismatch error.
    seg3 = segs[3]
    assert open_issues(seg3)[0]["rule_id"] == "tag_mismatch"
    r = client.post("/api/segments/%d/approve" % seg3["id"], json={"base_version": 1})
    assert r.status_code == 409, r.text
    payload = r.json()
    assert payload["code"] == "qa_errors"
    assert "error-severity" in payload["message"]
    assert len(payload["issues"]) == 1
    blocking = payload["issues"][0]
    assert set(blocking) == {"rule_id", "rule_title", "message", "fingerprint"}
    assert blocking["rule_id"] == "tag_mismatch"
    assert blocking["rule_title"] == "Inline tag mismatch"
    assert blocking["fingerprint"] == open_issues(seg3)[0]["fingerprint"]
    assert seg3["source_text"] not in blocking["message"]
    fresh = get_segment(client, seg3["id"])
    assert fresh["status"] == "pre_translated" and fresh["approved_version_no"] is None

    # Units 5 and 6 are blocked because they have no target text at all.
    for ordinal in (5, 6):
        seg = segs[ordinal]
        r = client.post("/api/segments/%d/approve" % seg["id"], json={"base_version": 1})
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "empty_target"
    audit = audit_actions(client, doc["id"])
    assert [i for i in audit["items"] if i["action"] == "segment.approve"] == []


def test_approval_base_version_validation(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg2 = segs[2]
    for bad in ("1", 1.0, True, [], {}):
        r = client.post("/api/segments/%d/approve" % seg2["id"], json={"base_version": bad})
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["code"] == "invalid_base_version"
    stale = client.post("/api/segments/%d/approve" % seg2["id"], json={"base_version": 7})
    assert stale.status_code == 409
    assert stale.json()["code"] == "version_conflict"
    assert stale.json()["current_version_no"] == 1
    ok = client.post("/api/segments/%d/approve" % seg2["id"], json={"base_version": 1})
    assert ok.status_code == 200 and ok.json()["segment"]["status"] == "approved"


def test_warnings_do_not_block_approval_and_qa_is_dynamic(make_client):
    client, app, home = make_client()
    pid = create_project(client, "Warnings")["id"]
    data = fx.make_xliff12(
        '      <trans-unit id="w1"><source>You have 3 new messages.</source>'
        "<target>لديك 3 رسائل جديدة.</target></trans-unit>\n"
        '      <trans-unit id="w2"><source>Hello world.</source>'
        "<target>\u200fمرحبا بالعالم.</target></trans-unit>"
    )
    doc = import_ok(client, pid, data, "warnings.xliff")
    segs = list_segments(client, doc["id"], page_size=200)["items"]
    assert [item["ordinal"] for item in segs] == [1, 2]
    assert [i["rule_id"] for i in segs[0]["issues"]] == ["numeral_style"]
    assert [i["rule_id"] for i in segs[1]["issues"]] == ["bidi_controls"]
    assert segs[0]["status"] == "pre_translated" and segs[1]["status"] == "pre_translated"

    # Warning-only segment can be approved; the warning stays open.
    r = client.post("/api/segments/%d/approve" % segs[0]["id"])
    assert r.status_code == 200, r.text
    approved = r.json()["segment"]
    assert approved["status"] == "approved"
    assert approved["issues"][0]["rule_id"] == "numeral_style"
    assert approved["issues"][0]["dismissed"] is False
    assert approved["issue_counts"]["open_warnings"] == 1

    # Error segment is blocked until QA settings change.
    blocked = client.post("/api/segments/%d/approve" % segs[1]["id"])
    assert blocked.status_code == 409 and blocked.json()["code"] == "qa_errors"

    # QA is recomputed from live project settings: relaxing them clears issues
    # and unblocks approval without touching the segment.
    patched = client.patch(
        "/api/projects/%d" % pid,
        json={
            "arabic_profile": {"numerals": "western"},
            "qa_thresholds": {"allow_bidi_controls": True},
            "offline_locked": True,
        },
    )
    assert patched.status_code == 200, patched.text
    fresh0 = get_segment(client, segs[0]["id"])
    fresh1 = get_segment(client, segs[1]["id"])
    assert fresh0["issues"] == [] and fresh0["target_text"] == "لديك 3 رسائل جديدة."
    assert fresh1["issues"] == [] and fresh1["target_text"] == "\u200fمرحبا بالعالم."
    assert fresh1["current_version_no"] == 1
    unblocked = client.post("/api/segments/%d/approve" % segs[1]["id"])
    assert unblocked.status_code == 200 and unblocked.json()["segment"]["status"] == "approved"


# ---------------------------------------------------------------------------
# QA listings and dismissals


def test_qa_listing_filters_and_pagination(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    did = doc["id"]
    base = client.get("/api/documents/%d/qa" % did)
    assert base.status_code == 200
    data = base.json()
    assert data["total"] == 3 and data["page"] == 1 and data["page_size"] == 100 and data["pages"] == 1
    assert [(i["ordinal"], i["rule_id"]) for i in data["items"]] == [
        (3, "tag_mismatch"),
        (5, "empty_target"),
        (6, "empty_target"),
    ]
    first = data["items"][0]
    assert first["segment_db_id"] == segs[3]["id"]
    assert first["unit_id"] == "3" and first["segment_id"] == "1"
    assert first["rule_title"] == "Inline tag mismatch" and first["category"] == "Markup"
    assert first["severity"] == "error" and first["dismissed"] is False
    assert first["dismiss_reason"] is None and first["dismissed_at"] is None
    assert first["details"] == {
        "source_code_tags": 1,
        "target_code_tags": 0,
        "source_tags": {"ph:single": 1},
        "target_tags": {},
    }
    assert data["summary"]["open_errors"] == 3 and data["summary"]["open_issues"] == 3

    def q(**params):
        r = client.get("/api/documents/%d/qa" % did, params=params)
        assert r.status_code == 200, r.text
        return r.json()

    assert q(open_only="true")["total"] == 3
    assert q(severity="error")["total"] == 3
    assert q(severity="warning")["total"] == 0
    assert [i["ordinal"] for i in q(rule_id="empty_target")["items"]] == [5, 6]
    assert q(rule_id="tag_mismatch")["total"] == 1
    assert q(rule_id="empty_target", severity="warning")["total"] == 0
    assert q(dismissed="true")["total"] == 0
    assert q(dismissed="false")["total"] == 3
    paged = q(page_size=2, page=2)
    assert paged["total"] == 3 and paged["pages"] == 2 and paged["page"] == 2
    assert [(i["ordinal"], i["rule_id"]) for i in paged["items"]] == [(6, "empty_target")]
    assert q(page=3, page_size=2)["items"] == []
    for params in ({"severity": "critical"}, {"page": 0}, {"page_size": 0}, {"page_size": 501}):
        bad = client.get("/api/documents/%d/qa" % did, params=params)
        assert bad.status_code == 422, (params, bad.text)
    assert client.get("/api/documents/99999/qa").status_code == 404


def test_dismissal_requires_reason_fingerprint_and_rule(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg3 = segs[3]
    issue = issue_for(seg3, "tag_mismatch")
    fp = issue["fingerprint"]
    url = "/api/segments/%d/qa/dismiss" % seg3["id"]

    # Reason validation.
    for reason in (None, "", "no", "  a ", "x" * 501, 123, ["reason"]):
        r = client.post(url, json={"rule_id": "tag_mismatch", "fingerprint": fp, "reason": reason})
        assert r.status_code == 422, (reason, r.text)
        assert r.json()["code"] == "validation_error"
    # rule_id / fingerprint validation.
    bad_bodies = [
        ({"rule_id": "", "fingerprint": fp, "reason": "valid reason"}, "invalid_rule_id"),
        ({"rule_id": 5, "fingerprint": fp, "reason": "valid reason"}, "invalid_rule_id"),
        ({"rule_id": "x" * 81, "fingerprint": fp, "reason": "valid reason"}, "invalid_rule_id"),
        ({"fingerprint": fp, "reason": "valid reason"}, "invalid_rule_id"),
        ({"rule_id": "tag_mismatch", "fingerprint": "", "reason": "valid reason"}, "invalid_fingerprint"),
        ({"rule_id": "tag_mismatch", "fingerprint": "a" * 65, "reason": "valid reason"}, "invalid_fingerprint"),
        ({"rule_id": "tag_mismatch", "reason": "valid reason"}, "invalid_fingerprint"),
        ({"rule_id": "tag_mismatch", "fingerprint": 7, "reason": "valid reason"}, "invalid_fingerprint"),
    ]
    for body, code in bad_bodies:
        r = client.post(url, json=body)
        assert r.status_code == 422, (body, r.text)
        assert r.json()["code"] == code
    # Current issues only: stale fingerprint or other rule.
    for body in (
        {"rule_id": "tag_mismatch", "fingerprint": "0" * 32, "reason": "valid reason"},
        {"rule_id": "empty_target", "fingerprint": fp, "reason": "valid reason"},
    ):
        r = client.post(url, json=body)
        assert r.status_code == 409, (body, r.text)
        assert r.json()["code"] == "issue_not_found"
    # Nothing was dismissed by any failed attempt.
    fresh = get_segment(client, seg3["id"])
    assert fresh["issues"][0]["dismissed"] is False
    assert [i for i in audit_actions(client, doc["id"])["items"] if i["action"] == "qa.dismiss"] == []


def test_dismissal_persists_until_target_content_changes(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg3 = segs[3]
    did = doc["id"]
    rule_id = "tag_mismatch"
    fp = issue_for(seg3, rule_id)["fingerprint"]
    reason = "  Tag is intentionally source-only in this template  "

    r = client.post(
        "/api/segments/%d/qa/dismiss" % seg3["id"],
        json={"rule_id": rule_id, "fingerprint": fp, "reason": reason},
    )
    assert r.status_code == 200, r.text
    updated = r.json()["segment"]
    item = issue_for(updated, rule_id)
    assert item["dismissed"] is True
    assert item["dismiss_reason"] == reason.strip()
    assert item["dismissed_at"].endswith("Z")
    assert item["fingerprint"] == fp
    assert updated["issue_counts"] == {"open": 0, "open_errors": 0, "open_warnings": 0, "dismissed": 1}
    assert updated["qa_summary"]["open_errors"] == 2
    assert updated["qa_summary"]["dismissed_issues"] == 1
    assert updated["qa_summary"]["dismissed_errors"] == 1
    assert updated["current_version_no"] == 1  # dismissal never edits/locks the content

    # Re-dismissing is idempotent.
    again = client.post(
        "/api/segments/%d/qa/dismiss" % seg3["id"],
        json={"rule_id": rule_id, "fingerprint": fp, "reason": "second reason"},
    )
    assert again.status_code == 200
    assert issue_for(again.json()["segment"], rule_id)["dismiss_reason"] == reason.strip()
    dismiss_events = [i for i in audit_actions(client, did)["items"] if i["action"] == "qa.dismiss"]
    assert len(dismiss_events) == 1
    assert dismiss_events[0]["details"] == {
        "segment_id": seg3["id"],
        "rule_id": rule_id,
        "fingerprint": fp,
    }
    assert dismiss_events[0]["segment_id"] == seg3["id"]

    # Listings reflect the dismissal.
    def q(**params):
        return client.get("/api/documents/%d/qa" % did, params=params).json()

    assert [(i["ordinal"], i["rule_id"]) for i in q(open_only="true")["items"]] == [
        (5, "empty_target"),
        (6, "empty_target"),
    ]
    dismissed_only = q(dismissed="true")
    assert [(i["ordinal"], i["rule_id"]) for i in dismissed_only["items"]] == [(3, "tag_mismatch")]
    assert dismissed_only["items"][0]["dismiss_reason"] == reason.strip()
    assert q(dismissed="false")["total"] == 2
    assert q(severity="error", open_only="true")["total"] == 2

    def ordinals(**params):
        return [i["ordinal"] for i in list_segments(client, did, page_size=200, **params)["items"]]

    assert ordinals(qa="dismissed") == [3]
    assert ordinals(qa="errors") == [5, 6]
    assert ordinals(qa="issues") == [5, 6]
    assert ordinals(qa="clean") == [1, 2, 3, 4, 7]
    assert ordinals(qa="all") == [1, 2, 3, 4, 5, 6, 7]

    # The dismissed error no longer blocks approval.
    approved = client.post("/api/segments/%d/approve" % seg3["id"], json={"base_version": 1})
    assert approved.status_code == 200, approved.text
    assert approved.json()["segment"]["status"] == "approved"

    # Editing the target text changes the QA fingerprint: the old dismissal
    # no longer applies and the error is open again.
    edited = edit_ok(client, updated, text_tokens("وسم في المصدر فقط، بصياغة منقحة."))
    assert edited["current_version_no"] == 2 and edited["status"] == "reviewed"
    reopened = issue_for(edited, rule_id)
    assert reopened["dismissed"] is False
    assert reopened["fingerprint"] != fp
    assert reopened["dismiss_reason"] is None and reopened["dismissed_at"] is None
    assert edited["qa_summary"]["open_errors"] == 3
    assert edited["qa_summary"]["dismissed_issues"] == 0
    assert q(dismissed="true")["total"] == 0
    assert ordinals(qa="dismissed") == []

    blocked = client.post("/api/segments/%d/approve" % seg3["id"], json={"base_version": 2})
    assert blocked.status_code == 409 and blocked.json()["code"] == "qa_errors"
    assert blocked.json()["issues"][0]["rule_id"] == rule_id
    assert blocked.json()["issues"][0]["fingerprint"] == reopened["fingerprint"]

    # A new dismissal for the new fingerprint works again.
    redismissed = client.post(
        "/api/segments/%d/qa/dismiss" % seg3["id"],
        json={"rule_id": rule_id, "fingerprint": reopened["fingerprint"], "reason": "Still source-only"},
    )
    assert redismissed.status_code == 200
    assert issue_for(redismissed.json()["segment"], rule_id)["dismissed"] is True
    assert redismissed.json()["segment"]["target_text"] == "وسم في المصدر فقط، بصياغة منقحة."
    assert len([i for i in audit_actions(client, did)["items"] if i["action"] == "qa.dismiss"]) == 2


def test_dismissing_empty_target_does_not_override_empty_approval_guard(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg6 = segs[6]
    fp = issue_for(seg6, "empty_target")["fingerprint"]
    r = client.post(
        "/api/segments/%d/qa/dismiss" % seg6["id"],
        json={"rule_id": "empty_target", "fingerprint": fp, "reason": "Will be filled in later"},
    )
    assert r.status_code == 200, r.text
    seg = r.json()["segment"]
    assert issue_for(seg, "empty_target")["dismissed"] is True
    # Units 3 (tag mismatch) and 5 (empty target) still have open errors.
    assert seg["qa_summary"]["open_errors"] == 2
    assert seg["qa_summary"]["dismissed_issues"] == 1
    blocked = client.post("/api/segments/%d/approve" % seg6["id"], json={"base_version": 1})
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "empty_target"


# ---------------------------------------------------------------------------
# Concurrency


def test_concurrent_edits_of_same_base_version_only_one_wins(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg1_id = segs[1]["id"]
    doc_id = doc["id"]
    session_factory = app.state.session_factory
    barrier = threading.Barrier(2)

    def worker(label):
        session = session_factory()
        try:
            document = session.get(Document, doc_id)
            project = session.get(Project, pid)
            segment = session.get(Segment, seg1_id)
            tokens = text_tokens("نص العامل %s." % label)
            barrier.wait(timeout=10)
            try:
                changed_segment, changed = qa_service.edit_segment(
                    session, document, segment, project, 1, tokens
                )
                return ("ok", changed, changed_segment.target_text)
            except ConflictError as exc:
                return ("conflict", exc.code, None)
            except Exception as exc:  # pragma: no cover - surfaced in assertion
                return ("error", type(exc).__name__, str(exc))
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, label) for label in ("A", "B")]
        results = [f.result(timeout=30) for f in futures]

    successes = [r for r in results if r[0] == "ok"]
    conflicts = [r for r in results if r[0] == "conflict"]
    assert len(successes) == 1, results
    assert len(conflicts) == 1, results
    assert successes[0][1] is True
    assert conflicts[0][1] == "version_conflict"

    session = session_factory()
    try:
        row = session.get(Segment, seg1_id)
        assert row.current_version_no == 2
        assert row.status == "reviewed"
        assert row.target_text == successes[0][2]
        version_rows = (
            session.query(SegmentVersion)
            .filter(SegmentVersion.segment_id == seg1_id, SegmentVersion.version_no == 2)
            .all()
        )
        assert len(version_rows) == 1
        assert version_rows[0].target_text == successes[0][2]
    finally:
        session.close()
    edit_events = [i for i in audit_actions(client, doc_id)["items"] if i["action"] == "segment.edit"]
    assert len(edit_events) == 1


# ---------------------------------------------------------------------------
# Audit trail


def test_audit_trail_has_only_ids_counts_and_hashes(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    did = doc["id"]
    marker_text = "أهلًا {name}! لديك %d رسالة جديدة."
    edit_ok(client, segs[1], text_tokens(marker_text))
    assert client.post("/api/segments/%d/approve" % segs[1]["id"], json={"base_version": 2}).status_code == 200
    fp = issue_for(segs[3], "tag_mismatch")["fingerprint"]
    reason = "Private reviewer rationale 98765"
    assert client.post(
        "/api/segments/%d/qa/dismiss" % segs[3]["id"],
        json={"rule_id": "tag_mismatch", "fingerprint": fp, "reason": reason},
    ).status_code == 200
    assert client.post("/api/documents/%d/exports" % did).status_code == 201
    for kind in ("html", "csv", "xlsx"):
        assert client.post("/api/documents/%d/reports" % did, json={"kind": kind}).status_code == 201

    audit = audit_actions(client, did)
    assert audit["total"] == 8 and len(audit["items"]) == 8 and audit["pages"] == 1
    actions = [item["action"] for item in audit["items"]]
    # Newest first.
    assert actions == [
        "report.create",
        "report.create",
        "report.create",
        "document.export",
        "qa.dismiss",
        "segment.approve",
        "segment.edit",
        "document.import",
    ]
    for item in audit["items"]:
        assert set(item) == {
            "id", "action", "project_id", "document_id", "segment_id", "actor", "details", "created_at"
        }
        assert item["project_id"] == pid and item["document_id"] == did
        assert item["actor"] == "local-user"
        assert isinstance(item["details"], dict)
        assert item["created_at"].endswith("Z")
    by_action = {}
    for item in audit["items"]:
        by_action.setdefault(item["action"], []).append(item["details"])
    assert set(by_action["report.create"][0]) == {"report_id", "kind", "issue_count", "byte_size"}
    assert {d["kind"] for d in by_action["report.create"]} == {"html", "csv", "xlsx"}
    assert set(by_action["document.export"][0]) == {
        "export_id", "byte_size", "sha256_prefix", "edited_segment_count", "byte_identical"
    }
    assert by_action["document.export"][0]["byte_identical"] is False
    assert by_action["document.export"][0]["edited_segment_count"] == 1
    assert by_action["segment.approve"][0] == {"segment_id": segs[1]["id"], "version_no": 2}
    assert by_action["qa.dismiss"][0] == {
        "segment_id": segs[3]["id"], "rule_id": "tag_mismatch", "fingerprint": fp
    }
    assert set(by_action["document.import"][0]) == {
        "document_id", "segment_count", "editable_segment_count", "locked_unit_count",
        "format_label", "byte_size", "sha256_prefix",
    }

    # No private text (source, target, dismissal reason, placeholder content)
    # appears anywhere in the audit trail.
    import json as _json

    serialized = _json.dumps(audit, ensure_ascii=False)
    for secret in (
        "Welcome",
        "مرحبًا",
        "Settings",
        "الإعدادات",
        "وحدة",
        reason,
        "Private reviewer",
        "Markup",
    ):
        assert secret not in serialized

    # Pagination on the audit endpoint.
    page2 = client.get("/api/documents/%d/audit" % did, params={"page": 2, "page_size": 3})
    assert page2.status_code == 200
    p2 = page2.json()
    assert p2["total"] == 8 and p2["pages"] == 3 and len(p2["items"]) == 3
    assert [i["id"] for i in p2["items"]] == sorted((i["id"] for i in audit["items"][3:6]), reverse=True)
    for params in ({"page": 0}, {"page_size": 0}, {"page_size": 201}):
        assert client.get("/api/documents/%d/audit" % did, params=params).status_code == 422
    assert client.get("/api/documents/99999/audit").status_code == 404


def test_versions_history_records_each_edit_not_approval_or_dismissal(make_client):
    client, app, home = make_client()
    pid, doc, segs = setup_rich(client)
    seg5 = segs[5]
    v1 = edit_ok(client, seg5, text_tokens("النسخة الأولى."))
    approved = client.post("/api/segments/%d/approve" % seg5["id"], json={"base_version": 2})
    assert approved.status_code == 200
    v2 = edit_ok(client, approved.json()["segment"], text_tokens("النسخة الثانية."))
    assert [v["version_no"] for v in v2["versions"]] == [1, 2, 3]
    assert [v["action"] for v in v2["versions"]] == ["import", "edit", "edit"]
    assert [v["target_text"] for v in v2["versions"]] == ["", "النسخة الأولى.", "النسخة الثانية."]
    assert v2["versions"][1]["target_tokens"] == text_tokens("النسخة الأولى.")
    assert v2["approved_version_no"] is None and v2["status"] == "reviewed"
    assert v2["current_version_no"] == 3
