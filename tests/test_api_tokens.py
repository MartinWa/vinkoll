import hashlib
from datetime import timedelta

import pytest
from django.utils import timezone

from core.models import ApiToken
from core.tokens import issue, resolve

pytestmark = pytest.mark.django_db


def test_issue_stores_only_the_hash_and_the_prefix(actor):
    token, secret = issue(actor, "import tool")
    assert token.owner == actor
    assert token.name == "import tool"
    assert token.prefix == secret[:8]
    assert token.key_hash == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in {token.prefix, token.key_hash}
    assert token.created_at is not None
    assert token.expires_at is None and token.revoked_at is None


def test_resolve_roundtrip(actor):
    _, secret = issue(actor, "import tool")
    assert resolve(secret) == actor


def test_a_wrong_secret_resolves_to_none(actor):
    _, secret = issue(actor, "import tool")
    last = "a" if secret[-1] != "a" else "b"
    assert resolve(secret[:-1] + last) is None
    assert resolve("not-a-real-secret") is None
    assert resolve("") is None


def test_a_decoy_with_the_same_prefix_does_not_authenticate(actor):
    token, secret = issue(actor, "import tool")
    ApiToken.objects.create(
        owner=actor,
        name="decoy",
        prefix=token.prefix,
        key_hash=hashlib.sha256(b"a different secret").hexdigest(),
    )
    # The real secret still resolves to its own token, and a forged secret that
    # merely shares the prefix matches no hash.
    assert resolve(secret) == actor
    assert resolve(secret[:8] + "x" * 35) is None


def test_a_revoked_token_fails(actor):
    token, secret = issue(actor, "import tool")
    token.revoked_at = timezone.now()
    token.save()
    assert resolve(secret) is None


def test_an_expired_token_fails(actor):
    token, secret = issue(actor, "import tool")
    token.expires_at = timezone.now() - timedelta(seconds=1)
    token.save()
    assert resolve(secret) is None


def test_an_inactive_owner_fails(actor):
    _, secret = issue(actor, "import tool")
    actor.is_active = False
    actor.save()
    assert resolve(secret) is None


def test_the_token_settings_require_login(client):
    response = client.get("/settings/tokens/")
    assert response.status_code == 302
    assert response.url.startswith("/accounts/login/?next=")


def test_minting_shows_the_secret_exactly_once(client, actor):
    client.force_login(actor)
    response = client.post("/settings/tokens/", {"name": "import tool"})
    assert response.status_code == 200
    secret = response.context["new_secret"]
    assert secret and secret in response.content.decode()

    token = ApiToken.objects.get(owner=actor)
    assert token.name == "import tool"
    assert token.prefix == secret[:8]

    # The listing shows the name, prefix and status, but never the secret or hash.
    content = client.get("/settings/tokens/").content.decode()
    assert "import tool" in content
    assert token.prefix in content
    assert secret not in content
    assert token.key_hash not in content


def test_minting_requires_a_name(client, actor):
    client.force_login(actor)
    response = client.post("/settings/tokens/", {"name": ""})
    assert response.status_code == 200
    assert response.context["new_secret"] is None
    assert not ApiToken.objects.exists()


def test_revoking_works(client, actor):
    client.force_login(actor)
    token, secret = issue(actor, "import tool")
    response = client.post(f"/settings/tokens/{token.pk}/revoke/")
    assert response.status_code == 302
    token.refresh_from_db()
    assert token.revoked_at is not None
    assert resolve(secret) is None


def test_a_user_cannot_list_or_revoke_another_users_tokens(client, actor, django_user_model):
    other = django_user_model.objects.create_user(
        "other-user", password="test-password-for-fixtures"
    )
    token, _ = issue(other, "other tool")
    client.force_login(actor)

    content = client.get("/settings/tokens/").content.decode()
    assert "other tool" not in content
    assert token.prefix not in content

    response = client.post(f"/settings/tokens/{token.pk}/revoke/")
    assert response.status_code == 404
    token.refresh_from_db()
    assert token.revoked_at is None
