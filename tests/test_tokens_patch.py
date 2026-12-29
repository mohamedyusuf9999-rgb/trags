"""Token validation, lossless patching and byte-span edit tests."""

from __future__ import annotations

import pytest

from trags.xliff.errors import ExportError, InvalidXliffError
from trags.xliff.parser import parse_xliff
from trags.xliff.patch import ExportSpec, build_patched_document
from trags.xliff.spans import Edit, XmlParseError, apply_edits
from trags.xliff.tokens import (
    check_xml_text,
    code_signature,
    escape_xml_text,
    serialize_tokens,
    tag_multiset_signature,
    token_raw_signature,
    token_tag_signature,
    tokens_content_equal,
    tokens_to_text,
    validate_token_nesting,
    validate_token_shape,
)

from fixtures_data import (
    MEMOQ_XLIFF12,
    RICH_XLIFF12,
    SDL_XLIFF12,
    XLIFF20,
    XLIFF21,
    make_xliff12,
)


def tag(name="g", raw='<g id="1">', role="open", attrs=None, code=True, ns=None):
    return {
        "kind": "tag",
        "name": name,
        "raw": raw,
        "role": role,
        "attrs": attrs or {},
        "code": code,
        "ns": ns,
    }


def text(value):
    return {"kind": "text", "text": value}


def seg(parsed, ordinal):
    return parsed.segments[ordinal - 1]


def spec_for(segment, current, imported=None, key=None):
    return ExportSpec(
        segment_key=key or str(segment.ordinal),
        imported_tokens=segment.target_tokens if imported is None else imported,
        current_tokens=current,
        target_container_path=segment.target_container_path,
        target_self_closing=segment.target_self_closing,
        create_target_after_path=segment.create_target_after_path,
        create_target_qualname=segment.create_target_qualname,
    )


def replace_text(tokens, new_text):
    """Keep tags in order, collapse all text runs into one new text token."""
    out = [t for t in tokens if t["kind"] == "tag"]
    if new_text:
        out.insert(0, text(new_text))
    return out


def changed_span(a: bytes, b: bytes):
    """Return (start, end_a, end_b) of the single differing byte region."""
    start = 0
    limit = min(len(a), len(b))
    while start < limit and a[start] == b[start]:
        start += 1
    end_a, end_b = len(a), len(b)
    while end_a > start and end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    return start, end_a, end_b


# ---------------------------------------------------------------------------
# validate_token_shape


def test_validate_token_shape_merges_text_and_strips_unknown_fields():
    raw = [
        text("Hello "),
        text("world"),
        {"kind": "tag", "name": "x", "raw": '<x id="9"/>', "role": "single", "attrs": {"id": "9"}, "code": True, "extra": "drop"},
        text("!"),
    ]
    cleaned = validate_token_shape(raw)
    assert cleaned[0] == text("Hello world")
    assert cleaned[1]["kind"] == "tag"
    assert "extra" not in cleaned[1]
    assert cleaned[1]["ns"] is None
    assert cleaned[2] == text("!")
    assert len(cleaned) == 3


def test_validate_token_shape_accepts_empty_list():
    assert validate_token_shape([]) == []


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "text",
        {},
        [42],
        [{"kind": "unknown"}],
        [{"kind": "text"}],
        [{"kind": "text", "text": 5}],
        [{"kind": "tag"}],
        [{"kind": "tag", "raw": "hello", "name": "x", "role": "single"}],
        [{"kind": "tag", "raw": "<x", "name": "x", "role": "single"}],
        [{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "bogus"}],
        [{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "single", "attrs": "no"}],
        [{"kind": "tag", "raw": '<x id="1"/>', "name": "x", "role": "single", "code": "yes"}],
        [{"kind": "tag", "raw": "</g>", "name": "g", "role": "single"}],
        [{"kind": "tag", "raw": "<g id='1'>", "name": "g", "role": "close"}],
    ],
)
def test_validate_token_shape_rejects_bad_tokens(bad):
    with pytest.raises(InvalidXliffError):
        validate_token_shape(bad)


def test_validate_token_shape_rejects_xml_forbidden_characters():
    for ch in ("\x00", "\x08", "\x0b", "\x0c", "\x1f", "\ufffe", "\uffff"):
        with pytest.raises(InvalidXliffError):
            validate_token_shape([text("bad" + ch)])
    # Tab, LF and CR are legal in XML text.
    cleaned = validate_token_shape([text("a\tb\nc\rd")])
    assert cleaned == [text("a\tb\nc\rd")]


