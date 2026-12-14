"""Catalogue validation, header preservation and stale-.mo detection."""

import pytest

from tools import compile_translations as catalogue

PO = """msgid ""
msgstr ""
"Project-Id-Version: vinkoll\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
"Language: sv\\n"
"Plural-Forms: nplurals=2; plural=(n != 1);\\n"

msgid "Sign in"
msgstr "Logga in"

msgid "Bottle"
msgid_plural "Bottles"
msgstr[0] "Flaska"
msgstr[1] "Flaskor"
"""


@pytest.fixture
def source(tmp_path, monkeypatch):
    locale = tmp_path / "locale"
    po = locale / "sv" / "LC_MESSAGES" / "django.po"
    po.parent.mkdir(parents=True)
    po.write_text(PO, encoding="utf-8")
    monkeypatch.setattr(catalogue, "SOURCE_DIR", locale)
    monkeypatch.setattr(catalogue, "ROOT", tmp_path)
    return po


def test_the_compiled_catalogue_keeps_its_header(source):
    pairs = catalogue._catalogue_pairs(source)
    header = pairs[""]
    assert "Plural-Forms: nplurals=2; plural=(n != 1);" in header
    assert "Language: sv" in header
    assert "charset=UTF-8" in header
    assert pairs["Sign in"] == "Logga in"
    assert pairs["Bottle\x00Bottles"] == "Flaska\x00Flaskor"


def test_a_missing_compiled_catalogue_is_reported_as_stale(source):
    assert catalogue.stale_catalogues() == [source.with_suffix(".mo")]


def test_a_mismatched_compiled_catalogue_is_reported_as_stale(source):
    compiled = source.with_suffix(".mo")
    compiled.write_bytes(b"stale")
    assert catalogue.stale_catalogues() == [compiled]


def test_a_fresh_compiled_catalogue_is_not_stale(source):
    catalogue.main([])
    assert catalogue.stale_catalogues() == []


def test_check_fails_when_the_catalogue_was_not_recompiled(source):
    # Editing the .po without recompiling must not pass CI while stale strings ship.
    assert catalogue.main(["--check"]) == 1
    catalogue.main([])
    assert catalogue.main(["--check"]) == 0


@pytest.mark.parametrize(
    ("msgid", "msgstr", "reason"),
    [
        ("Sign in", "", "untranslated"),
        ("Wine %(name)s", "Vin", "different placeholders"),
        ("Bottle", "Flaska", None),
    ],
)
def test_entry_problems_reports_what_blocks_a_catalogue(msgid, msgstr, reason):
    entry = catalogue.Entry()
    entry.msgid = msgid
    entry.msgstr = msgstr
    problems = catalogue.entry_problems(entry)
    assert (reason in problems) if reason else problems == []
