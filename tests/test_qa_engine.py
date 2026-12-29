"""Unit tests for the deterministic QA engine (15 rules, no model calls)."""

from __future__ import annotations

import pytest

from trags.qa.engine import (
    RULE_CATALOG,
    RULE_ORDER,
    QaSegment,
    rule_catalog,
    run_qa,
)
from trags.qa.icu import IcuParseError, compare_icu, has_typed_icu, parse_icu


def text(value):
    return {"kind": "text", "text": value}


def tag(name, raw, role="open", code=True, attrs=None, ns=None):
    return {
        "kind": "tag",
        "name": name,
        "raw": raw,
        "role": role,
        "attrs": attrs or {},
        "code": code,
        "ns": ns,
    }


def make_seg(
    source,
    target,
    *,
    db_id=1,
    ordinal=1,
    editable=True,
    locked=False,
    source_tokens=None,
    target_tokens=None,
    target_locale="ar",
    unit_id=None,
    segment_id=None,
):
    return QaSegment(
        db_id=db_id,
        ordinal=ordinal,
        unit_id=unit_id or "u%d" % ordinal,
        segment_id=segment_id or "s%d" % ordinal,
        segment_key="%d:%s:%s" % (ordinal, unit_id or "u%d" % ordinal, segment_id or "s%d" % ordinal),
        editable=editable,
        locked=locked,
        status="pre_translated" if target else "untranslated",
        source_locale="en",
        target_locale=target_locale,
        source_tokens=source_tokens if source_tokens is not None else [text(source)],
        target_tokens=target_tokens if target_tokens is not None else [text(target)],
        source_text=source,
        target_text=target,
    )


def rules(result, db_id=None):
    return sorted(
        issue.rule_id
        for issue in result.issues
        if db_id is None or issue.segment_db_id == db_id
    )


def issue(result, rule_id, db_id=None):
    for item in result.issues:
        if item.rule_id == rule_id and (db_id is None or item.segment_db_id == db_id):
            return item
    raise AssertionError("rule %s not found in %s" % (rule_id, rules(result, db_id)))


def long_thresholds(**overrides):
    thresholds = {"length_ratio_min": 0.0, "length_ratio_max": 10.0, "min_length_chars": 1000}
    thresholds.update(overrides)
    return thresholds


# ---------------------------------------------------------------------------
# Catalog / summary


def test_rule_catalog_has_17_explainable_rules():
    assert len(RULE_ORDER) == 17
    assert "term_missing" in RULE_ORDER and "term_forbidden" in RULE_ORDER
    assert list(RULE_CATALOG) == RULE_ORDER
    catalog = rule_catalog()
    assert [entry["id"] for entry in catalog] == RULE_ORDER
    for entry in catalog:
        assert entry["title"] and entry["description"] and entry["category"]
        assert entry["severity"] in ("error", "warning", "info")
    catalog[0]["title"] = "mutated"
    assert RULE_CATALOG[RULE_ORDER[0]]["title"] != "mutated"


def test_clean_segment_produces_no_issues_and_summary_counts():
    result = run_qa([make_seg("Hello world.", "مرحبا بالعالم.")])
    assert result.issues == []
    summary = result.summary
    assert summary["checked_segments"] == 1
    assert summary["skipped_locked_segments"] == 0
    assert summary["total_issues"] == 0
    assert summary["open_issues"] == 0
    assert summary["dismissed_issues"] == 0
    assert summary["by_rule"] == {}


def test_locked_segments_are_skipped_by_qa():
    locked = make_seg("Hello world.", "", db_id=1, editable=False, locked=True)
    result = run_qa([locked, make_seg("Hello world.", "مرحبا بالعالم.", db_id=2, ordinal=2)])
    assert result.issues == []
    assert result.summary["checked_segments"] == 1
    assert result.summary["skipped_locked_segments"] == 1


