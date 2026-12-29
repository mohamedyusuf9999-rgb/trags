"""Small API helpers shared by tests."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient


def create_project(client: TestClient, name: str = "Test Project", **extra: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {"name": name}
    body.update(extra)
    response = client.post("/api/projects", json=body)
    assert response.status_code == 201, response.text
    return response.json()["project"]


def upload(
    client: TestClient,
    project_id: int,
    data: bytes,
    filename: str = "sample.xliff",
    content_type: str = "application/xliff+xml",
):
    return client.post(
        f"/api/projects/{project_id}/documents",
        files={"file": (filename, data, content_type)},
    )


def import_ok(
    client: TestClient,
    project_id: int,
    data: bytes,
    filename: str = "sample.xliff",
) -> Dict[str, Any]:
    response = upload(client, project_id, data, filename)
    assert response.status_code in (200, 201), response.text
    payload = response.json()
    assert payload["created"] is True, payload
    return payload["document"]


def get_segment(client: TestClient, segment_id: int) -> Dict[str, Any]:
    response = client.get(f"/api/segments/{segment_id}")
    assert response.status_code == 200, response.text
    return response.json()["segment"]


def list_segments(
    client: TestClient, document_id: int, **params: Any
) -> Dict[str, Any]:
    response = client.get(f"/api/documents/{document_id}/segments", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def segments_by_unit(client: TestClient, document_id: int) -> Dict[str, Dict[str, Any]]:
    """Return {unit_id: detail} for every segment (with tokens and issues)."""
    listing = list_segments(client, document_id, page_size=200, include_tokens="true")
    out: Dict[str, Dict[str, Any]] = {}
    for item in listing["items"]:
        out[item["unit_id"]] = get_segment(client, item["id"])
    return out


def find_segment(listing: Dict[str, Any], unit_id: str, segment_id: Optional[str] = None) -> Dict[str, Any]:
    for item in listing["items"]:
        if item["unit_id"] == unit_id and (segment_id is None or item["segment_id"] == segment_id):
            return item
    raise AssertionError("segment not found: %s / %s" % (unit_id, segment_id))


def text_tokens(text: str) -> List[Dict[str, Any]]:
    return [{"kind": "text", "text": text}]


def tokens_with_replaced_text(tokens: List[Dict[str, Any]], new_text: str) -> List[Dict[str, Any]]:
    """Keep every original tag token in order and replace only the text runs."""
    out: List[Dict[str, Any]] = []
    inserted = False
    for token in tokens:
        if token.get("kind") == "text":
            if not inserted:
                out.append({"kind": "text", "text": new_text})
                inserted = True
        else:
            out.append(token)
    if not inserted:
        out.append({"kind": "text", "text": new_text})
    return out


def tag_tokens(tokens: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [token for token in tokens if token.get("kind") == "tag"]


def edit_segment(
    client: TestClient,
    segment: Dict[str, Any],
    tokens: List[Dict[str, Any]],
    base_version: Optional[int] = None,
):
    version = segment["current_version_no"] if base_version is None else base_version
    return client.put(
        f"/api/segments/{segment['id']}",
        json={"base_version": version, "target_tokens": tokens},
    )


def edit_ok(
    client: TestClient,
    segment: Dict[str, Any],
    tokens: List[Dict[str, Any]],
) -> Dict[str, Any]:
    response = edit_segment(client, segment, tokens)
    assert response.status_code == 200, response.text
    return response.json()["segment"]


def open_issues(segment: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [issue for issue in segment["issues"] if not issue["dismissed"]]


def issue_for(segment: Dict[str, Any], rule_id: str) -> Dict[str, Any]:
    for issue in segment["issues"]:
        if issue["rule_id"] == rule_id:
            return issue
    raise AssertionError("issue %s not found in %s" % (rule_id, [i["rule_id"] for i in segment["issues"]]))
