"""XLIFF 1.2 / 2.0 / 2.1 parsing: lossless tokens, tags, vendors, rejections."""

from __future__ import annotations

import pytest

from trags.xliff.errors import InvalidXliffError, UnsupportedXliffError
from trags.xliff.parser import XLIFF1_NS, XLIFF2_NS, parse_xliff
from trags.xliff.tokens import tokens_to_text

from fixtures_data import (
    MALFORMED_XML,
    MEMOQ_XLIFF12,
    MEMSOURCE_XLIFF12,
    NO_UNITS_XLIFF,
    NON_UTF8_WITHOUT_DECL,
    NON_UTF8_XLIFF,
    NOT_XLIFF_ROOT,
    RICH_XLIFF12,
    SDL_XLIFF12,
    UNKNOWN_INLINE_ELEMENT_XLIFF,
    UNKNOWN_NAMESPACE,
    XLIFF11,
    XLIFF11_NO_NAMESPACE,
    XLIFF20,
    XLIFF21,
    XLIFF22,
    decode_and_reencode_external_tag_entity,
    make_xliff12,
)


def seg(parsed, ordinal):
    return parsed.segments[ordinal - 1]


def tags(tokens):
    return [t for t in tokens if t["kind"] == "tag"]


# ---------------------------------------------------------------------------
# XLIFF 1.2


def test_rich_xliff12_structure_and_counts():
    _tree, parsed = parse_xliff(RICH_XLIFF12)
    assert parsed.xliff_major == 1
    assert parsed.xliff_version == "1.2"
    assert parsed.format_label == "XLIFF 1.2"
    assert parsed.vendor == "standard"
    assert parsed.root_version == "1.2"
    assert parsed.source_locale == "en"
    assert parsed.target_locale == "ar"
    assert parsed.original == "app/strings.xml"
    assert parsed.datatype == "plaintext"
    assert parsed.unit_count == 7
    assert parsed.locked_unit_count == 1
    assert parsed.editable_unit_count == 6
    assert len(parsed.segments) == 7
    assert [s.ordinal for s in parsed.segments] == [1, 2, 3, 4, 5, 6, 7]
    assert [s.unit_id for s in parsed.segments] == ["1", "2", "3", "4", "5", "6", "7"]
    # Nested groups keep document order: group g1 -> unit 2 -> group g2 -> unit 3.
    assert [s.unit_ordinal for s in parsed.segments] == [1, 2, 3, 4, 5, 6, 7]
    assert all(s.segment_id == "1" for s in parsed.segments)

    # Unit order is preserved and every target text is tokenized.
    assert seg(parsed, 1).imported_status == "pre_translated"
    assert "{name}" in seg(parsed, 1).target_text
    assert "%d" in seg(parsed, 1).target_text
    assert seg(parsed, 4).locked is True and seg(parsed, 4).editable is False
    assert seg(parsed, 4).imported_status == "pre_translated"
    assert seg(parsed, 5).imported_status == "untranslated"
    assert seg(parsed, 5).target_present is False
    assert seg(parsed, 5).target_container_path is None
    assert seg(parsed, 5).create_target_after_path is not None
    assert seg(parsed, 5).create_target_qualname == "target"
    assert seg(parsed, 6).imported_status == "untranslated"
    assert seg(parsed, 6).target_present is True
    assert seg(parsed, 6).target_self_closing is True
    assert seg(parsed, 6).target_container_path is not None
    assert seg(parsed, 6).target_tokens == []
    # Vendor status metadata is kept but never auto-approves.
    assert seg(parsed, 7).vendor_status == "final"
    assert seg(parsed, 7).imported_status == "pre_translated"