def test_issue_dict_has_catalog_fields_and_never_text():
    secret_src = "UNIQUE-SOURCE-PHRASE 123"
    secret_tgt = "UNIQUE-TARGET-PHRASE"
    result = run_qa([make_seg(secret_src, secret_tgt)])
    data = [i.to_dict() for i in result.issues]
    assert data
    for item in data:
        assert item["rule_title"] == RULE_CATALOG[item["rule_id"]]["title"]
        assert item["category"] == RULE_CATALOG[item["rule_id"]]["category"]
        assert item["severity"] == RULE_CATALOG[item["rule_id"]]["severity"]
        assert len(item["fingerprint"]) == 32
        # Messages/details carry counts, rule metadata or placeholder names,
        # never the full segment text.
        assert secret_src not in item["message"]
        assert secret_tgt not in item["message"]


# ---------------------------------------------------------------------------
# Completeness


def test_empty_target_is_error_only_when_source_has_text():
    result = run_qa([make_seg("Some source text.", "", db_id=1)])
    assert rules(result) == ["empty_target"]
    item = issue(result, "empty_target")
    assert item.severity == "error"
    assert result.summary["open_errors"] == 1
    # Whitespace-only targets and sources count as empty.
    ws = run_qa([make_seg("Some source text.", "   \n", db_id=2, ordinal=2)])
    assert rules(ws) == ["empty_target"]
    # No source text -> nothing to flag as empty.
    blank = run_qa([make_seg("   ", "", db_id=3)])
    assert blank.issues == []


def test_same_as_source_error_ignores_whitespace_and_requires_letters():
    result = run_qa([make_seg("Save changes now.", "  Save   changes\nnow. ", db_id=1)])
    assert "untranslated_same_as_source" in rules(result)
    item = issue(result, "untranslated_same_as_source")
    assert item.severity == "error"
    # Pure numbers/symbols are legitimately identical and not flagged.
    numeric = run_qa([make_seg("1,250", "1,250", db_id=2)])
    assert "untranslated_same_as_source" not in rules(numeric)


# ---------------------------------------------------------------------------
# Language / script


def test_target_script_warns_for_latin_only_target():
    result = run_qa([make_seg("Save the file.", "Enregistrer le fichier.", db_id=1)])
    assert "target_script" in rules(result)
    item = issue(result, "target_script")
    assert item.severity == "warning"
    assert item.details["latin_letters"] > 0
    # Any Arabic letter clears the warning even when Latin words remain.
    mixed = run_qa([make_seg("Open the PDF file.", "افتح ملف PDF.", db_id=2)])
    assert "target_script" not in rules(mixed)
    # Non-Arabic targets are not checked.
    french = run_qa(
        [make_seg("Save the file.", "Enregistrer le fichier.", target_locale="fr")]
    )
    assert "target_script" not in rules(french)


# ---------------------------------------------------------------------------
# Markup / placeholders / ICU


def test_tag_mismatch_compares_code_tags_only():
    src_tokens = [
        text("Open "),
        tag("g", '<g id="1">', "open", attrs={"id": "1"}),
        tag("g", "</g>", "close", attrs={"id": "1"}),
        text(" settings."),
    ]
    no_tags = make_seg("Open settings.", "افتح الإعدادات.", db_id=1)
    with_source_tags = make_seg(
        "Open settings.",
        "افتح الإعدادات.",
        db_id=2,
        ordinal=2,
        source_tokens=src_tokens,
    )
    result = run_qa([no_tags, with_source_tags], thresholds=long_thresholds())
    assert "tag_mismatch" not in rules(result, 1)
    item = issue(result, "tag_mismatch", 2)
    assert item.severity == "error"
    assert item.details["source_code_tags"] == 2
    assert item.details["target_code_tags"] == 0
    assert item.details["source_tags"] == {"g:close": 1, "g:open": 1}

    # Raw comments (code=False) are metadata, not protected code tags.
    comment = tag("#comment", "<!-- note -->", "raw", code=False)
    with_comment = make_seg(
        "Hello world.",
        "مرحبا بالعالم.",
        db_id=3,
        ordinal=3,
        source_tokens=[text("Hello world."), comment],
    )
    result2 = run_qa([with_comment], thresholds=long_thresholds())
    assert "tag_mismatch" not in rules(result2)


