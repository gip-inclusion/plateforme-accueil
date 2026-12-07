"""The « Pratiques métier » blog, copied into the database so the page never
has to reach it.

The blog lives on inclusion.gouv.fr, a Sites Conformes (Wagtail) instance we
deploy unmodified, so it cannot tell us when it publishes. We read its RSS
feed instead — whose address an editor sets in the section, in `/edition/` —
on a schedule and on demand, never while serving a visitor:

- a Scaleway CRON trigger posts to `/blog/import` every night (see `views.py`);
- an editor presses « Importer maintenant » in `/edition/`;
- a developer runs `manage.py import_blog`.

All three call `run()`. The page itself only calls `latest()`, which reads
the database through a short cache and falls back to no articles at all — the
section then shows its link to the blog alone. Like every other read of the
database, it must never stop the page from rendering.
"""

import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree

from defusedxml import DefusedXmlException, DTDForbidden, ElementTree as DefusedElementTree
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.html import strip_tags
from django.utils.text import Truncator

from accueil import uploads


logger = logging.getLogger(__name__)

# The section can show up to this many: no point keeping more.
MAX_ARTICLES = 6

ARTICLES_CACHE_KEY = "blog:articles"
# Imports are nightly; this only bounds how long an import run from
# `/edition/` takes to reach every instance (see `content.OVERRIDES_CACHE_TTL`).
ARTICLES_CACHE_TTL = 60  # seconds

TIMEOUT = 5  # seconds, per request to the blog
# For the whole import, every request included. The trigger and the
# « Importer maintenant » button both run it inside a web request, which
# gunicorn kills at 30 s: stopping well before leaves time to say so.
BUDGET = 20  # seconds
MAX_FEED_BYTES = 1024 * 1024
MAX_PAGE_BYTES = 2 * 1024 * 1024

# `.article__image` renders at most ~448px wide: full width of a one-column
# grid just under the 30rem breakpoint (480px minus the 2 × 1rem section
# padding). Twice that for dense screens, rounded up. 16:9 is the crop the
# blog's own listing applies to the same pictures (DSFR `fr-card__img`), so
# both show the same part of each.
IMAGE_MAX_WIDTH = 900
IMAGE_RATIO = (16, 9)

# Sent instead of urllib's default. ASCII only: Scaleway's object storage, which
# serves the blog's images, answers 500 to a header with an accented letter.
USER_AGENT = "plateforme-accueil (blog import)"

# The only hosts an import ever talks to, redirects included: the blog, and
# the bucket its pictures are served from. The feed's address is editable in
# `/edition/`, but only within the blog's host — an editor's mistake must not
# turn the server into a client for any address on the internet.
BLOG_HOST = "inclusion.gouv.fr"
PICTURE_HOSTS = {"s3.fr-par.scw.cloud"}
ALLOWED_HOSTS = {BLOG_HOST} | PICTURE_HOSTS

# An article's chapô on the page: a feed may carry HTML, and a whole body.
SUMMARY_LENGTH = 300

ATTRIBUTION = {"cron": "tâche planifiée", "edition": "édition", "command": "commande"}


class ImportFailed(Exception):
    """The feed could not be used: what is already stored is kept as is."""


@dataclass
class Outcome:
    succeeded: bool
    detail: str


def latest(count):
    """The `count` most recent articles, as dicts, or `[]` whatever goes wrong."""
    if not settings.DATABASE_CONFIGURED:
        return []

    try:
        articles = cache.get(ARTICLES_CACHE_KEY)
    except Exception:
        articles = None  # a cache outage must not take the page down
    if articles is None:
        from accueil.models import Article

        try:
            articles = list(Article.objects.values("link", "title", "summary", "published_at", "image")[:MAX_ARTICLES])
        except Exception:
            # Unreachable database, missing table: not cached, so it self-heals.
            return []
        try:
            cache.set(ARTICLES_CACHE_KEY, articles, ARTICLES_CACHE_TTL)
        except Exception:
            pass
    return articles[:count]


def validate_feed_url(url):
    """Refuses a feed anywhere but on the blog's host (see `ALLOWED_HOSTS`)."""
    if urllib.parse.urlsplit(url).hostname != BLOG_HOST:
        raise ValidationError(f"Le flux doit être sur {BLOG_HOST}.")