def test_rich_xliff12_inline_tags_are_opaque():
    _tree, parsed = parse_xliff(RICH_XLIFF12)
    unit2 = seg(parsed, 2)
    src_tags = tags(unit2.source_tokens)
    tgt_tags = tags(unit2.target_tokens)
    assert [t["name"] for t in src_tags] == ["g", "g", "x"]
    assert [t["role"] for t in src_tags] == ["open", "close", "single"]
    assert all(t["code"] for t in src_tags)
    assert src_tags[0]["attrs"] == {"id": "1"}
    assert src_tags[1]["attrs"] == {"id": "1"}
    assert src_tags[2]["raw"] == '<x id="2"/>'
    assert src_tags[0]["raw"] == '<g id="1">'
    assert src_tags[1]["raw"] == "</g>"
    assert src_tags[2]["attrs"] == {"id": "2"}
    assert tgt_tags[0]["raw"] == '<g id="1">'
    assert tgt_tags[1]["raw"] == "</g>"
    assert tgt_tags[2]["raw"] == '<x id="2"/>'
    # Container text stays as text tokens around the tag tokens.
    src_texts = [t["text"] for t in unit2.source_tokens if t["kind"] == "text"]
    assert src_texts == ["Open ", "Settings", " and tap ", "."]
    tgt_texts = [t["text"] for t in unit2.target_tokens if t["kind"] == "text"]
    assert tgt_texts[0] == "افتح "
    assert tgt_texts[-1] == "."

    unit3 = seg(parsed, 3)
    ph = tags(unit3.source_tokens)
    assert len(ph) == 1
    assert ph[0]["name"] == "ph"
    assert ph[0]["role"] == "single"
    assert ph[0]["code"] is True
    assert ph[0]["raw"] == '<ph id="1">code</ph>'
    assert tags(unit3.target_tokens) == []
    # ph inner text is part of the opaque raw tag; text tokens exclude it.
    assert tokens_to_text(unit3.source_tokens) == "Tagged only in source ."


def test_comments_and_pis_inside_target_become_raw_tag_tokens():
    units = (
        '      <trans-unit id="c1">\n'
        "        <source>Hello <!-- source comment --> world</source>\n"
        "        <target>مرحبا <!-- target comment --> <?keep data?> بالعالم</target>\n"
        "      </trans-unit>"
    )
    _tree, parsed = parse_xliff(make_xliff12(units))
    tokens = parsed.segments[0].target_tokens
    raw = tags(tokens)
    assert [(t["name"], t["role"], t["raw"], t["code"]) for t in raw] == [
        ("#comment", "raw", "<!-- target comment -->", False),
        ("#pi", "raw", "<?keep data?>", False),
    ]


def test_bom_and_crlf_are_accepted_and_kept_in_tree_bytes():
    crlf = b"\xef\xbb\xbf" + RICH_XLIFF12.replace(b"\n", b"\r\n")
    tree, parsed = parse_xliff(crlf)
    assert tree.data == crlf
    assert len(parsed.segments) == 7
    assert parsed.segments[0].source_tokens[0]["text"].startswith("Welcome")
    # Re-running on plain LF also works and gives the same segment counts.
    _tree2, parsed2 = parse_xliff(RICH_XLIFF12)
    assert len(parsed2.segments) == len(parsed.segments)


def test_multiple_files_with_per_file_locales():
    data = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">\n'
        '  <file original="a.xml" source-language="en" target-language="ar" datatype="plaintext">\n'
        "    <body>\n"
        '      <trans-unit id="a1"><source>Alpha one.</source><target>ألف واحد.</target></trans-unit>\n'
        "    </body>\n"
        "  </file>\n"
        '  <file original="b.xml" source-language="en-GB" target-language="ar-SA" datatype="html">\n'
        "    <body>\n"
        '      <trans-unit id="b1"><source>Beta two.</source></trans-unit>\n'
        "    </body>\n"
        "  </file>\n"
        "</xliff>\n"
    ).encode("utf-8")
    _tree, parsed = parse_xliff(data)
    assert parsed.original == "a.xml"
    assert len(parsed.segments) == 2
    first, second = parsed.segments
    assert first.unit_id == "a1" and first.source_locale == "en" and first.target_locale == "ar"
    assert second.unit_id == "b1" and second.source_locale == "en-GB" and second.target_locale == "ar-SA"
    assert first.imported_status == "pre_translated"
    assert second.imported_status == "untranslated"


def test_locked_via_translate_no_and_vendor_locked_attr():
    units = (
        '      <trans-unit id="l1" locked="true"><source>Locked attr</source><target>مقفل</target></trans-unit>\n'
        '      <trans-unit id="l2" translate="no"><source>Locked translate</source></trans-unit>\n'
        '      <trans-unit id="e1"><source>Editable</source><target>قابل للتعديل</target></trans-unit>'
    )
    _tree, parsed = parse_xliff(make_xliff12(units))
    assert [s.locked for s in parsed.segments] == [True, True, False]
    assert [s.editable for s in parsed.segments] == [False, False, True]
    assert parsed.locked_unit_count == 2
    assert parsed.editable_unit_count == 1
    # Locked units with missing targets must not get a create-target path.
    assert parsed.segments[1].create_target_after_path is None


