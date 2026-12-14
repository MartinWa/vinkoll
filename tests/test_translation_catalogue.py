"""Catalogue validation, header preservation and stale-.mo detection."""

import gettext

import pytest

from tools import compile_translations as catalogue

PO = """msgid ""
msgstr ""
"Project-Id-Version: vinkoll\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
"Language: sv\\n"
"Plural-Forms: nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 ? 1 : 2);\\n"

msgid "Sign in"
msgstr "Logga in"

msgid "Bottle"
msgid_plural "Bottles"
msgstr[0] "Flaska"
msgstr[1] "Flaskor"
msgstr[2] "Flaskorna"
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


def test_the_compiled_catalogue_is_readable_by_gettext(source):
    # A wrong offset or magic number only shows up when a real reader loads the file.
    destination = source.with_suffix(".mo")
    catalogue.write_mo(catalogue._catalogue_pairs(source), destination)
    with destination.open("rb") as handle:
        translated = gettext.GNUTranslations(handle)
    assert translated.gettext("Sign in") == "Logga in"
    assert translated.ngettext("Bottle", "Bottles", 1) == "Flaska"
    assert translated.ngettext("Bottle", "Bottles", 5) == "Flaskorna"
    assert translated.info()["language"] == "sv"


def test_the_compiled_header_keeps_the_plural_rule_and_declares_utf8(source):
    header = catalogue._catalogue_pairs(source)[""]
    assert "nplurals=3" in header
    assert "Language: sv" in header
    assert "charset=UTF-8" in header


@pytest.mark.parametrize("charset", ["CHARSET", "ISO-8859-1", "utf-8"])
def test_a_foreign_charset_declaration_becomes_utf8(source, charset):
    # The writer always emits UTF-8 bytes, so the header cannot claim anything else.
    text = PO.replace("charset=UTF-8", f"charset={charset}")
    source.write_text(text, encoding="utf-8")
    assert "charset=UTF-8" in catalogue._catalogue_pairs(source)[""]


def test_a_missing_compiled_catalogue_is_reported_as_stale(source):
    assert catalogue.stale_catalogues() == [source.with_suffix(".mo")]


def test_a_mismatched_compiled_catalogue_is_reported_as_stale(source):
    compiled = source.with_suffix(".mo")
    compiled.write_bytes(b"stale")
    assert catalogue.stale_catalogues() == [compiled]


def test_a_compiled_catalogue_without_a_catalogue_is_reported(source):
    orphan = source.parent / "django.mo"
    orphan.write_bytes(b"orphan")
    assert orphan in catalogue.stale_catalogues()


def test_a_fresh_compiled_catalogue_is_not_stale(source):
    catalogue.main([])
    assert catalogue.stale_catalogues() == []


def test_check_fails_when_the_catalogue_was_not_recompiled(source):
    # Editing the .po without recompiling must not pass CI while stale strings ship.
    assert catalogue.main(["--check"]) == 1
    catalogue.main([])
    assert catalogue.main(["--check"]) == 0


def test_an_obsolete_block_does_not_hide_the_entry_after_it(source):
    text = PO + '\n#~ msgid "Retired"\n#~ msgstr "Utgången"\n\nmsgid "Wallet"\nmsgstr ""\n'
    source.write_text(text, encoding="utf-8")
    problems = catalogue.catalogue_problems(source)
    assert any("Wallet" in problem and "untranslated" in problem for problem in problems)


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
