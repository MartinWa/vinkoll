import uuid

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Count, F, Max, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

from core.models import ApiToken, CellarSettings, UserCellarSettings
from core.tokens import issue as issue_api_token
from integrations.systembolaget import client as systembolaget
from integrations.systembolaget.client import ProviderError

from . import imports
from .forms import (
    AddBottlesForm,
    ConsumeForm,
    DefaultLocationForm,
    EditBottleForm,
    ImportWineForm,
    LocationForm,
    RemoveBottleForm,
    RetireLocationForm,
    ReviewForm,
    StoreForm,
    TokenForm,
    WineForm,
)
from .images import delete_unused_wine, open_variant, save_wine_form
from .markdown import all_wines_markdown, current_bottles_markdown
from .models import Bottle, InventoryEvent, InventoryOperation, Location, Review, Wine, WineImage
from .search import card_data, search_wines
from .services import (
    ChooseBottleGroup,
    StaleBottleError,
    add_bottles,
    append_review,
    bottle_groups,
    consume_bottle,
    edit_bottle,
    edit_review,
    remove_bottle,
    retire_location,
)


def location_options(scope="all"):
    choices = Q(archived=False) | Q(bottles__state=Bottle.State.AVAILABLE)
    if scope.isdigit():
        choices |= Q(pk=scope)
    return Location.objects.filter(choices).distinct()


def validate_scope(scope):
    if scope not in {"all", "unassigned"}:
        if not scope.isascii() or not scope.isdecimal() or len(scope) > 19:
            raise Http404
        location_id = int(scope)
        if location_id > 2**63 - 1 or not Location.objects.filter(pk=location_id).exists():
            raise Http404
        scope = str(location_id)
    return scope


def location_scope(request):
    if "location" in request.GET:
        return validate_scope(request.GET.get("location", "all"))
    preferences = (
        UserCellarSettings.objects.filter(user=request.user)
        .select_related("default_location")
        .first()
        if request.user.is_authenticated
        else None
    )
    location = preferences.default_location if preferences else None
    if location and not location.archived:
        return str(location.pk)
    return "all"


def scoped(bottles, scope):
    if scope == "all":
        return bottles
    return bottles.filter(location_id=None if scope == "unassigned" else int(scope))


def query_text(request):
    return request.GET.get("q", "").strip()[:200]


def with_query(url, values):
    values = {key: value for key, value in values.items() if value != ""}
    return url + ("?" + urlencode(values) if values else "")


def cellar_url(scope, query=""):
    return with_query(reverse("cellar"), {"location": scope, "q": query})


def catalogue_url(request):
    return with_query(
        reverse("wines"),
        {
            "archived": "1" if request.GET.get("archived") == "1" else "",
            "q": query_text(request),
            "type": request.GET.get("type", ""),
            "sort": request.GET.get("sort", ""),
        },
    )


def context_suffix(request, return_to=""):
    values = {"location": location_scope(request), "q": query_text(request)}
    if request.GET.get("from") == "wines":
        values.update(
            {
                "from": "wines",
                "archived": request.GET.get("archived", ""),
                "type": request.GET.get("type", ""),
                "sort": request.GET.get("sort", ""),
            }
        )
    if return_to:
        values["return_to"] = return_to
    return "?" + urlencode(values)


def attach_user_reviews(wines, actor):
    reviews = Review.objects.filter(author=actor, wine_id__in=[wine.pk for wine in wines])
    by_wine = {review.wine_id: review for review in reviews}
    for wine in wines:
        wine.user_review = by_wine.get(wine.pk)
        wine.display_score = wine.user_review.score if wine.user_review else wine.latest_score
        wine.review_token = uuid.uuid4()


def saved(request, text, *tokens):
    messages.success(request, text)
    messages.info(request, request.get_full_path(), extra_tags="completed-draft")
    for token in dict.fromkeys(str(token) for token in tokens if token):
        # The browser clears the draft that produced this save after the server confirms it, so a
        # revisited form starts from a fresh token instead of replaying the old operation.
        messages.info(request, token, extra_tags="completed-operation")


def form_page(request, form, title, back_url, **extra):
    return render(
        request,
        "cellar/form.html",
        {
            "form": form,
            "title": title,
            "back_url": back_url,
            **extra,
        },
    )