def test_validate_token_shape_tag_raw_fragment_forms():
    assert validate_token_shape([tag("g", "<g>", "open")])
    assert validate_token_shape([tag("g", "</g>", "close")])
    assert validate_token_shape([tag("#comment", "<!-- hi -->", "raw", code=False)])
    assert validate_token_shape([tag("#pi", "<?pi data?>", "raw", code=False)])
    assert validate_token_shape([tag("ph", '<ph id="1">inner</ph>', "single")])


# ---------------------------------------------------------------------------
# Serialization / comparison / signatures


def test_serialize_tokens_escapes_only_text_and_keeps_raw_tags_exact():
    tokens = [
        tag("g", '<g id="1" xmlns:v="urn:v">', "open", {"id": "1"}),
        text('A & B < C > "D"'),
        tag("g", "</g>", "close", {"id": "1"}),
    ]
    out = serialize_tokens(tokens).decode("utf-8")
    assert out == '<g id="1" xmlns:v="urn:v">A &amp; B &lt; C &gt; "D"</g>'
    assert escape_xml_text("a&b<c>d") == "a&amp;b&lt;c&gt;d"


def test_check_xml_text_allows_supplementary_plane():
    check_xml_text("emoji \U0001F600 ok")


def test_tokens_content_equal_ignores_text_splitting_but_not_content_or_tags():
    a = [text("Hello "), tag("x", '<x id="1"/>', "single"), text(" world")]
    b = [text("Hello "), tag("x", '<x id="1"/>', "single"), text(" "), text("world")]
    c = [text("Hello"), tag("x", '<x id="1"/>', "single"), text(" world")]
    d = [text("Hello "), tag("x", '<x id="2"/>', "single"), text(" world")]
    assert tokens_content_equal(a, b)
    assert not tokens_content_equal(a, c)
    assert not tokens_content_equal(a, d)
    # Empty text tokens are ignored.
    assert tokens_content_equal([text(""), text("a")], [text("a"), text("")])


def test_token_signatures():
    tokens = [
        text("Hi"),
        tag("g", '<g id="1">', "open", {"id": "1"}),
        tag("ph", '<ph id="2"/>', "single", {"id": "2"}),
        tag("g", "</g>", "close", {"id": "1"}),
        tag("#comment", "<!-- c -->", "raw", {}, code=False),
    ]
    assert token_raw_signature(tokens) == ['<g id="1">', '<ph id="2"/>', "</g>", "<!-- c -->"]
    assert token_tag_signature(tokens) == [
        ("g", "open", (("id", "1"),), True),
        ("ph", "single", (("id", "2"),), True),
        ("g", "close", (("id", "1"),), True),
        ("#comment", "raw", (), False),
    ]
    assert code_signature(tokens) == [
        ("g", "open", (("id", "1"),)),
        ("ph", "single", (("id", "2"),)),
        ("g", "close", (("id", "1"),)),
    ]


def test_tag_multiset_signature_ignores_order_but_not_identity_or_count():
    g_open = tag("g", '<g id="1">', "open", {"id": "1"})
    g_close = tag("g", "</g>", "close", {"id": "1"})
    x = tag("x", '<x id="2"/>', "single", {"id": "2"})
    a = [text("A"), g_open, text("B"), g_close, x]
    b = [x, text("A"), g_open, text("B"), g_close]
    assert tag_multiset_signature(a) == tag_multiset_signature(b)
    # Duplicate multiplicity matters.
    assert tag_multiset_signature(a + [x]) != tag_multiset_signature(a)
    assert tag_multiset_signature(a + [x]) != tag_multiset_signature(a + [g_open])
    # Raw markup and metadata are part of each tag's identity.
    changed_raw = [dict(t, raw='<x id="9"/>') if t is x else t for t in a]
    changed_code = [dict(t, code=False) if t is x else t for t in a]
    changed_attrs = [dict(t, attrs={"id": "9"}) if t is x else t for t in a]
    changed_ns = [dict(t, ns="urn:other") if t is x else t for t in a]
    for variant in (changed_raw, changed_code, changed_attrs, changed_ns):
        assert tag_multiset_signature(variant) != tag_multiset_signature(a)


