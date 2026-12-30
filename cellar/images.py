"""Bounded, private photo storage. Display derivatives never contain EXIF metadata."""

import hashlib
import io
import logging
import warnings
from dataclasses import dataclass
from uuid import uuid4

import pillow_heif
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.http import Http404
from django.utils.translation import gettext as _
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import WineImage

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_DIMENSION = 16_000
FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "HEIF": "heic"}
pillow_heif.register_heif_opener()
logger = logging.getLogger(__name__)


@dataclass
class PreparedImage:
    original: bytes
    display: bytes
    thumbnail: bytes
    format: str
    width: int
    height: int


def prepare_image(upload):
    if upload.size > MAX_UPLOAD_BYTES:
        raise ValidationError(_("Choose a photo no larger than 20 MB."))
    upload.seek(0)
    raw = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValidationError(_("Choose a photo no larger than 20 MB."))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in FORMATS:
                    raise ValidationError(_("Use a JPEG, PNG, WebP or HEIC photo."))
                if source.width * source.height > MAX_PIXELS or max(source.size) > MAX_DIMENSION:
                    raise ValidationError(_("Choose a photo of at most 40 megapixels."))
                if getattr(source, "n_frames", 1) != 1:
                    raise ValidationError(_("Choose a still photo instead of an animation."))
                original_format = source.format
                source.load()
                normalized = ImageOps.exif_transpose(source).convert("RGBA")
                width, height = normalized.size
                normalized.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                # Copy pixels onto a fresh image to drop EXIF/GPS and other source metadata.
                clean = Image.new("RGBA", normalized.size)
                clean.paste(normalized)
                outputs = []
                for size in (1600, 480):
                    derivative = clean.copy()
                    derivative.thumbnail((size, size), Image.Resampling.LANCZOS)
                    output = io.BytesIO()
                    derivative.save(output, "WEBP", quality=85)
                    outputs.append(output.getvalue())
        return PreparedImage(raw, *outputs, original_format, width, height)
    except ValidationError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise ValidationError(
            _("The photo could not be read. Choose another photo or save without it.")
        ) from exc


def save_wine_form(form):
    """The form save and its photo land together; a failure keeps the previous photo."""
    prepared = form.cleaned_data.get("photo")
    files, attempted = write_files(prepared) if prepared else ([], [])
    try:
        with transaction.atomic():
            wine = form.save()
            if prepared:
                create_image_row(wine, prepared, "user", "", files)
            elif form.cleaned_data.get("remove_photo"):
                WineImage.objects.filter(wine=wine, source="user", active=True).update(active=False)
        return wine
    except Exception:
        delete_files(attempted)
        raise


def write_files(prepared):
    """Store the three derivatives and return their row fields; the write lock stays untouched."""
    prefix = f"wines/{uuid4().hex}"
    files = []
    attempted = []
    try:
        for field, data, extension in (
            ("original", prepared.original, FORMATS[prepared.format]),
            ("display", prepared.display, "webp"),
            ("thumbnail", prepared.thumbnail, "webp"),
        ):
            path = f"{prefix}/{field}.{extension}"
            attempted.append(path)
            name = default_storage.save(path, ContentFile(data))
            if name != path:
                attempted.append(name)
            files.append((field, name, hashlib.sha256(data).hexdigest()))
    except Exception:
        delete_files(attempted)
        raise
    return files, attempted


def create_image_row(wine, prepared, source, source_url, files):
    """Replace the active image of one source; only this row decides which image is shown."""
    WineImage.objects.filter(wine=wine, source=source, active=True).update(active=False)
    return WineImage.objects.create(
        wine=wine,
        source=source,
        source_url=source_url,
        original_format=prepared.format,
        original_bytes=len(prepared.original),
        width=prepared.width,
        height=prepared.height,
        checksums={field: checksum for field, _, checksum in files},
        **{field: name for field, name, _ in files},
    )


def import_wine_image(wine, data, source_url):
    """An imported image is optional: one that cannot be read or stored never fails the save."""
    try:
        prepared = prepare_image(SimpleUploadedFile("product-image", data))
    except ValidationError:
        logger.warning("Skipped an unreadable imported image for wine %s", wine.pk)
        return None
    attempted = []
    try:
        files, attempted = write_files(prepared)
        with transaction.atomic():
            return create_image_row(wine, prepared, "imported", source_url, files)
    except Exception:
        delete_files(attempted)
        logger.exception("Could not store the imported image for wine %s", wine.pk)
        return None


def delete_files(names):
    for name in names:
        try:
            default_storage.delete(name)
        except OSError:
            logger.exception("Could not remove private image file %s", name)


def delete_unused_wine(wine):
    names = [
        getattr(image, field).name
        for image in wine.images.all()
        for field in ("original", "display", "thumbnail")
    ]
    wine.delete()
    # A failed catalogue transaction must leave all existing photo files intact.
    transaction.on_commit(lambda: delete_files(names))


def display_image(wine_id):
    """The active photo shown for a wine: a user photo before an imported one."""
    return (
        WineImage.objects.filter(wine_id=wine_id, active=True)
        .order_by("-source", "-created_at", "-pk")
        .first()
    )


def open_variant(image, variant):
    """Open a served derivative; the original file is never exposed."""
    if variant not in {"display", "thumbnail"}:
        raise Http404
    try:
        return getattr(image, variant).open("rb")
    except (FileNotFoundError, OSError) as exc:
        raise Http404 from exc