def service_error(form, exc):
    if isinstance(exc, ValidationError):
        form.add_error(None, "; ".join(exc.messages))
    elif isinstance(exc, ObjectDoesNotExist):
        form.add_error(None, _("The selected record no longer exists. Review your choices."))
    else:
        form.add_error(None, _("The cellar is busy. Your input is preserved; try saving again."))


def cellar(request):
    scope = location_scope(request)
    query = query_text(request)
    bottles = scoped(Bottle.objects.filter(state=Bottle.State.AVAILABLE), scope)
    counts = dict(
        bottles.values("wine_id").annotate(total=Count("pk")).values_list("wine_id", "total")
    )
    wines = list(card_data(search_wines(Wine.objects.filter(pk__in=counts), query)))
    for wine in wines:
        wine.available_count = counts[wine.pk]
        wine.operation_token = uuid.uuid4()
    attach_user_reviews(wines, request.user)
    locations = list(location_options(scope))
    return render(
        request,
        "cellar/cellar.html",
        {
            "wines": wines,
            "bottle_count": sum(wine.available_count for wine in wines),
            "locations": locations,
            "show_locations": len(locations) > 1,
            "scope": scope,
            "cellar_url": cellar_url(scope, query),
            "clear_url": cellar_url(scope),
            "clear_filters_url": with_query(reverse("cellar"), {"location": "all"}),
            "q": query,
            "today": timezone.localdate().isoformat(),
            "context_suffix": context_suffix(request),
            "review_context_suffix": context_suffix(request, "cellar"),
        },
    )


def wines(request):
    archived = request.GET.get("archived") == "1"
    query = query_text(request)
    selected_type = request.GET.get("type", "").strip()
    if selected_type and selected_type not in Wine.Type.values:
        raise Http404
    selected_sort = request.GET.get("sort", "title") or "title"
    if selected_sort not in {"title", "wine_added", "bottle_added"}:
        raise Http404

    queryset = Wine.objects.filter(archived=archived)
    if selected_type:
        queryset = queryset.filter(wine_type=selected_type)
    queryset = search_wines(queryset, query)
    if selected_sort == "bottle_added":
        queryset = queryset.annotate(latest_bottle_added=Max("bottles__acquired_at")).order_by(
            F("latest_bottle_added").desc(nulls_last=True), "-pk"
        )
    elif selected_sort == "wine_added":
        queryset = queryset.order_by("-created_at", "-pk")
    else:
        queryset = queryset.order_by("name", "pk")
    wine_list = list(card_data(queryset))
    attach_user_reviews(wine_list, request.user)

    sort_value = selected_sort if selected_sort != "title" else ""
    archived_value = "1" if archived else ""
    context_values = {
        "from": "wines",
        "q": query,
        "archived": archived_value,
        "type": selected_type,
        "sort": sort_value,
    }
    return render(
        request,
        "cellar/wines.html",
        {
            "wines": wine_list,
            "archived": archived,
            "q": query,
            "selected_type": selected_type,
            "selected_sort": selected_sort,
            "type_choices": Wine.Type.choices,
            "sort_choices": [
                ("title", _("Title")),
                ("wine_added", _("Wine added")),
                ("bottle_added", _("Bottle added")),
            ],
            "today": timezone.localdate().isoformat(),
            "clear_url": with_query(
                reverse("wines"),
                {"archived": archived_value, "type": selected_type, "sort": sort_value},
            ),
            "clear_filters_url": with_query(
                reverse("wines"), {"archived": archived_value, "sort": sort_value}
            ),
            "active_url": with_query(
                reverse("wines"), {"q": query, "type": selected_type, "sort": sort_value}
            ),
            "archived_url": with_query(
                reverse("wines"),
                {
                    "q": query,
                    "archived": "1",
                    "type": selected_type,
                    "sort": sort_value,
                },
            ),
            "context_suffix": with_query("", context_values),
            "review_context_suffix": with_query("", {**context_values, "return_to": "wines"}),
        },
    )


