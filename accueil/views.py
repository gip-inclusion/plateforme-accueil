import hmac
import urllib.parse
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import logout
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import cache_page
from django.views.decorators.csrf import csrf_exempt

from accueil import blog, cities as city_lookup, content, platform_urls
from accueil.sections.hero import Hero


@cache_page(timedelta(minutes=1).total_seconds())
def index(request):
    return render(
        request,
        "accueil/index.html",
        {
            "config": {"frame-ancestors": settings.SECURE_CSP["frame-ancestors"]},
            "sections": content.page_sections(),
            # `/?type=insertion` lands straight on one search. Resolved
            # server-side, so it works with no JavaScript.
            "selected_search": Hero.resolve_search(request.GET.get("type", "")),
        },
    )


def cities(request):
    return JsonResponse(
        {"results": city_lookup.matches(request.GET.get("q", ""))},
        headers={"Access-Control-Allow-Origin": "*"},
    )


def logout_url(request):
    logout(request)
    return redirect("index")


def search(request):
    """Dispatch the hero's single search form to the right external site.

    The target is never built from the request: "type" is only ever a key into
    `Hero.searches`. Building a URL from it would be an open redirect.
    """
    requested_type = Hero.resolve_search(request.GET.get("type", ""))
    target = Hero.searches[requested_type]

    # The slug comes from the autocomplete; with no JavaScript none can be
    # produced, so the typed name is resolved here instead. Les emplois only
    # ever receives the slug it already understands.
    city = request.GET.get("city", "").strip()
    if not city:
        city = city_lookup.exact_slug(request.GET.get("city_name", ""))

    params = {}
    if city:
        params["city"] = city
    # The thematic filter only means anything for "insertion": dropped for the
    # other two, whether stale or tampered with.
    if requested_type == "insertion":
        category = request.GET.get("category", "").strip()
        if category:
            params["category"] = category

    url = platform_urls.url(request, target.results_path)
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return redirect(url)


@csrf_exempt  # called by a scheduler, which has no session: the token is the guard
def blog_import(request):
    """Import the blog's feed now. Called every night by a Scaleway CRON trigger.

    Answers 404 until both a database and `BLOG_IMPORT_TOKEN` are configured,
    so an unconfigured deploy exposes nothing. The token travels as
    `Authorization: Bearer <token>`, a header the trigger is set up to send.
    """
    token = settings.BLOG_IMPORT_TOKEN
    if not token or not settings.DATABASE_CONFIGURED:
        raise Http404
    # Checked after the 404, not by `require_POST`: an unconfigured deploy
    # must not even say that this address answers POST.
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    expected = f"Bearer {token}".encode()
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), expected):
        return HttpResponse(status=403)
    outcome = blog.run("cron")
    # A failed import is a failed run for the scheduler too, so it shows in
    # its logs; the details are recorded for `/edition/` either way.
    return JsonResponse({"ok": outcome.succeeded, "detail": outcome.detail}, status=200 if outcome.succeeded else 502)