def test_tag_mismatch_allows_repositioned_tags_but_still_checks_counts():
    g_open = tag("g", '<g id="1">', "open", attrs={"id": "1"})
    g_close = tag("g", "</g>", "close", attrs={"id": "1"})
    x = tag("x", '<x id="2"/>', "single", attrs={"id": "2"})
    src_tokens = [text("Open "), g_open, text("settings"), g_close, text(" and tap "), x, text(".")]
    moved = make_seg(
        "Open settings and tap .",
        "اضغط  ثم افتح الإعدادات.",
        source_tokens=src_tokens,
        target_tokens=[
            text("اضغط "),
            x,
            text(" ثم افتح "),
            g_open,
            text("الإعدادات"),
            g_close,
            text("."),
        ],
    )
    result = run_qa([moved], thresholds=long_thresholds())
    assert "tag_mismatch" not in rules(result)
    # The issue fingerprint is still order-sensitive, so moving a tag changes it.
    broken = make_seg(
        "Open settings and tap .",
        "اضغط  ثم افتح الإعدادات.",
        db_id=2,
        ordinal=2,
        source_tokens=src_tokens,
        target_tokens=[
            text("اضغط "),
            g_open,
            text(" ثم افتح "),
            g_close,
            text("الإعدادات."),
        ],
    )
    fp_before = issue(run_qa([broken], thresholds=long_thresholds()), "tag_mismatch", 2).fingerprint
    # Same text and same tag counts, but the two remaining tags swapped order.
    broken.target_tokens = [
        text("اضغط "),
        g_close,
        text(" ثم افتح "),
        text("الإعدادات"),
        g_open,
        text("."),
    ]
    fp_after = issue(run_qa([broken], thresholds=long_thresholds()), "tag_mismatch", 2).fingerprint
    assert fp_before != fp_after  # fingerprint is bound to tag order too

    # Duplicating a code tag is still an error, even at a different position.
    duplicated = make_seg(
        "Open settings and tap .",
        "اضغط  ثم افتح الإعدادات.",
        db_id=3,
        ordinal=3,
        source_tokens=src_tokens,
        target_tokens=[
            text("اضغط "),
            x,
            text(" ثم افتح "),
            g_open,
            text("الإعدادات"),
            g_close,
            x,
            text("."),
        ],
    )
    item = issue(run_qa([duplicated], thresholds=long_thresholds()), "tag_mismatch", 3)
    assert item.details["source_code_tags"] == 3
    assert item.details["target_code_tags"] == 4
    assert item.details["target_tags"] == {"g:close": 1, "g:open": 1, "x:single": 2}


def test_tag_mismatch_when_target_has_extra_code_tags():
    src = make_seg("Hello world.", "مرحبا بالعالم.", db_id=1, ordinal=1)
    tgt = make_seg(
        "Hello world.",
        "مرحبا بالعالم.",
        db_id=2,
        ordinal=2,
        target_tokens=[
            text("مرحبا "),
            tag("ph", '<ph id="1">x</ph>', "single"),
            text("بالعالم."),
        ],
    )
    result = run_qa([src, tgt], thresholds=long_thresholds())
    item = issue(result, "tag_mismatch", 2)
    assert item.details["source_code_tags"] == 0
    assert item.details["target_code_tags"] == 1
    assert "tag_mismatch" not in rules(result, 1)


def test_placeholder_mismatch_reports_missing_and_extra_tokens():
    source = "Hello {name}, you have %d new messages from ${sender}."
    good = run_qa([make_seg(source, "مرحبًا {name}، لديك %d رسالة جديدة من ${sender}.")])
    assert "placeholder_mismatch" not in rules(good)

    bad = run_qa([make_seg(source, "مرحبًا {user}، لديك رسائل جديدة من {extra}.")])
    item = issue(bad, "placeholder_mismatch")
    assert item.severity == "error"
    missing = {entry["token"]: entry["count"] for entry in item.details["missing"]}
    extra = {entry["token"]: entry["count"] for entry in item.details["extra"]}
    assert missing == {"%d": 1, "{name}": 1, "${sender}": 1}
    assert extra == {"{extra}": 1, "{user}": 1}
    assert not any("مرحبًا" in str(v) for v in item.details.values())


def test_placeholder_counts_are_compared_per_token():
    source = "Hello {name} and {name}."
    partial = run_qa([make_seg(source, "مرحبا {name}.")])
    item = issue(partial, "placeholder_mismatch")
    assert item.details["missing"] == [{"token": "{name}", "count": 1}]

    doubled = run_qa([make_seg("Hello %d.", "مرحبا %d %d.")])
    item2 = issue(doubled, "placeholder_mismatch")
    assert item2.details["extra"] == [{"token": "%d", "count": 1}]