@require_http_methods(["GET", "POST"])
def wine_create(request):
    form = WineForm(request.POST if request.method == "POST" else None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            save_wine_form(form)
        except (OSError, OperationalError, IntegrityError, ValidationError) as exc:
            wine_save_error(form, exc)
        else:
            saved(request, _("Wine saved. Add bottles from Cellar when you are ready."))
            return redirect(catalogue_url(request))
    return form_page(
        request,
        form,
        _("Add wine"),
        catalogue_url(request),
        import_url=reverse("wine_import"),
        is_wine_form=True,
    )


def wine_save_error(form, exc):
    if isinstance(exc, OSError):
        form.add_error(
            "photo", _("The photo could not be saved. Choose it again, or save without a photo.")
        )
    else:
        service_error(form, exc)


@require_http_methods(["GET", "POST"])
def wine_import(request):
    article = (request.POST.get("article_number") or request.GET.get("article") or "").strip()
    query = query_text(request) or request.POST.get("name", "").strip()[:200]
    page_text = request.GET.get("page", "")
    page = int(page_text) if page_text.isdigit() else 1
    existing = Wine.objects.filter(article_number=article).first() if article.isdigit() else None
    if existing:
        messages.info(request, _("That product is already in your catalogue."))
        return redirect("wine_detail", pk=existing.pk)
    if article:
        try:
            product, failure = systembolaget.product(article), None
        except ProviderError as exc:
            product, failure = None, exc.reason
        except ValueError:
            # The article field is free text, so digits are not guaranteed.
            product, failure = None, "invalid_article"
        if product and product.category != systembolaget.WINE_CATEGORY:
            # Search filters wine-only; a direct article lookup must not import anything else.
            product = None
        if failure and request.method == "GET":
            messages.error(request, imports.message(failure))
            return redirect(with_query(reverse("wine_import"), {"q": query}))
        if failure is None and product is None:
            messages.error(request, _("Systembolaget has no wine with that article number."))
            return redirect(with_query(reverse("wine_import"), {"q": query}))
        if failure:
            # A failed lookup must not discard corrections already typed into this form.
            messages.error(request, imports.message(failure))
        form = ImportWineForm(
            request.POST if request.method == "POST" else None,
            request.FILES or None,
            initial=imports.initial(product) if product else None,
        )
        if request.method == "POST" and form.is_valid():
            imports.apply_provider_fields(form.instance, product)
            try:
                save_wine_form(form)
            except (OSError, OperationalError, IntegrityError, ValidationError) as exc:
                wine_save_error(form, exc)
            else:
                if not form.cleaned_data.get("photo"):
                    imports.save_product_image(form.instance, product)
                imports.save_product_aroma(form.instance, product)
                saved(request, _("Wine saved. Add bottles from Cellar when you are ready."))
                return redirect("wine_detail", pk=form.instance.pk)
        return form_page(
            request,
            form,
            _("Import wine"),
            with_query(reverse("wine_import"), {"q": query}),
            subtitle=_("Check the details from Systembolaget. The wine is saved without bottles."),
            is_wine_form=True,
        )
    products, next_page, failed = (), None, False
    wine_type = request.GET.get("type", "").strip()
    if wine_type not in imports.TYPE_TO_CATEGORY:
        wine_type = ""
    if request.method == "POST":
        # The search button in the Add wine form posts the name it should look up.
        return redirect(with_query(reverse("wine_import"), {"q": query}))
    if query:
        try:
            if wine_type:
                found = systembolaget.search(query, page, imports.TYPE_TO_CATEGORY[wine_type])
            else:
                found = systembolaget.search(query, page)
        except ProviderError as exc:
            # A provider failure must never read as "no such wine".
            failed = True
            messages.error(request, imports.message(exc.reason))
        else:
            products, next_page = found.products, found.next_page
    return render(
        request,
        "cellar/import.html",
        {
            "q": query,
            "selected_type": wine_type,
            "type_choices": imports.FILTER_TYPES,
            "searched": bool(query) and not failed,
            "groups": imports.groups(products),
            "back_url": catalogue_url(request),
            "manual_url": reverse("wine_create"),
            "previous_url": with_query(
                reverse("wine_import"), {"q": query, "type": wine_type, "page": page - 1}
            )
            if page > 1
            else "",
            "next_url": with_query(
                reverse("wine_import"), {"q": query, "type": wine_type, "page": next_page}
            )
            if next_page
            else "",
        },
    )


@require_http_methods(["GET"])
def wine_import_image(request, article):
    if not article.isascii() or not article.isdecimal() or len(article) > 20:
        raise Http404
    thumbnail = systembolaget.product_thumbnail(article)
    if thumbnail is None:
        raise Http404
    body, content_type = thumbnail
    response = HttpResponse(body, content_type=content_type)
    response["Cache-Control"] = "private, max-age=1800"
    return response


@require_http_methods(["GET", "POST"])
def wine_edit(request, pk):
    wine = get_object_or_404(Wine, pk=pk)
    form = WineForm(
        request.POST if request.method == "POST" else None, request.FILES or None, instance=wine
    )
    if request.method == "POST" and form.is_valid():
        try:
            save_wine_form(form)
        except (OSError, OperationalError, IntegrityError, ValidationError) as exc:
            wine_save_error(form, exc)
        else:
            saved(request, _("Wine saved."))
            return redirect(catalogue_url(request))
    user_photo = wine.images.filter(source="user", active=True).first()
    display_photo = user_photo or wine.images.filter(active=True).first()
    wine_used = wine.bottles.exists() or wine.reviews.exists()
    return form_page(
        request,
        form,
        _("Edit wine"),
        catalogue_url(request),
        wine=wine,
        wine_used=wine_used,
        user_photo=user_photo,
        display_photo=display_photo,
        retire_url=reverse("wine_retire", args=[wine.pk]) + context_suffix(request),
        context_suffix=context_suffix(request),
        is_wine_form=True,
    )


@require_http_methods(["GET", "POST"])
def wine_retire(request, pk):
    wine = get_object_or_404(Wine, pk=pk)
    used = wine.bottles.exists() or wine.reviews.exists()
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in {"archive", "restore", "delete"}:
            return HttpResponseBadRequest(_("Choose a wine action."))
        with transaction.atomic():
            wine = get_object_or_404(Wine, pk=pk)
            used = wine.bottles.exists() or wine.reviews.exists()
            if action == "delete" and not used:
                delete_unused_wine(wine)
            else:
                wine.archived = action != "restore"
                wine.save(update_fields=["archived"])
        saved(request, _("Catalogue updated."))
        return redirect(catalogue_url(request))
    action = "restore" if wine.archived else "archive" if used else "delete"
    return render(
        request,
        "cellar/retire.html",
        {"wine": wine, "used": used, "action": action, "back_url": catalogue_url(request)},
    )


def wine_detail(request, pk):
    wine = get_object_or_404(card_data(Wine.objects.all()), pk=pk)
    wine.review_token = uuid.uuid4()
    wine.user_review = Review.objects.filter(wine=wine, author=request.user).first()
    wine.display_score = wine.user_review.score if wine.user_review else wine.latest_score
    scope = location_scope(request)
    available = scoped(
        wine.bottles.filter(state=Bottle.State.AVAILABLE).select_related("wine", "location"),
        scope,
    )
    add_values = request.GET.dict()
    add_values.update({"wine": wine.pk, "return_to": "detail", "location": scope})
    return render(
        request,
        "cellar/detail.html",
        {
            "wine": wine,
            "groups": bottle_groups(list(available)),
            "total": available.count(),
            "scope": scope,
            "today": timezone.localdate().isoformat(),
            "back_url": catalogue_url(request)
            if request.GET.get("from") == "wines"
            else cellar_url(scope, query_text(request)),
            "from_wines": request.GET.get("from") == "wines",
            "context_suffix": context_suffix(request),
            "review_context_suffix": context_suffix(request, "detail"),
            "bottle_add_url": with_query(reverse("bottle_add"), add_values),
            "reviews": wine.reviews.select_related("author"),
        },
    )


@require_http_methods(["GET", "POST"])
def bottle_add(request):
    scope = location_scope(request)
    selected_wine = None
    selected_value = request.POST.get("wine") or request.GET.get("wine", "")
    if selected_value.isascii() and selected_value.isdecimal() and len(selected_value) <= 19:
        selected_id = int(selected_value)
        if selected_id <= 2**63 - 1:
            selected_wine = Wine.objects.filter(pk=selected_id).first()

    return_to = request.POST.get("return_to") or request.GET.get("return_to")
    if return_to == "detail" and selected_wine is not None:
        back_url = reverse("wine_detail", args=[selected_wine.pk]) + context_suffix(request)
    elif request.GET.get("from") == "wines":
        back_url = catalogue_url(request)
    else:
        back_url = cellar_url(scope, query_text(request))

    initial = {}
    if selected_wine is not None and not selected_wine.archived:
        initial = {
            "wine": selected_wine.pk,
            "vintage_year": selected_wine.vintage_year,
            "purchase_price": selected_wine.retail_price,
        }
    form = AddBottlesForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            operation = add_bottles(actor=request.user, **form.service_data())
        except (ValidationError, ObjectDoesNotExist, OperationalError) as exc:
            service_error(form, exc)
        else:
            saved(request, _("Bottles added."), operation.token, form.cleaned_data.get("token"))
            return redirect(back_url)
    wine_defaults = {
        str(option.pk): {
            "vintage_year": option.vintage_year,
            "purchase_price": str(option.retail_price) if option.retail_price is not None else None,
        }
        for option in form.fields["wine"].queryset
    }
    return form_page(
        request,
        form,
        _("Add bottles"),
        back_url,
        no_wines=not form.is_bound and not Wine.objects.filter(archived=False).exists(),
        wine_defaults=wine_defaults,
    )


@require_http_methods(["GET", "POST"])
def bottle_edit(request, pk):
    bottle = get_object_or_404(Bottle.objects.select_related("wine", "location"), pk=pk)
    back_url = reverse("wine_detail", args=[bottle.wine_id]) + context_suffix(request)
    initial = {
        "location": bottle.location,
        "vintage_year": bottle.vintage_year,
        "purchase_price": bottle.purchase_price,
        "version": bottle.version,
    }
    form = EditBottleForm(
        request.POST if request.method == "POST" else None,
        initial=initial,
        current_location=bottle.location_id,
    )
    stale_draft = False
    if request.method == "POST" and form.is_valid():
        try:
            operation = edit_bottle(actor=request.user, bottle_id=pk, **form.service_data())
        except (ValidationError, ObjectDoesNotExist, OperationalError) as exc:
            service_error(form, exc)
            stale_draft = isinstance(exc, StaleBottleError)
        else:
            saved(request, _("Bottle saved."), operation.token, form.cleaned_data.get("token"))
            return redirect(back_url)
    return form_page(
        request,
        form,
        _("Edit bottle"),
        back_url,
        subtitle=bottle.wine.name,
        stale_draft=stale_draft,
    )


@require_http_methods(["POST"])
def consume(request, pk):
    wine = get_object_or_404(Wine, pk=pk)
    scope = location_scope(request)
    form = ConsumeForm(request.POST)
    groups = []
    if form.is_valid():
        try:
            operation = consume_bottle(
                actor=request.user, wine_id=pk, location_scope=scope, **form.cleaned_data
            )
        except ChooseBottleGroup as exc:
            groups = exc.groups
        except (ValidationError, ObjectDoesNotExist, OperationalError) as exc:
            service_error(form, exc)
        else:
            saved(
                request, _("One bottle consumed."), operation.token, form.cleaned_data.get("token")
            )
            return redirect(cellar_url(scope, query_text(request)))
    return render(
        request,
        "cellar/consume.html",
        {
            "form": form,
            "groups": groups,
            "wine": wine,
            "back_url": cellar_url(scope, query_text(request)),
        },
    )


def _vintage_text(values):
    year = values.get("vintage_year")
    if year is not None:
        return str(year)
    if values.get("vintage_kind") == "non_vintage":
        return _("Non-vintage")
    return _("Unknown")


def _location_text(values):
    return values.get("location_name") or _("Unassigned")


def _price_text(values):
    price = values.get("purchase_price")
    return f"{price} kr" if price is not None else _("Price unknown")


def _state_text(values):
    state = values.get("state")
    if state == "available":
        return _("Available")
    if state == "consumed":
        return _("Consumed")
    return _("Removed")


def _event_diffs(previous, current):
    diffs = []
    if _vintage_text(previous) != _vintage_text(current):
        diffs.append((_("Vintage"), _vintage_text(previous), _vintage_text(current)))
    if _location_text(previous) != _location_text(current):
        diffs.append((_("Location"), _location_text(previous), _location_text(current)))
    if _price_text(previous) != _price_text(current):
        diffs.append((_("Price"), _price_text(previous), _price_text(current)))
    if previous.get("state") != current.get("state"):
        diffs.append((_("State"), _state_text(previous), _state_text(current)))
    return diffs


def _timeline_entry(operation):
    if operation.kind == "review":
        review = operation.review
        return {
            "operation": operation,
            "kind": "review",
            "action": _("Review"),
            "wine_id": review.wine_id,
            "wine_name": review.wine.name,
            "review": review,
            "count": 0,
            "bottle_id": None,
            "diffs": [],
            "snapshot": "",
        }
    events = list(operation.events.all())
    if not events:
        return {
            "operation": operation,
            "kind": "location",
            "action": _("Location management"),
            "wine_id": None,
            "wine_name": "",
            "review": None,
            "count": 0,
            "bottle_id": None,
            "diffs": [],
            "snapshot": "",
        }
    first = events[0]
    last = events[-1]
    bottle_ids = {event.bottle_id for event in events}
    count = len(bottle_ids)
    wine_ids = {event.bottle.wine_id for event in events}
    wine_id = first.bottle.wine_id if len(wine_ids) == 1 else None
    wine_name = first.current.get("wine_name", "") if len(wine_ids) == 1 else ""
    action = " · ".join(dict.fromkeys(event.get_reason_display() for event in events))
    diffs = []
    snapshot = ""
    if first.previous:
        if count == 1:
            diffs = _event_diffs(first.previous, last.current)
        else:
            # Summarize bulk moves (e.g., location reassignment) concisely.
            prev_loc = _location_text(first.previous)
            curr_loc = _location_text(last.current)
            if prev_loc != curr_loc:
                diffs = [(_("Location"), prev_loc, curr_loc)]
        if not diffs and first.reason in {
            "consume",
            "gift",
            "loss",
            "adjustment",
            "move",
            "correct",
        }:
            snapshot = " · ".join(
                [
                    _vintage_text(last.current),
                    _location_text(last.current),
                    _price_text(last.current),
                ]
            )
    else:
        snapshot = " · ".join(
            [
                _vintage_text(last.current),
                _location_text(last.current),
                _price_text(last.current),
            ]
        )
    return {
        "operation": operation,
        "kind": first.reason,
        "action": action,
        "wine_id": wine_id,
        "wine_name": wine_name,
        "review": None,
        "count": count,
        "bottle_id": first.bottle_id if count == 1 else None,
        "diffs": diffs,
        "snapshot": snapshot,
    }


def timeline(request):
    wine_id = request.GET.get("wine", "")
    reason = request.GET.get("action", "")
    operations = (
        InventoryOperation.objects.exclude(kind="review_edit")
        .select_related("actor", "review__wine")
        .prefetch_related(
            Prefetch(
                "events",
                queryset=InventoryEvent.objects.select_related("bottle"),
            )
        )
    )
    if wine_id:
        if (
            not wine_id.isascii()
            or not wine_id.isdecimal()
            or len(wine_id) > 19
            or int(wine_id) > 2**63 - 1
        ):
            raise Http404
        operations = operations.filter(
            Q(events__bottle__wine_id=wine_id) | Q(review__wine_id=wine_id)
        )
    if reason:
        if reason == "review":
            operations = operations.filter(kind="review")
        elif reason == "location":
            operations = operations.filter(kind="location")
        elif reason in InventoryEvent.Reason.values:
            operations = operations.filter(events__reason=reason)
        else:
            raise Http404
    limited = operations.distinct()[:100]
    return render(
        request,
        "cellar/timeline.html",
        {
            "operations": limited,
            "entries": [_timeline_entry(op) for op in limited],
            "wines": Wine.objects.all(),
            "wine_filter": wine_id,
            "action_filter": reason,
            "actions": list(InventoryEvent.Reason.choices)
            + [("review", _("Review")), ("location", _("Location management"))],
        },
    )


def settings_context(request, **extra):
    preferences = CellarSettings.objects.filter(pk=1).first() or CellarSettings()
    user_preferences = UserCellarSettings.objects.filter(user=request.user).first()
    if user_preferences is None:
        user_preferences = UserCellarSettings(user=request.user)
    return {
        "form": LocationForm(),
        "store_form": StoreForm(instance=preferences),
        "default_location_form": DefaultLocationForm(instance=user_preferences),
        "locations": Location.objects.all(),
        "active_locations": Location.objects.filter(archived=False),
        "archived_locations": Location.objects.filter(archived=True),
        "export_locations": location_options(),
        "export_scope": "all",
        **extra,
    }


@require_http_methods(["GET", "POST"])
def settings_page(request):
    form = LocationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save()
        saved(request, _("Location saved."))
        return redirect("settings")
    return render(request, "cellar/settings.html", settings_context(request, form=form))


@require_http_methods(["POST"])
def default_location_save(request):
    preferences = UserCellarSettings.objects.filter(user=request.user).first()
    if preferences is None:
        preferences = UserCellarSettings(user=request.user)
    form = DefaultLocationForm(request.POST, instance=preferences)
    if form.is_valid():
        UserCellarSettings.objects.update_or_create(
            user=request.user,
            defaults={"default_location": form.cleaned_data["default_location"]},
        )
        saved(request, _("Default location saved."))
        return redirect("settings")
    return render(
        request,
        "cellar/settings.html",
        settings_context(request, default_location_form=form),
    )


@require_http_methods(["GET", "POST"])
def location_edit(request, pk):
    location = get_object_or_404(Location, pk=pk)
    form = LocationForm(request.POST if request.method == "POST" else None, instance=location)
    if request.method == "POST" and form.is_valid():
        form.save()
        saved(request, _("Location saved."))
        return redirect("settings")
    return form_page(request, form, _("Rename location"), reverse("settings"))


@require_http_methods(["GET", "POST"])
def bottle_remove(request, pk):
    bottle = get_object_or_404(Bottle.objects.select_related("wine", "location"), pk=pk)
    scope = location_scope(request)
    bottle_scope = str(bottle.location_id) if bottle.location_id else "unassigned"
    outside_scope = scope != "all" and bottle_scope != scope
    # Bound submissions must reach the service's version and scope checks.
    if request.method == "GET" and outside_scope:
        raise Http404
    reload_url = (
        with_query(request.path, {**request.GET.dict(), "location": bottle_scope})
        if outside_scope
        else request.get_full_path()
    )
    back_url = reverse("wine_detail", args=[bottle.wine_id]) + context_suffix(request)
    form = RemoveBottleForm(
        request.POST if request.method == "POST" else None, initial={"version": bottle.version}
    )
    stale_draft = False
    if request.method == "POST" and form.is_valid():
        try:
            operation = remove_bottle(
                actor=request.user, bottle_id=pk, location_scope=scope, **form.cleaned_data
            )
        except (ValidationError, ObjectDoesNotExist, OperationalError) as exc:
            service_error(form, exc)
            stale_draft = isinstance(exc, StaleBottleError)
        else:
            saved(
                request,
                _("Bottle removed. Its history is preserved."),
                operation.token,
                form.cleaned_data.get("token"),
            )
            return redirect(back_url)
    return form_page(
        request,
        form,
        _("Remove bottle"),
        back_url,
        subtitle=bottle.wine.name,
        stale_draft=stale_draft,
        reload_url=reload_url,
    )


def review_back_url(request, wine):
    return_to = request.POST.get("return_to") or request.GET.get("return_to")
    if return_to == "wines":
        return catalogue_url(request)
    if return_to == "cellar":
        return cellar_url(location_scope(request), query_text(request))
    return reverse("wine_detail", args=[wine.pk]) + context_suffix(request)


@require_http_methods(["GET", "POST"])
def review_add(request, pk):
    wine = get_object_or_404(Wine, pk=pk)
    back_url = review_back_url(request, wine)
    form = ReviewForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            operation = append_review(actor=request.user, wine_id=pk, **form.cleaned_data)
        except (ValidationError, ObjectDoesNotExist, OperationalError, IntegrityError) as exc:
            service_error(form, exc)
        else:
            saved(request, _("Review saved."), operation.token, form.cleaned_data.get("token"))
            return redirect(back_url)
    return form_page(request, form, _("Add review"), back_url, subtitle=wine.name)


@require_http_methods(["GET", "POST"])
def review_edit(request, pk, review_pk):
    review = get_object_or_404(
        Review.objects.select_related("wine"),
        pk=review_pk,
        wine_id=pk,
        author=request.user,
    )
    back_url = review_back_url(request, review.wine)
    form = ReviewForm(request.POST if request.method == "POST" else None, instance=review)
    if request.method == "POST" and form.is_valid():
        try:
            operation = edit_review(actor=request.user, review_id=review.pk, **form.cleaned_data)
        except (ValidationError, ObjectDoesNotExist, OperationalError, IntegrityError) as exc:
            service_error(form, exc)
        else:
            saved(request, _("Review saved."), operation.token, form.cleaned_data.get("token"))
            return redirect(back_url)
    return form_page(request, form, _("Edit review"), back_url, subtitle=review.wine.name)


@require_http_methods(["GET"])
def wine_image(request, pk, variant):
    image = get_object_or_404(WineImage, pk=pk)
    return FileResponse(
        open_variant(image, variant),
        content_type="image/webp",
        filename=f"wine-{image.wine_id}.webp",
    )


@require_http_methods(["GET", "POST"])
def location_retire(request, pk):
    location = get_object_or_404(Location, pk=pk)
    form = RetireLocationForm(request.POST if request.method == "POST" else None, location=location)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data.copy()
        target = data.pop("target")
        try:
            operation = retire_location(
                actor=request.user, location_id=pk, target_id=target.pk if target else None, **data
            )
        except (ValidationError, ObjectDoesNotExist, OperationalError) as exc:
            service_error(form, exc)
        else:
            saved(
                request,
                _("Location updated. Bottle history is preserved."),
                operation.token,
                data.get("token"),
            )
            return redirect("settings")
    return form_page(
        request, form, _("Manage location"), reverse("settings"), subtitle=location.name
    )


@require_http_methods(["POST"])
def store_save(request):
    preferences = CellarSettings.objects.filter(pk=1).first() or CellarSettings()
    form = StoreForm(request.POST, instance=preferences)
    if form.is_valid():
        form.save()
        saved(request, _("Preferred store saved."))
        return redirect("settings")
    return render(request, "cellar/settings.html", settings_context(request, store_form=form))


@require_http_methods(["GET"])
def store_search(request):
    query = request.GET.get("store_q", "").strip()[:200]
    stores, error = (), ""
    if query:
        try:
            stores = systembolaget.search_stores(query)
        except ProviderError as exc:
            error = imports.store_message(exc.reason)
    context = {
        "store_q": query,
        "store_results": stores,
        "store_searched": bool(query) and not error,
        "store_search_error": error,
    }
    if request.headers.get("HX-Request") == "true":
        return render(request, "cellar/store_search_results.html", context)
    return render(request, "cellar/settings.html", settings_context(request, **context))


@require_http_methods(["POST"])
def markdown_generate(request, kind):
    if kind == "wines":
        extra = {"wines_markdown": all_wines_markdown()}
    elif kind == "bottles":
        scope = validate_scope(request.POST.get("location", "all"))
        extra = {
            "bottles_markdown": current_bottles_markdown(scope),
            "export_scope": scope,
            "export_locations": location_options(scope),
        }
    else:
        raise Http404
    return render(request, "cellar/settings.html", settings_context(request, **extra))


def token_list(owner):
    now = timezone.now()
    entries = []
    for token in ApiToken.objects.filter(owner=owner).order_by("-created_at"):
        revoked = token.revoked_at is not None
        expired = token.expires_at is not None and token.expires_at <= now
        if revoked:
            status = _("Revoked")
        elif expired:
            status = _("Expired")
        else:
            status = _("Valid")
        entries.append({"token": token, "status": status, "revoked": revoked})
    return entries


@require_http_methods(["GET", "POST"])
def tokens_page(request):
    form = TokenForm(request.POST if request.method == "POST" else None)
    secret = None
    if request.method == "POST" and form.is_valid():
        # The token row is listed below; only the once-shown secret is needed here.
        secret = issue_api_token(owner=request.user, name=form.cleaned_data["name"])[1]
        saved(request, _("Token created. Copy the secret now; it is not shown again."))
        form = TokenForm()
    # Rendered directly rather than post/redirect/get on purpose: the one-time
    # secret cannot survive a redirect, so a browser refresh re-submits the mint
    # and shows a second secret while the first is lost. Accepted tradeoff.
    return render(
        request,
        "cellar/tokens.html",
        {
            "form": form,
            "entries": token_list(request.user),
            "new_secret": secret,
        },
    )


@require_http_methods(["POST"])
def token_revoke(request, pk):
    token = get_object_or_404(ApiToken, pk=pk, owner=request.user)
    if token.revoked_at is None:
        token.revoked_at = timezone.now()
        token.save(update_fields=["revoked_at"])
    saved(request, _("Token revoked."))
    return redirect("tokens")