def feed_url():
    """The feed's address: the code's default, or what an editor set instead."""
    from accueil.models import Section
    from accueil.sections.blog import Blog

    row = Section.objects.filter(page__slug="accueil", kind=Blog.key).first()
    return Blog(row.content if row else None).content["feed_url"]


def run(trigger):
    """Import the feed, record how it went, and say so.

    Every network request happens before anything is written, so a failure
    halfway leaves the previous articles untouched.
    """
    from accueil.models import Article, ArticleImport

    deadline = time.monotonic() + BUDGET
    try:
        items, listing = _read_feed(feed_url(), deadline)
        known = dict(Article.objects.filter(link__in=[item["link"] for item in items]).values_list("link", "image"))
        # A thumbnail is fetched once: the blog does not change an article's
        # picture, and a nightly re-download would be waste.
        pictures = _listing_pictures(listing, deadline) if any(not known.get(item["link"]) for item in items) else {}
        missing_images = 0
        for item in items:
            item["image"] = known.get(item["link"]) or _thumbnail(pictures.get(item["link"], ""), deadline)
            missing_images += not item["image"]

        with transaction.atomic():
            # The feed is the list of what is published: an article that
            # left it was unpublished, and must leave the page too.
            Article.objects.exclude(link__in=[item["link"] for item in items]).delete()
            for item in items:
                Article.objects.update_or_create(link=item.pop("link"), defaults=item)
    except ImportFailed as error:
        outcome = Outcome(False, str(error))
    except Exception:
        logger.exception("Blog import failed")
        outcome = Outcome(False, "Erreur inattendue, détaillée dans les journaux.")
    else:
        detail = f"{len(items)} article(s) importé(s)."
        if missing_images and settings.UPLOADS_ENABLED:
            detail += f" {missing_images} sans vignette."
        outcome = Outcome(True, detail)

    try:
        ArticleImport.objects.create(
            trigger=ATTRIBUTION.get(trigger, trigger), succeeded=outcome.succeeded, detail=outcome.detail[:500]
        )
        # The history is a status, not an archive.
        stale = ArticleImport.objects.values_list("pk", flat=True)[50:]
        ArticleImport.objects.filter(pk__in=list(stale)).delete()
    except Exception:
        # The outcome still reaches whoever asked, whatever the database says.
        logger.exception("Blog import could not be recorded")
    return outcome


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only where `_fetch` itself would go."""

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        _check_address(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_Redirects)


def _open(request, timeout):
    return _OPENER.open(request, timeout=timeout)


def _check_address(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise ImportFailed(f"Adresse refusée : {parts.scheme}://{parts.hostname}")


def _fetch(url, limit, deadline):
    """The body at `url`, at most `limit` bytes, before `deadline` or never.

    Read in chunks so that a server trickling bytes in cannot hold the import
    past its budget: each read only waits for what is left of it.
    """
    _check_address(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    chunks, size = [], 0
    with _open(request, timeout=_remaining(deadline)) as response:
        while chunk := response.read(64 * 1024):
            chunks.append(chunk)
            size += len(chunk)
            if size > limit:
                raise ImportFailed("Réponse trop volumineuse.")
            _remaining(deadline)
    return b"".join(chunks)


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise ImportFailed("Le blog a mis trop de temps à répondre.")
    return min(TIMEOUT, left)


def _read_feed(url, deadline):
    """The feed's most recent articles, newest first, and the address of the
    blog's own listing page (the channel's `<link>`), or `ImportFailed`."""
    try:
        validate_feed_url(url)
    except ValidationError as error:
        raise ImportFailed(error.messages[0]) from error
    try:
        data = _fetch(url, MAX_FEED_BYTES, deadline)
    except ImportFailed:
        raise
    except Exception as error:
        # The editor sees this; the cause, which may name hosts or addresses,
        # goes to the logs only.
        logger.warning("Blog feed unreachable: %r", error)
        raise ImportFailed("Flux injoignable.") from error

    try:
        # defusedxml refuses a DTD, entities and external references,
        # whatever the document's encoding: an RSS feed has use for neither.
        channel = DefusedElementTree.fromstring(data, forbid_dtd=True).find("channel")
    except DTDForbidden as error:
        raise ImportFailed("Flux refusé : il déclare un DOCTYPE.") from error
    except (ElementTree.ParseError, DefusedXmlException) as error:
        raise ImportFailed("Flux illisible : ce n'est pas du XML valide.") from error
    if channel is None:
        raise ImportFailed("Flux illisible : ce n'est pas un flux RSS.")

    items = []
    for element in channel.iter("item"):
        item = _item(element, BLOG_HOST)
        if item is not None:
            items.append(item)
    if not items:
        # A blog does not go from some articles to none overnight: more likely
        # a broken feed, and emptying the section would be the wrong answer.
        raise ImportFailed("Le flux ne contient aucun article : rien n'a été modifié.")
    items.sort(key=lambda item: item["published_at"], reverse=True)
    listing = (channel.findtext("link") or "").strip()
    if urllib.parse.urlsplit(listing).hostname != BLOG_HOST:
        listing = ""
    return items[:MAX_ARTICLES], listing


def _item(element, host):
    """One `<item>` as the model's fields, or `None` if it cannot be shown."""
    link = (element.findtext("link") or "").strip()
    title = (element.findtext("title") or "").strip()
    try:
        published_at = parsedate_to_datetime((element.findtext("pubDate") or "").strip())
    except TypeError, ValueError:
        published_at = None
    parts = urllib.parse.urlsplit(link)
    # Only the blog's own pages: the page links there with `target="_top"`,
    # and a feed is no reason to send visitors anywhere else.
    if parts.scheme != "https" or parts.hostname != host or not title or published_at is None:
        logger.warning("Blog feed item skipped: %r", link or title)
        return None
    if published_at.tzinfo is None:
        return None
    return {
        "link": link[:500],
        "title": title[:300],
        "summary": Truncator(strip_tags(element.findtext("description") or "").strip()).chars(SUMMARY_LENGTH),
        "published_at": published_at,
    }


