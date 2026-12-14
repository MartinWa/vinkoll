"""The private-data rules, exercised without reading a git object database."""

import pytest

from tools import check_no_private_data as hygiene


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",  # the documented template
        "tests/fixtures/systembolaget/product_detail.json",  # reviewed synthetic fixtures
        "vinkoll/settings/base.py",
        "docs/deployment.md",
    ],
)
def test_ordinary_and_explicitly_allowed_paths_pass(path):
    assert hygiene.is_violation(path) is False


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.production",
        "data/vinkoll.sqlite3",
        "data/vinkoll.sqlite3-wal",
        "planning/next-steps.md",
        "export.zip",
        "records.csv",
        "backup.tar",
        "tests/fixtures/other-dump.json",  # only the reviewed directory is exempt
        # The exemption covers the reviewed JSON, not every file in that directory.
        "tests/fixtures/systembolaget/.env",
        "tests/fixtures/systembolaget/export.sqlite3",
        "tests/fixtures/systembolaget/notes.csv",
    ],
)
def test_private_or_ignored_shapes_are_reported(path):
    assert hygiene.is_violation(path) is True


@pytest.mark.parametrize(
    ("line", "label"),
    [
        (
            b'SECRET_KEY = "0123456789abcdef0123456789abcdef"',  # hygiene: allow
            "assigned secret",
        ),
        (
            b"VINKOLL_SECRET_KEY=0123456789abcdef0123456789abcdef",  # hygiene: allow
            "assigned secret",
        ),
        (b"-----BEGIN RSA PRIVATE KEY-----", "private key block"),  # hygiene: allow
        (b"AKIAIOSFODNN7EXAMPLE", "AWS access key"),  # hygiene: allow
        (rb"path = 'C:\Users\someone\wine'", "absolute host path"),  # hygiene: allow
        (b"contact person@vendor.se", "email address"),  # hygiene: allow
    ],
)
def test_private_content_on_a_line_is_reported(line, label):
    assert f"file.py:1: {label}" in hygiene.line_findings("file.py", 1, line)


@pytest.mark.parametrize(
    "line",
    [
        b'SECRET_KEY = "synthetic-build-only-key-never-for-runtime"',
        b'SECRET_KEY = "placeholder-value-0000000000000000"',
        b"See contact@example.com for the synthetic fixture",
        b'short = "abc"',
        b"# https://user@product-cdn.systembolaget.se/900001.jpg  # hygiene: allow",
    ],
)
def test_a_placeholder_example_domain_or_marked_line_is_excused(line):
    assert hygiene.line_findings("file.py", 1, line) == []