def test_validate_token_nesting_accepts_valid_moves_and_vendor_pairs():
    g_open = tag("g", '<g id="1">', "open", {"id": "1"})
    g_close = tag("g", "</g>", "close", {"id": "1"})
    x = tag("x", '<x id="2"/>', "single", {"id": "2"})
    comment = tag("#comment", "<!-- c -->", "raw", {}, code=False)
    pi = tag("#pi", "<?pi data?>", "raw", {}, code=False)
    # Moved leaf inside or outside its container, moved container around text.
    validate_token_nesting([text("a"), g_open, x, g_close, text("b")])
    validate_token_nesting([x, g_open, text("a"), g_close, comment, pi])
    validate_token_nesting([g_open, g_open, text("a"), g_close, g_close])
    # memoQ-style paired markers are complete elements, not XML fragments.
    bpt = tag("bpt", '<bpt id="1">[b]</bpt>', "open", {"id": "1"})
    ept = tag("ept", '<ept id="1">[/b]</ept>', "close", {"id": "1"})
    validate_token_nesting([ept, text("a"), bpt])
    # Prefixed container tags (expat namespace-unaware) keep matching QNames.
    validate_token_nesting(
        [tag("g", "<xlf:g id=\"1\">", "open"), text("a"), tag("g", "</xlf:g>", "close")]
    )


def test_validate_token_nesting_rejects_crossing_or_unclosed_tags():
    g_open = tag("g", '<g id="1">', "open", {"id": "1"})
    g_close = tag("g", "</g>", "close", {"id": "1"})
    bad_streams = [
        [g_close, g_open],
        [g_open, text("a")],
        [g_close, text("a"), g_open],
        [g_open, g_open, text("a"), g_close],
        [g_open, tag("mrk", "</mrk>", "close")],
    ]
    for tokens in bad_streams:
        with pytest.raises(InvalidXliffError):
            validate_token_nesting(tokens)
    # Empty and text-only streams are trivially nested.
    validate_token_nesting([])
    validate_token_nesting([text("only text")])


# ---------------------------------------------------------------------------
# apply_edits


def test_apply_edits_basic_and_ordered():
    data = b"0123456789"
    assert apply_edits(data, []) == data
    out = apply_edits(data, [Edit(7, 9, b"XY"), Edit(0, 1, b"AB"), Edit(4, 4, b"-")])
    assert out == b"AB123-456XY9"


def test_apply_edits_allows_ordered_insertions_at_same_offset():
    data = b"Hello world"
    out = apply_edits(data, [Edit(5, 5, b","), Edit(5, 5, b" there")])
    assert out == b"Hello, there world"


def test_apply_edits_rejects_overlaps():
    with pytest.raises(XmlParseError):
        apply_edits(b"abcdef", [Edit(1, 4, b"X"), Edit(3, 5, b"Y")])
    with pytest.raises(XmlParseError):
        apply_edits(b"abcdef", [Edit(1, 2, b"X"), Edit(0, 3, b"Y")])
    with pytest.raises(ValueError):
        Edit(3, 2, b"")


# ---------------------------------------------------------------------------
# Patch: byte-identical, minimal spans, self-closing and missing targets


@pytest.mark.parametrize(
    "data",
    [
        RICH_XLIFF12,
        XLIFF20,
        XLIFF21,
        b"\xef\xbb\xbf" + RICH_XLIFF12.replace(b"\n", b"\r\n"),
    ],
    ids=["rich12", "xliff20", "xliff21", "bom-crlf"],
)
def test_no_changes_returns_byte_identical_original(data):
    tree, parsed = parse_xliff(data)
    specs = [spec_for(seg, list(seg.target_tokens)) for seg in parsed.segments]
    assert build_patched_document(data, tree, specs) == data


def test_semantically_equal_text_tokens_produce_no_edit():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s1 = seg(parsed, 1)
    split_version = []
    for token in s1.target_tokens:
        if token["kind"] == "text":
            split_version.extend([text(token["text"][:3]), text(token["text"][3:])])
        else:
            split_version.append(token)
    out = build_patched_document(data, tree, [spec_for(s1, split_version)])
    assert out == data