def test_plain_braces_and_printf_formats():
    source = "Total %1$s of %02d at 100%% for {user}."
    target = "الإجمالي %1$s من %02d بنسبة 100%% للمستخدم {user}."
    result = run_qa([make_seg(source, target)])
    assert "placeholder_mismatch" not in rules(result)


ICU_SOURCE = "{count, plural, one {# item} other {# items}}"
ICU_ARABIC_FULL = (
    "{count, plural, zero {لا عناصر} one {عنصر} two {عنصران} "
    "few {# عناصر} many {# عنصرًا} other {# عنصر}}"
)


def test_icu_full_arabic_categories_pass():
    result = run_qa(
        [make_seg(ICU_SOURCE, ICU_ARABIC_FULL)], thresholds=long_thresholds()
    )
    assert "icu_mismatch" not in rules(result)
    assert "icu_source_invalid" not in rules(result)


def test_icu_missing_arabic_categories_flags_selectors():
    result = run_qa(
        [make_seg(ICU_SOURCE, "{count, plural, one {عنصر} other {عناصر}}")],
        thresholds=long_thresholds(),
    )
    item = issue(result, "icu_mismatch")
    assert item.severity == "error"
    selectors = item.details["selectors"]
    missing = set()
    for sel in selectors:
        missing.update(sel.get("missing_categories", []))
    assert missing == {"zero", "two", "few", "many"}


def test_icu_require_arabic_plural_categories_can_be_disabled():
    result = run_qa(
        [make_seg(ICU_SOURCE, "{count, plural, one {عنصر} other {عناصر}}")],
        thresholds=long_thresholds(require_arabic_plural_categories=False),
    )
    assert "icu_mismatch" not in rules(result)


def test_icu_variable_and_type_mismatches():
    missing_var = run_qa(
        [make_seg(ICU_SOURCE, "{n, plural, zero {z} one {o} two {t} few {f} many {m} other {#}})")],
        thresholds=long_thresholds(),
    )
    item = issue(missing_var, "icu_mismatch")
    assert item.details["missing_variables"] == ["count"]
    assert item.details["extra_variables"] == ["n"]

    wrong_type = run_qa(
        [make_seg(ICU_SOURCE, "{count, number}")], thresholds=long_thresholds()
    )
    item2 = issue(wrong_type, "icu_mismatch")
    assert item2.details["type_mismatches"] == ["count"]


def test_icu_select_branches_must_match():
    source = "{gender, select, male {He} female {She} other {They}} replied."
    good = run_qa(
        [make_seg(source, "{gender, select, male {هو} female {هي} other {هم}} ردّ.")],
        thresholds=long_thresholds(),
    )
    assert "icu_mismatch" not in rules(good)
    bad = run_qa(
        [make_seg(source, "{gender, select, male {هو} other {هم}} ردّ.")],
        thresholds=long_thresholds(),
    )
    item = issue(bad, "icu_mismatch")
    selectors = item.details["selectors"]
    assert any(s.get("kind") == "select_selectors" and s.get("missing") == ["female"] for s in selectors)


def test_icu_invalid_target_and_invalid_source():
    bad_target = run_qa(
        [make_seg(ICU_SOURCE, "{count, plural, zero {z} one {o} two {t} few {f} many {m} other {o}")],
        thresholds=long_thresholds(),
    )
    item = issue(bad_target, "icu_mismatch")
    assert item.details == {"syntax_error": "target"}

    bad_source = "{count, plural, one {# item}"
    source_invalid = run_qa(
        [make_seg(bad_source, ICU_ARABIC_FULL)], thresholds=long_thresholds()
    )
    assert "icu_source_invalid" in rules(source_invalid)
    assert "icu_mismatch" not in rules(source_invalid)
    assert issue(source_invalid, "icu_source_invalid").severity == "warning"


def test_icu_rule_can_be_disabled():
    result = run_qa(
        [make_seg(ICU_SOURCE, "{count, plural, one {عنصر} other {عناصر}}")],
        thresholds=long_thresholds(icu_enabled=False),
    )
    assert "icu_mismatch" not in rules(result)