class _ListingCards(HTMLParser):
    """Pairs each article with its picture on the blog's listing page.

    The feed carries no picture, and every article's `og:image` is the same
    site-wide one: the picture an editor chose for an article only shows on
    the listing, as a DSFR card (`fr-card`) holding both the article's link
    and its `<img>`. Cards do not nest, so the first link and the first image
    met after a card opens belong to it.
    """

    def __init__(self, base):
        super().__init__()
        self.base = base
        self.cards = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and "fr-card" in (attrs.get("class") or "").split():
            self.cards.append({"link": "", "image": ""})
        elif self.cards and tag == "a" and not self.cards[-1]["link"]:
            self.cards[-1]["link"] = urllib.parse.urljoin(self.base, attrs.get("href") or "")
        elif self.cards and tag == "img" and not self.cards[-1]["image"]:
            self.cards[-1]["image"] = attrs.get("src") or ""


def _listing_pictures(listing, deadline):
    """Article link -> picture address, as the blog's listing shows them.

    Empty when there is no listing or it cannot be read: articles then come
    in without a picture, and are retried at the next import.
    """
    if not listing or not settings.UPLOADS_ENABLED:
        return {}
    try:
        parser = _ListingCards(listing)
        parser.feed(_fetch(listing, MAX_PAGE_BYTES, deadline).decode("utf-8", "replace"))
    except (ImportFailed, OSError, ValueError) as error:
        logger.warning("Blog listing unreadable at %s: %r", listing, error)
        return {}
    return {card["link"]: card["image"] for card in parser.cards if card["link"] and card["image"]}


def _thumbnail(source, deadline):
    """The picture at `source`, stored as an upload, or `""`.

    Copied rather than linked: the blog serves its images through signed
    bucket URLs that expire within the hour. Never fatal — a missing picture
    leaves a card without one, not the page without articles.
    """
    if not source or not settings.UPLOADS_ENABLED or urllib.parse.urlsplit(source).scheme != "https":
        return ""
    try:
        data = _fetch(source, uploads.MAX_BYTES, deadline)
        return uploads.store(ContentFile(data), max_width=IMAGE_MAX_WIDTH, ratio=IMAGE_RATIO)
    except (ImportFailed, ValidationError, OSError, ValueError) as error:
        # Without the query string: it is a signature, valid for an hour.
        logger.warning("No thumbnail from %s: %r", source.split("?")[0], error)
        return ""