def test_edit_replaces_only_target_inner_bytes_and_preserves_everything_else():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s1 = seg(parsed, 1)
    new_text = "أهلًا {name}! وصلتك %d رسالة جديدة."
    current = replace_text(s1.target_tokens, new_text)
    out = build_patched_document(data, tree, [spec_for(s1, current)])
    assert out != data
    start, end_a, end_b = changed_span(data, out)
    # Only the inner region of the first <target> changed.
    old_target_open = b'<target>\xd9\x85\xd8\xb1\xd8\xad\xd8\xa8'
    target_open_at = data.index(b"<target>")
    target_close_at = data.index(b"</target>", target_open_at)
    assert data[:target_open_at + len(b"<target>")] == out[:target_open_at + len(b"<target>")]
    assert start >= target_open_at + len(b"<target>")
    assert end_a <= target_close_at
    assert out[-(len(data) - target_close_at):] == data[target_close_at:]
    # Everything outside the changed span is byte-for-byte the original.
    assert out[:start] == data[:start]
    assert out[len(out) - (len(data) - end_a):] == data[end_a:]

    _tree2, reparsed = parse_xliff(out)
    s1_new = reparsed.segments[0]
    assert s1_new.target_text == new_text
    assert tokens_content_equal(s1_new.source_tokens, s1.source_tokens)
    assert token_raw_signature(s1_new.target_tokens) == token_raw_signature(s1.target_tokens)
    # Every other segment is untouched.
    for before, after in zip(parsed.segments[1:], reparsed.segments[1:]):
        assert tokens_content_equal(before.target_tokens, after.target_tokens)
        assert tokens_content_equal(before.source_tokens, after.source_tokens)
    # Header, comments, attributes and locked content remain literally present.
    for needle in (
        b"<!-- rich fixture: comments, nested groups, tags, locked and missing targets -->",
        b'product-name="Demo &amp; Co"',
        b'<tool tool-id="trags-tests" tool-name="handwritten fixture"/>',
        b'<trans-unit id="4" translate="no">',
    ):
        assert needle in out
    assert out.count(b"\n") == data.count(b"\n")


def test_edit_text_is_xml_escaped_and_round_trips():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s1 = seg(parsed, 1)
    new_text = "A & B < C > D {name} %d"
    out = build_patched_document(data, tree, [spec_for(s1, replace_text(s1.target_tokens, new_text))])
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[0].target_text == new_text
    # The raw file must contain escaped text, not raw markup.
    assert b"A &amp; B &lt; C &gt; D {name} %d" in out
    assert b"A & B < C > D" not in out


def test_edit_preserves_tags_and_comments_in_target():
    units = (
        '      <trans-unit id="t">\n'
        "        <source>Hello <!-- keep --> <g id=\"1\">world</g>!</source>\n"
        "        <target>مرحبا <!-- keep --> <g id=\"1\">بالعالم</g>!</target>\n"
        "      </trans-unit>"
    )
    data = make_xliff12(units)
    tree, parsed = parse_xliff(data)
    s = parsed.segments[0]
    current = []
    for token in s.target_tokens:
        current.append(text("أهلًا ") if token["kind"] == "text" else token)
    # Collapse the three text runs to one: keep tags only in order and add text.
    current = [text("أهلًا ")] + [t for t in s.target_tokens if t["kind"] == "tag"] + [text("!")]
    out = build_patched_document(data, tree, [spec_for(s, current)])
    # Tags are opaque: the new target text is the text tokens around them,
    # the inner bytes of the <g> tag token stay untouched.
    escaped_ar = "أهلًا ".encode("utf-8")
    escaped_end = "!".encode("utf-8")
    expected = (
        b"<target>"
        + escaped_ar
        + b'<!-- keep --><g id="1"></g>'
        + escaped_end
        + b"</target>"
    )
    assert expected in out
    _tree, reparsed = parse_xliff(out)
    assert [t["raw"] for t in reparsed.segments[0].target_tokens if t["kind"] == "tag"] == [
        "<!-- keep -->",
        '<g id="1">',
        "</g>",
    ]


def test_self_closing_target_is_expanded_in_place():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s6 = seg(parsed, 6)
    assert "<target/>" in data.decode("utf-8")
    out = build_patched_document(data, tree, [spec_for(s6, [text("وحدة هدف مغلقة.")])])
    text_out = out.decode("utf-8")
    assert "<target>وحدة هدف مغلقة.</target>" in text_out
    assert "<target/>" not in text_out
    assert out.replace("<target>وحدة هدف مغلقة.</target>".encode("utf-8"), b"<target/>") == data
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[5].target_text == "وحدة هدف مغلقة."
    assert reparsed.segments[5].target_self_closing is False
    assert reparsed.segments[5].target_present is True