def test_icu_parser_handles_nested_and_quoted_messages():
    nested = (
        "{count, plural, one {{gender, select, male {his item} female {her item} "
        "other {their item}}} other {# items}}"
    )
    assert has_typed_icu(nested)
    # Without the Arabic-category requirement the nested structures match.
    assert compare_icu(nested, nested, False) is None
    # With it, 'one'/'other' alone is not enough for an Arabic plural.
    assert compare_icu(nested, nested, True) == {
        "selectors": [
            {
                "variable": "count",
                "kind": "plural_selectors",
                "missing_categories": ["few", "many", "two", "zero"],
            }
        ]
    }
    nodes = parse_icu(nested)
    assert nodes
    # Nested mismatch: inner select loses a branch.
    nested_bad = (
        "{count, plural, zero {z} one {{gender, select, male {عنصره} other {عنصرهم}}} "
        "two {t} few {f} many {m} other {# عناصر}}"
    )
    details = compare_icu(nested, nested_bad, True)
    assert details is not None
    selector = details["selectors"][0]
    assert (selector["variable"], selector["selector"]) == ("count", "one")
    inner = selector["nested"]["selectors"][0]
    assert inner == {
        "variable": "gender",
        "kind": "select_selectors",
        "missing": ["female"],
        "extra": [],
    }
    # Quoted braces are literal text, not arguments.
    assert parse_icu("Use '{' and '}' literally.") == ["Use { and } literally."]
    quoted_nodes = parse_icu("It''s {name}")
    assert quoted_nodes[0] == "It's " and quoted_nodes[1].name == "name"
    # A plain apostrophe not before {, } or # stays literal.
    assert parse_icu("don't {name}")[0] == "don't "


def test_icu_parser_rejects_bad_forms():
    with pytest.raises(IcuParseError):
        parse_icu("{name")
    with pytest.raises(IcuParseError):
        parse_icu("{name, bogus, x}")
    with pytest.raises(IcuParseError):
        parse_icu("{name, plural, one {x}}")  # no 'other'
    with pytest.raises(IcuParseError):
        parse_icu("{name, plural, other {x} other {y}}")  # duplicate
    with pytest.raises(IcuParseError):
        parse_icu("plain } brace")
    assert compare_icu("Hello {a}.", "مرحبا {a}.", True) is None
    mismatch = compare_icu("Hello {a}.", "مرحبا {b}.", True)
    assert mismatch == {"missing_variables": ["a"], "extra_variables": ["b"]}


def test_number_placeholder_vs_number_rule_do_not_double_report():
    # {count, number} contains no numeric literal; both sides agree.
    source = "Total: {count, number}"
    target = "الإجمالي: {count, number}"
    result = run_qa([make_seg(source, target)], thresholds=long_thresholds())
    assert "icu_mismatch" not in rules(result)
    assert "number_mismatch" not in rules(result)


# ---------------------------------------------------------------------------
# Numbers


def test_numbers_are_normalized_across_digit_systems_and_formats():
    ok = run_qa(
        [
            make_seg(
                "Version 2.5 released on 1,250 items (50%).",
                "الإصدار ٢٫٥ صدر على ١٬٢٥٠ عنصرًا (٥٠٪).",
            )
        ]
    )
    assert "number_mismatch" not in rules(ok)
    assert "numeral_style" not in rules(ok)


def test_number_mismatch_reports_missing_and_extra():
    result = run_qa([make_seg("You have 3 new messages.", "لديك ٥ رسالة جديدة.")])
    item = issue(result, "number_mismatch")
    assert item.severity == "error"
    assert item.details["missing"] == [{"value": "3", "count": 1}]
    assert item.details["extra"] == [{"value": "5", "count": 1}]


def test_number_multiplicity_is_enforced():
    result = run_qa([make_seg("Add 2 and 2 to get 4.", "اجمع ٢ و٢ للحصول على ٤.")])
    assert "number_mismatch" not in rules(result)
    missing = run_qa([make_seg("Add 2 and 2 to get 4.", "اجمع ٢ للحصول على ٤.")])
    item = issue(missing, "number_mismatch")
    assert item.details["missing"] == [{"value": "2", "count": 1}]


