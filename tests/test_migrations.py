from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cellar.models import InventoryOperation, Review, Wine, WineImage
from cellar.search import search_wines
from cellar.services import append_review


@pytest.mark.django_db(transaction=True)
def test_wine_schema_upgrade_preserves_existing_profiles_and_bottles(actor):
    old = [("cellar", "0001_initial")]
    new = [("cellar", "0006_wine_vintage_year_review_unique_review_per_user_wine_and_more")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(old)
        old_apps = executor.loader.project_state(old).apps
        wine = old_apps.get_model("cellar", "Wine").objects.create(
            name="Årgång",
            producer="Östra slottet",
            grapes=["Riesling"],
            article_number="123456",
        )
        old_apps.get_model("cellar", "Bottle").objects.create(
            wine=wine,
            vintage_kind="year",
            vintage_year=2021,
        )
        MigrationExecutor(connection).migrate(new)
        upgraded = search_wines(Wine.objects.all(), "ÅRGÅNG östra riesling 123456").get()
        assert upgraded.pk == wine.pk and upgraded.bottles.get().vintage_year == 2021
        # Provider tasting data starts empty rather than guessed for an existing profile.
        assert upgraded.alcohol_percentage is None and upgraded.taste_clocks == {}
        assert upgraded.aroma == "" and upgraded.is_discontinued is False
        assert upgraded.vintage_year is None
        operation = append_review(
            token=uuid4(),
            actor=actor,
            wine_id=wine.pk,
            date=timezone.localdate(),
            score=None,
            notes="Schema upgrade review",
        )
        assert upgraded.reviews.get().operation_id == operation.pk
        image = WineImage.objects.create(
            wine=upgraded,
            source="user",
            original="original.jpg",
            display="display.webp",
            thumbnail="thumbnail.webp",
            original_format="JPEG",
            original_bytes=100,
            width=10,
            height=10,
        )
        assert upgraded.images.get().pk == image.pk
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_review_uniqueness_migration_keeps_the_newest_review(actor):
    old = [("cellar", "0005_bottle_bottle_vintage_year_valid")]
    new = [("cellar", "0006_wine_vintage_year_review_unique_review_per_user_wine_and_more")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(old)
        old_apps = executor.loader.project_state(old).apps
        wine = old_apps.get_model("cellar", "Wine").objects.create(name="Duplicate reviews")
        operation_model = old_apps.get_model("cellar", "InventoryOperation")
        review_model = old_apps.get_model("cellar", "Review")
        operations = [
            operation_model.objects.create(
                token=uuid4(), actor_id=actor.pk, kind="review", fingerprint=str(index)
            )
            for index in range(2)
        ]
        review_model.objects.create(
            wine=wine,
            author_id=actor.pk,
            operation=operations[0],
            created_at=timezone.now() - timedelta(days=1),
            notes="Older",
        )
        newest = review_model.objects.create(
            wine=wine,
            author_id=actor.pk,
            operation=operations[1],
            created_at=timezone.now(),
            notes="Newest",
        )

        MigrationExecutor(connection).migrate(new)

        assert Review.objects.get().pk == newest.pk
        assert Review.objects.get().notes == "Newest"
        assert InventoryOperation.objects.get().pk == operations[1].pk
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