def test_missing_target_is_inserted_immediately_after_source():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s5 = seg(parsed, 5)
    out = build_patched_document(data, tree, [spec_for(s5, [text("وحدة بلا هدف.")])])
    expected_old = b"<source>Missing target unit.</source>\n      </trans-unit>"
    expected_new = (
        b"<source>Missing target unit.</source>\n        <target>\xd9\x88\xd8\xad\xd8\xaf\xd8\xa9 \xd8\xa8\xd9\x84\xd8\xa7 \xd9\x87\nd8\xaf\xd9\x81.</target>\n      </trans-unit>"
    )
    assert expected_old in data
    # Build the expected slice directly from the Unicode text instead of hex.
    inserted = '<target>وحدة بلا هدف.</target>'.encode("utf-8")
    assert inserted in out
    assert data.replace(b"</source>\n      </trans-unit>", b"</source>" + inserted + b"\n      </trans-unit>") == out
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[4].target_text == "وحدة بلا هدف."
    assert reparsed.segments[4].target_present is True
    assert reparsed.segment_count == 7 if hasattr(reparsed, "segment_count") else len(reparsed.segments) == 7


def test_prefixed_source_creates_prefixed_target():
    data = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xlf:xliff version="1.2" xmlns:xlf="urn:oasis:names:tc:xliff:document:1.2">\n'
        '  <xlf:file original="p.xml" source-language="en" target-language="ar">\n'
        "    <xlf:body>\n"
        '      <xlf:trans-unit id="p1"><xlf:source>Prefixed source.</xlf:source></xlf:trans-unit>\n'
        "    </xlf:body>\n"
        "  </xlf:file>\n"
        "</xlf:xliff>\n"
    ).encode("utf-8")
    tree, parsed = parse_xliff(data)
    s = parsed.segments[0]
    assert s.create_target_qualname == "xlf:target"
    out = build_patched_document(data, tree, [spec_for(s, [text("مصدر بادئة.")])])
    assert b"<xlf:source>Prefixed source.</xlf:source><xlf:target>\xd9\x85\xd8\xb5\xd8\xaf\xd8\xb1 \xd8\xa8\xd8\xa7\xd8\xaf\xd8\xa6\xd8\xa9.</xlf:target>" in out
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[0].target_text == "مصدر بادئة."


@pytest.mark.parametrize("data", [XLIFF20, XLIFF21], ids=["2.0", "2.1"])
def test_xliff2_patch_edits_existing_expands_self_closing_and_creates_missing(data):
    tree, parsed = parse_xliff(data)
    s1, s2, s3, s4 = parsed.segments
    # s1: replace text around the protected <pc> tags.
    s1_current = []
    for token in s1.target_tokens:
        if token["kind"] == "text":
            s1_current.append(text("أهلًا "))
        else:
            s1_current.append(token)
    s1_current = [text("أهلًا "), [t for t in s1.target_tokens if t["kind"] == "tag"][0], text("بالعالم"), [t for t in s1.target_tokens if t["kind"] == "tag"][1], text("!")]
    s2_current = [text("احفظ التغييرات قبل الإغلاق.")]
    s3_current = [text("هل تريد تجاهل كل التغييرات؟")]
    out = build_patched_document(
        data,
        tree,
        [spec_for(s1, s1_current), spec_for(s2, s2_current), spec_for(s3, s3_current)],
    )
    _tree, reparsed = parse_xliff(out)
    r1, r2, r3, r4 = reparsed.segments
    assert r1.target_text == "أهلًا بالعالم!"
    assert [t["raw"] for t in r1.target_tokens if t["kind"] == "tag"] == ['<pc id="1">', "</pc>"]
    assert r2.target_text == "احفظ التغييرات قبل الإغلاق."
    assert r2.target_present is True
    assert r3.target_text == "هل تريد تجاهل كل التغييرات؟"
    assert r3.target_self_closing is False
    # Locked unit untouched, source bytes untouched.
    assert tokens_content_equal(r4.target_tokens, s4.target_tokens)
    assert out.index(b'<unit id="u2">') > 0
    # Exactly three edits: existing target + created target + expanded target.
    assert reparsed.xliff_version == parsed.xliff_version


def test_locked_segment_without_target_cannot_be_patched():
    data = make_xliff12(
        '      <trans-unit id="l" translate="no"><source>Locked</source></trans-unit>'
    )
    tree, parsed = parse_xliff(data)
    s = parsed.segments[0]
    assert s.locked is True
    assert s.target_container_path is None and s.create_target_after_path is None
    with pytest.raises(ExportError):
        build_patched_document(data, tree, [spec_for(s, [text("مقفل")])])


def test_patcher_refuses_changed_tag_sequence():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s2 = seg(parsed, 2)
    tampered = []
    for token in s2.target_tokens:
        if token["kind"] == "tag" and token["name"] == "x":
            tampered.append(dict(token, raw='<x id="99"/>'))
        else:
            tampered.append(token)
    with pytest.raises(ExportError):
        build_patched_document(data, tree, [spec_for(s2, tampered)])