def test_numbers_inside_urls_and_placeholders_are_ignored():
    source = "Try https://example.com/v2/3 times with %d items in {year}."
    target = "جرّب https://example.com/v2/3 مرات مع %d عنصر في {year}."
    result = run_qa([make_seg(source, target)])
    assert "number_mismatch" not in rules(result)
    assert "url_email_mismatch" not in rules(result)


def test_numeral_style_warns_on_western_digits_in_arabic():
    result = run_qa([make_seg("You have 3 new messages.", "لديك 3 رسائل جديدة.")])
    assert "number_mismatch" not in rules(result)
    item = issue(result, "numeral_style")
    assert item.severity == "warning"
    assert item.details == {"western_digit_count": 1}


def test_numeral_style_respects_profile_and_non_arabic_targets():
    western = run_qa(
        [make_seg("You have 3 new messages.", "لديك 3 رسائل جديدة.")],
        profile={"numerals": "western"},
    )
    assert "numeral_style" not in rules(western)
    french = run_qa(
        [make_seg("You have 3 new messages.", "Vous avez 3 nouveaux messages.", target_locale="fr")]
    )
    assert "numeral_style" not in rules(french)


# ---------------------------------------------------------------------------
# URLs / e-mails


def test_url_and_email_must_be_preserved():
    source = "Visit https://example.com/help or email support@example.com for 2 issues."
    ok_target = "زر https://example.com/help أو راسل support@example.com بشأن ٢ مشكلة."
    ok = run_qa([make_seg(source, ok_target)])
    assert "url_email_mismatch" not in rules(ok)

    missing = run_qa([make_seg(source, "زر الموقع أو راسل الدعم بشأن ٢ مشكلة.")])
    item = issue(missing, "url_email_mismatch")
    assert item.severity == "error"
    assert item.details == {"missing": 2, "extra": 0}

    changed = run_qa(
        [
            make_seg(
                source,
                "زر https://evil.example/help أو راسل other@example.com بشأن ٢ مشكلة.",
            )
        ]
    )
    item2 = issue(changed, "url_email_mismatch")
    assert item2.details == {"missing": 2, "extra": 2}


def test_url_trailing_punctuation_is_ignored():
    source = "See https://example.com/a."
    target = "انظر https://example.com/a."
    result = run_qa([make_seg(source, target)])
    assert "url_email_mismatch" not in rules(result)
    assert "terminal_punctuation" not in rules(result)


# ---------------------------------------------------------------------------
# Punctuation


def test_terminal_punctuation_mapping():
    ok = run_qa(
        [
            make_seg("Ready?", "جاهز؟", db_id=1),
            make_seg("Done.", "تم.", db_id=2, ordinal=2),
            make_seg("Great!", "رائع!", db_id=3, ordinal=3),
        ]
    )
    assert "terminal_punctuation" not in rules(ok)

    wrong_mark = run_qa([make_seg("Ready?", "جاهز.", db_id=1)])
    item = issue(wrong_mark, "terminal_punctuation")
    assert item.severity == "warning"
    assert item.details == {"source": "?", "target": "."}

    missing = run_qa([make_seg("Click here.", "انقر هنا", db_id=1)])
    missing_issue = issue(missing, "terminal_punctuation")
    assert missing_issue.details["source"] == "."
    assert missing_issue.details["target"] == "ا"
    assert missing_issue.details == {"source": ".", "target": "ا"}

    # Closing quotes/brackets after the terminal mark are skipped.
    quoted = run_qa([make_seg('He said "Go."', 'قال "اذهب."', db_id=1)])
    assert "terminal_punctuation" not in rules(quoted)

    # Sources without a tracked terminal mark are not judged.
    no_mark = run_qa([make_seg("Hello world", "مرحبا بالعالم؟", db_id=1)])
    assert "terminal_punctuation" not in rules(no_mark)


def test_arabic_punctuation_warns_on_ascii_marks_in_prose():
    src = "Hello, world! Is this ok? Yes; maybe."
    good = run_qa([make_seg(src, "مرحبًا، بالعالم! هل هذا جيد؟ نعم؛ ربما.")])
    assert "arabic_punctuation" not in rules(good)

    bad = run_qa([make_seg(src, "مرحبًا, بالعالم! هل هذا جيد? نعم; ربما.")])
    item = issue(bad, "arabic_punctuation")
    assert item.severity == "warning"
    assert item.details == {"ascii_question": 1, "ascii_semicolon": 1, "ascii_comma": 1}