def test_cdata_text_is_tokenized_as_text():
    units = (
        '      <trans-unit id="cd"><source><![CDATA[Hello <b>literal</b>]]></source>'
        "<target><![CDATA[مرحبا &lt;نص&gt;]]></target></trans-unit>"
    )
    tree, parsed = parse_xliff(make_xliff12(units))
    source_text = tokens_to_text(parsed.segments[0].source_tokens)
    assert source_text == "Hello <b>literal</b>"
    # CDATA content is literal text: entity-like sequences are not decoded.
    assert tokens_to_text(parsed.segments[0].target_tokens) == "مرحبا &lt;نص&gt;"
    assert parsed.segments[0].target_tokens == [
        {"kind": "text", "text": "مرحبا &lt;نص&gt;"}
    ]
    assert tree.data == make_xliff12(units)


# ---------------------------------------------------------------------------
# Vendors


def test_sdl_vendor_detection_segmented_mrk_and_statuses():
    _tree, parsed = parse_xliff(SDL_XLIFF12)
    assert parsed.vendor == "sdl"
    assert parsed.format_label == "SDL XLIFF 1.2"
    assert parsed.source_locale == "en-GB"
    assert parsed.target_locale == "ar-SA"
    assert parsed.unit_count == 2
    assert parsed.locked_unit_count == 1
    assert len(parsed.segments) == 3
    s1, s2, s3 = parsed.segments
    assert (s1.unit_id, s1.segment_id) == ("tu1", "1")
    assert (s2.unit_id, s2.segment_id) == ("tu1", "2")
    assert (s3.unit_id, s3.segment_id) == ("tu2", "1")
    assert s1.imported_status == "pre_translated"
    assert s1.vendor_status == "Translated"
    assert s2.imported_status == "untranslated"
    assert s2.vendor_status == "Draft"
    assert s2.target_present is True and s2.target_self_closing is True
    assert s3.locked is True and s3.editable is False
    assert s1.source_locale == "en-GB" and s1.target_locale == "ar-SA"
    # Markers (<mrk mtype="seg">) themselves are segment boundaries, not inline tags.
    assert tags(s1.source_tokens) == []
    assert tags(s2.target_tokens) == []


def test_memoq_vendor_detection_and_status():
    _tree, parsed = parse_xliff(MEMOQ_XLIFF12)
    assert parsed.vendor == "memoq"
    assert parsed.format_label == "memoQ XLIFF 1.2"
    assert len(parsed.segments) == 1
    assert parsed.segments[0].vendor_status == "Edited"
    assert parsed.segments[0].imported_status == "pre_translated"


def test_memsource_vendor_detection():
    _tree, parsed = parse_xliff(MEMSOURCE_XLIFF12)
    assert parsed.vendor == "memsource"
    assert parsed.format_label == "Memsource XLIFF 1.2"
    assert len(parsed.segments) == 1


# ---------------------------------------------------------------------------
# XLIFF 2.0 / 2.1


@pytest.mark.parametrize("data,version", [(XLIFF20, "2.0"), (XLIFF21, "2.1")], ids=["2.0", "2.1"])
def test_xliff2_structure(data, version):
    _tree, parsed = parse_xliff(data)
    assert parsed.xliff_major == 2
    assert parsed.xliff_version == version
    assert parsed.format_label == "XLIFF %s" % version
    assert parsed.vendor == "standard"
    assert parsed.root_version == version
    assert parsed.source_locale == "en"
    assert parsed.target_locale == "ar"
    assert parsed.unit_count == 3
    assert parsed.locked_unit_count == 1
    assert parsed.editable_unit_count == 2
    assert len(parsed.segments) == 4
    s1, s2, s3, s4 = parsed.segments
    assert (s1.unit_id, s1.segment_id) == ("u1", "s1")
    assert (s2.unit_id, s2.segment_id) == ("u2", "s2")
    assert (s3.unit_id, s3.segment_id) == ("u2", "s3")
    assert (s4.unit_id, s4.segment_id) == ("u3", "s4")
    assert [s.unit_ordinal for s in parsed.segments] == [1, 2, 2, 3]
    assert s1.imported_status == "pre_translated"
    assert s1.vendor_status == "initial"
    assert s2.imported_status == "untranslated"
    assert s2.target_present is False and s2.create_target_after_path is not None
    assert s2.create_target_qualname == "target"
    assert s3.imported_status == "untranslated"
    assert s3.target_self_closing is True
    assert s4.locked is True and s4.editable is False
    assert s4.imported_status == "pre_translated"
    pc_open = [t for t in tags(s1.source_tokens)][0]
    assert (pc_open["name"], pc_open["role"], pc_open["code"], pc_open["attrs"]) == (
        "pc",
        "open",
        True,
        {"id": "1"},
    )
    assert [t["raw"] for t in tags(s1.target_tokens)] == ['<pc id="1">', "</pc>"]