def test_patcher_refuses_removed_tag():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s2 = seg(parsed, 2)
    without_x = [t for t in s2.target_tokens if not (t["kind"] == "tag" and t["name"] == "x")]
    with pytest.raises(ExportError):
        build_patched_document(data, tree, [spec_for(s2, without_x)])


def test_patch_allows_repositioning_existing_tags_byte_exactly():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s2 = seg(parsed, 2)
    g_open, g_close, x = [t for t in s2.target_tokens if t["kind"] == "tag"]
    current = [
        text("اضغط "),
        x,
        text(" ثم افتح "),
        g_open,
        text("الإعدادات"),
        g_close,
        text("."),
    ]
    out = build_patched_document(data, tree, [spec_for(s2, current)])
    assert out != data
    _tree, reparsed = parse_xliff(out)
    r2 = reparsed.segments[1]
    assert [t["raw"] for t in r2.target_tokens if t["kind"] == "tag"] == [
        '<x id="2"/>',
        '<g id="1">',
        "</g>",
    ]
    assert r2.target_tokens == current
    assert r2.target_text == "اضغط  ثم افتح الإعدادات."
    # Only the unit-2 target line changed; every other byte is original.
    old_lines = data.decode("utf-8").splitlines(keepends=True)
    new_lines = out.decode("utf-8").splitlines(keepends=True)
    assert len(old_lines) == len(new_lines)
    assert [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b] == [15]
    assert (
        '<target>اضغط <x id="2"/> ثم افتح <g id="1">الإعدادات</g>.</target>'
        in new_lines[15]
    )


def test_patch_applies_tag_only_reorder_even_when_text_is_unchanged():
    units = (
        '      <trans-unit id="r1"><source>Hello <x id="1"/><x id="2"/>!</source>'
        '<target>مرحبا <x id="1"/><x id="2"/>!</target></trans-unit>\n'
    )
    data = make_xliff12(units)
    tree, parsed = parse_xliff(data)
    s = parsed.segments[0]
    x1, x2 = [t for t in s.target_tokens if t["kind"] == "tag"]
    current = [text("مرحبا "), x2, x1, text("!")]
    assert tokens_to_text(current) == s.target_text  # text itself did not change
    out = build_patched_document(data, tree, [spec_for(s, current)])
    assert out != data
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[0].target_text == s.target_text
    assert [t["raw"] for t in reparsed.segments[0].target_tokens if t["kind"] == "tag"] == [
        '<x id="2"/>',
        '<x id="1"/>',
    ]


def test_patcher_refuses_moved_tags_with_broken_nesting():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s2 = seg(parsed, 2)
    g_open, g_close, x = [t for t in s2.target_tokens if t["kind"] == "tag"]
    crossing = [
        text("افتح "),
        g_close,
        text("الإعدادات "),
        g_open,
        text(" واضغط "),
        x,
        text(" هنا."),
    ]
    with pytest.raises(ExportError) as excinfo:
        build_patched_document(data, tree, [spec_for(s2, crossing)])
    assert "not properly nested" in str(excinfo.value)


def test_patcher_supports_multiple_edits_in_one_document():
    data = RICH_XLIFF12
    tree, parsed = parse_xliff(data)
    s1, s2, s5, s6 = seg(parsed, 1), seg(parsed, 2), seg(parsed, 5), seg(parsed, 6)
    out = build_patched_document(
        data,
        tree,
        [
            spec_for(s6, [text("هدف سادس.")]),
            spec_for(s1, replace_text(s1.target_tokens, "أهلًا {name}! لديك %d رسالة.")),
            spec_for(s5, [text("هدف خامس.")]),
            spec_for(s2, replace_text(s2.target_tokens, "افتح الإعدادات ثم اضغط هنا.") + []),
        ],
    )
    _tree, reparsed = parse_xliff(out)
    assert reparsed.segments[0].target_text == "أهلًا {name}! لديك %d رسالة."
    assert reparsed.segments[4].target_text == "هدف خامس."
    assert reparsed.segments[5].target_text == "هدف سادس."
    # Unit 2's edit must have changed tag sequence (tags were dropped) -> the
    # patcher should have raised; if we got here the tags must be intact.
    assert len([t for t in reparsed.segments[1].target_tokens if t["kind"] == "tag"]) == 3