def test_arabic_punctuation_respects_profile_and_numeric_commas():
    western = run_qa(
        [make_seg("Hello, world.", "مرحبا, بالعالم.")],
        profile={"punctuation": "source"},
    )
    assert "arabic_punctuation" not in rules(western)
    numeric = run_qa([make_seg("Total 1,250 items.", "الإجمالي 1,250 عنصرًا.")])
    assert "arabic_punctuation" not in rules(numeric)
    assert "numeral_style" in rules(numeric)


# ---------------------------------------------------------------------------
# Directionality


def test_bidi_controls_are_errors_by_default():
    result = run_qa([make_seg("Hello world.", "\u200fمرحبا بالعالم.")])
    item = issue(result, "bidi_controls")
    assert item.severity == "error"
    assert item.details == {"count": 1}
    # U+200E and U+202E also counted.
    more = run_qa([make_seg("Hello world.", "\u200e\u202eمرحبا بالعالم.")])
    assert issue(more, "bidi_controls").details == {"count": 2}


def test_bidi_controls_allowed_when_threshold_enables_them():
    result = run_qa(
        [make_seg("Hello world.", "\u200fمرحبا بالعالم.")],
        thresholds={"allow_bidi_controls": True},
    )
    assert "bidi_controls" not in rules(result)


# ---------------------------------------------------------------------------
# Length


def test_length_ratio_flags_too_short_or_too_long_targets():
    source = "This is a long English sentence used for testing."
    short = run_qa([make_seg(source, "نعم.")])
    item = issue(short, "length_ratio")
    assert item.severity == "warning"
    assert item.details["ratio"] < 0.15
    assert item.details["source_chars"] == len(source)

    long_target = " ".join(["كلمة"] * 40)
    long = run_qa([make_seg(source, long_target)])
    assert "length_ratio" in rules(long)

    # Short sources below min_length_chars are skipped.
    tiny = run_qa([make_seg("Hi.", "نعم.")])
    assert "length_ratio" not in rules(tiny)


def test_length_ratio_respects_custom_thresholds():
    source = "A moderately long source sentence here."
    target = "جملة عربية متوسطة الطول هنا."
    default = run_qa([make_seg(source, target)])
    assert "length_ratio" not in rules(default)
    strict = run_qa(
        [make_seg(source, target)],
        thresholds={"length_ratio_max": 1.0, "length_ratio_min": 0.9},
    )
    assert "length_ratio" in rules(strict)


# ---------------------------------------------------------------------------
# Consistency + dismissals


def test_inconsistency_marks_segments_with_divergent_targets():
    source = "Save changes."
    a = make_seg(source, "احفظ التغييرات.", db_id=1, ordinal=1)
    b = make_seg(source, "خزّن التعديلات.", db_id=2, ordinal=2)
    c = make_seg(source + "  ", "احفظ التغييرات.", db_id=3, ordinal=3)
    result = run_qa([a, b, c], thresholds=long_thresholds())
    assert rules(result, 1) == ["inconsistency"]
    assert rules(result, 2) == ["inconsistency"]
    assert rules(result, 3) == ["inconsistency"]
    item = issue(result, "inconsistency", 1)
    assert item.severity == "warning"
    assert item.details == {"source_group_size": 3, "distinct_targets": 2}


def test_consistent_segments_and_short_sources_are_not_flagged():
    source = "Save changes."
    same = run_qa(
        [
            make_seg(source, "احفظ التغييرات.", db_id=1, ordinal=1),
            make_seg(source, " احفظ   التغييرات. ", db_id=2, ordinal=2),
        ],
        thresholds=long_thresholds(),
    )
    assert "inconsistency" not in rules(same)
    short = run_qa(
        [
            make_seg("OK", "حسنًا", db_id=1, ordinal=1),
            make_seg("OK", "موافق", db_id=2, ordinal=2),
        ],
        thresholds=long_thresholds(),
    )
    assert "inconsistency" not in rules(short)