def test_xliff2_namespace_is_shared_and_vendors_not_inferred():
    # 2.1 uses the same OASIS 2.0 namespace; 2.2 is explicitly rejected.
    assert XLIFF2_NS == "urn:oasis:names:tc:xliff:document:2.0"
    assert XLIFF1_NS == "urn:oasis:names:tc:xliff:document:1.2"
    with pytest.raises(UnsupportedXliffError) as info:
        parse_xliff(XLIFF22)
    assert "2.0 or 2.1" in str(info.value)


# ---------------------------------------------------------------------------
# Rejections: every message is safe (never embeds document text)


def test_rejects_xliff11_clearly():
    with pytest.raises(UnsupportedXliffError) as info:
        parse_xliff(XLIFF11)
    assert "1.1" in str(info.value) and "not supported" in str(info.value)
    with pytest.raises(UnsupportedXliffError) as info2:
        parse_xliff(XLIFF11_NO_NAMESPACE)
    assert "1.1" in str(info2.value)


def test_rejects_unknown_namespace_and_non_xliff_root():
    with pytest.raises(UnsupportedXliffError):
        parse_xliff(UNKNOWN_NAMESPACE)
    with pytest.raises(InvalidXliffError):
        parse_xliff(NOT_XLIFF_ROOT)


def test_rejects_malformed_xml_without_leaking_text():
    from trags.xliff.spans import XmlParseError

    secret = b"<source>TOP-SECRET-SOURCE-TEXT</source>"
    broken = MALFORMED_XML + secret
    with pytest.raises(XmlParseError) as info:
        parse_xliff(broken)
    assert "TOP-SECRET" not in str(info.value)
    assert "SECRET" not in str(info.value)


def test_rejects_file_without_units_or_files():
    with pytest.raises(InvalidXliffError):
        parse_xliff(NO_UNITS_XLIFF)
    no_file = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"></xliff>'
    )
    with pytest.raises(InvalidXliffError):
        parse_xliff(no_file)


def test_rejects_non_utf8_inputs():
    from trags.xliff.spans import XmlEncodingError

    with pytest.raises(XmlEncodingError):
        parse_xliff(NON_UTF8_XLIFF)
    with pytest.raises(XmlEncodingError):
        parse_xliff(NON_UTF8_WITHOUT_DECL)
    utf16 = RICH_XLIFF12.decode("utf-8").encode("utf-16")
    with pytest.raises(XmlEncodingError):
        parse_xliff(utf16)
    declared_not_utf8 = RICH_XLIFF12.replace(b'encoding="UTF-8"', b'encoding="ISO-8859-1"')
    with pytest.raises(XmlEncodingError):
        parse_xliff(declared_not_utf8)


def test_rejects_doctype_internal_subset_and_external_entity():
    with pytest.raises(Exception) as info:
        parse_xliff(decode_and_reencode_external_tag_entity())
    assert type(info.value).__name__ == "UnsafeXmlError"


def test_rejects_unknown_inline_elements():
    with pytest.raises(UnsupportedXliffError) as info:
        parse_xliff(UNKNOWN_INLINE_ELEMENT_XLIFF)
    assert "span" in str(info.value)


def test_bpt_ept_inline_pair_is_supported_as_code_tags():
    _tree, parsed = parse_xliff(
        make_xliff12(
            '      <trans-unit id="1"><source>Hello <bpt id="1">[b]</bpt>world<ept id="1">[/b]</ept></source>'
            '<target>مرحبا <bpt id="1">[b]</bpt>بالعالم<ept id="1">[/b]</ept></target></trans-unit>'
        )
    )
    toks = tags(parsed.segments[0].source_tokens)
    assert [(t["name"], t["role"], t["raw"]) for t in toks] == [
        ("bpt", "open", '<bpt id="1">[b]</bpt>'),
        ("ept", "close", '<ept id="1">[/b]</ept>'),
    ]
    assert all(t["code"] for t in toks)


def test_multiple_source_or_target_elements_are_rejected():
    dup_source = (
        '      <trans-unit id="1"><source>One</source><source>Two</source></trans-unit>'
    )
    with pytest.raises(UnsupportedXliffError):
        parse_xliff(make_xliff12(dup_source))
