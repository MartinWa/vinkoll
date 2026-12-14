"""Release tag validation, without git, gh or a network call."""

import pytest

from tools import publish_release as release


@pytest.mark.parametrize("tag", ["0.1.0", "1.0.0", "10.20.30", "1.0.10"])
def test_a_stable_version_is_accepted(tag):
    assert release.version_number(tag) is not None


@pytest.mark.parametrize(
    "tag",
    ["1.0.01", "01.0.0", "1.00.0", "v1.0.0", "1.0", "1.0.0-rc1", "1.0.0.0", "", "1.0.-1"],
)
def test_a_padded_or_prefixed_tag_is_refused(tag):
    # A leading zero would let 1.0.01 and 1.0.1 publish two images for one version.
    assert release.version_number(tag) is None


def test_a_new_version_becomes_latest():
    arguments, latest = release.release_plan("1.2.0", [_published("1.1.9")])
    assert latest is True
    assert arguments[:2] == ["create", "1.2.0"]
    assert "--latest=true" in arguments
    assert "--generate-notes" in arguments


def test_a_lower_version_is_published_but_not_latest():
    arguments, latest = release.release_plan("1.1.9", [_published("1.2.0")])
    assert latest is False
    assert "--latest=false" in arguments


def test_an_existing_draft_is_published_in_place():
    draft = {**_published("1.2.0"), "draft": True, "prerelease": False}
    arguments, latest = release.release_plan("1.2.0", [draft])
    assert arguments[:2] == ["edit", "1.2.0"]
    assert "--draft=false" in arguments
    assert latest is True


def test_an_existing_stable_release_is_left_alone():
    arguments, _ = release.release_plan("1.2.0", [_published("1.2.0")])
    assert arguments == []


def test_a_prerelease_tag_cannot_become_a_stable_release():
    prerelease = {**_published("1.2.0"), "prerelease": True}
    with pytest.raises(ValueError, match="prerelease"):
        release.release_plan("1.2.0", [prerelease])


def _published(tag, **changes):
    return {"tag_name": tag, "draft": False, "prerelease": False, **changes}