def test_inconsistency_ignores_empty_targets():
    source = "Save changes."
    result = run_qa(
        [
            make_seg(source, "احفظ التغييرات.", db_id=1, ordinal=1),
            make_seg(source, "", db_id=2, ordinal=2),
        ],
        thresholds=long_thresholds(),
    )
    # Only one non-empty variant -> no inconsistency, but the empty target error stands.
    assert "inconsistency" not in rules(result)
    assert rules(result, 2) == ["empty_target"]


def test_fingerprint_changes_with_content_or_tags():
    segment = make_seg("Hello world.", "مرحبا بالعالم.")
    first = run_qa([segment])
    clean_result = run_qa([make_seg("Hello, world.", "مرحبا، بالعالم.", db_id=1)])
    assert clean_result.issues == []

    # Two runs over identical input are deterministic.
    second = run_qa([make_seg("Hello world.", "مرحبا بالعالم.")])
    assert [i.fingerprint for i in first.issues] == [i.fingerprint for i in second.issues]

    # Change content: the same rule gets a new fingerprint.
    empty_a = issue(run_qa([make_seg("Hello world.", "", db_id=1)]), "empty_target")
    empty_b_result = run_qa(
        [
            make_seg(
                "Hello world.",
                "",
                db_id=1,
                target_tokens=[text(""), tag("x", '<x id="1"/>', "single")],
            )
        ]
    )
    empty_b = issue(empty_b_result, "empty_target")
    assert empty_a.fingerprint != empty_b.fingerprint


def test_dismissal_suppresses_matching_issue_only_until_content_changes():
    seg = make_seg("Hello world.", "\u200fمرحبا بالعالم.", db_id=7)
    first = run_qa([seg], thresholds=long_thresholds())
    item = issue(first, "bidi_controls")
    assert item.dismissed is False

    dismissals = {(7, "bidi_controls", item.fingerprint): {"reason": "Bidi required by source", "dismissed_at": "2026-01-01T00:00:00Z"}}
    second = run_qa([seg], thresholds=long_thresholds(), dismissals=dismissals)
    dismissed = issue(second, "bidi_controls")
    assert dismissed.dismissed is True
    assert dismissed.dismiss_reason == "Bidi required by source"
    assert second.summary["open_issues"] == 0
    assert second.summary["dismissed_issues"] == 1
    assert second.summary["dismissed_errors"] == 1
    assert second.summary["open_errors"] == 0
    assert second.summary["by_rule"]["bidi_controls"] == {
        "title": "Bidirectional control characters",
        "severity": "error",
        "category": "Directionality",
        "open": 0,
        "dismissed": 1,
    }

    # Same text with different tag raw -> different fingerprint -> not dismissed.
    changed_tags = make_seg(
        "Hello world.",
        "\u200fمرحبا بالعالم.",
        db_id=7,
        target_tokens=[tag("x", '<x id="9"/>', "single"), text("\u200fمرحبا بالعالم.")],
    )
    third = run_qa([changed_tags], thresholds=long_thresholds(), dismissals=dismissals)
    assert issue(third, "bidi_controls").dismissed is False

    # Dismissal for another rule or segment does not apply.
    wrong_rule = {(7, "empty_target", item.fingerprint): {"reason": "x y z", "dismissed_at": "t"}}
    fourth = run_qa([seg], thresholds=long_thresholds(), dismissals=wrong_rule)
    assert issue(fourth, "bidi_controls").dismissed is False


def test_inconsistency_dismissal_is_per_segment_fingerprint():
    source = "Save changes."
    a = make_seg(source, "احفظ التغييرات.", db_id=1, ordinal=1)
    b = make_seg(source, "خزّن التعديلات.", db_id=2, ordinal=2)
    base = run_qa([a, b], thresholds=long_thresholds())
    fp_a = issue(base, "inconsistency", 1).fingerprint
    fp_b = issue(base, "inconsistency", 2).fingerprint
    dismissals = {(1, "inconsistency", fp_a): {"reason": "Brand variant", "dismissed_at": "t"}}
    result = run_qa([a, b], thresholds=long_thresholds(), dismissals=dismissals)
    assert issue(result, "inconsistency", 1).dismissed is True
    assert issue(result, "inconsistency", 2).dismissed is False
    assert fp_a != fp_b
