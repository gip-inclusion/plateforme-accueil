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
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction

from accueil import uploads


logger = logging.getLogger(__name__)

# The section can show up to this many: no point keeping more.
MAX_ARTICLES = 6

ARTICLES_CACHE_KEY = "blog:articles"
# Imports are nightly; this only bounds how long an import run from
# `/edition/` takes to reach every instance (see `content.OVERRIDES_CACHE_TTL`).
ARTICLES_CACHE_TTL = 60  # seconds

TIMEOUT = 5  # seconds, per request to the blog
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

    try:
        items, listing = _read_feed(feed_url())
        known = dict(Article.objects.filter(link__in=[item["link"] for item in items]).values_list("link", "image"))
        # A thumbnail is fetched once: the blog does not change an article's
        # picture, and a nightly re-download would be waste.
        pictures = _listing_pictures(listing) if any(not known.get(item["link"]) for item in items) else {}
        missing_images = 0
        for item in items:
            item["image"] = known.get(item["link"]) or _thumbnail(pictures.get(item["link"], ""))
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

    ArticleImport.objects.create(
        trigger=ATTRIBUTION.get(trigger, trigger), succeeded=outcome.succeeded, detail=outcome.detail[:500]
    )
    # The history is a status, not an archive.
    stale = ArticleImport.objects.values_list("pk", flat=True)[50:]
    ArticleImport.objects.filter(pk__in=list(stale)).delete()
    # Only this process; other instances catch up within the TTL.
    cache.delete(ARTICLES_CACHE_KEY)
    return outcome


def _fetch(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ImportFailed(f"Réponse trop volumineuse : {url}")
    return data


def _read_feed(url):
    """The feed's most recent articles, newest first, and the address of the
    blog's own listing page (the channel's `<link>`), or `ImportFailed`."""
    try:
        data = _fetch(url, MAX_FEED_BYTES)
    except ImportFailed:
        raise
    except Exception as error:
        raise ImportFailed(f"Flux injoignable ({error.__class__.__name__}).") from error

    # An RSS feed has no business declaring entities, and refusing them up
    # front keeps entity-expansion attacks out of the parser entirely.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ImportFailed("Flux refusé : il déclare un DOCTYPE.")
    try:
        channel = ElementTree.fromstring(data).find("channel")
    except ElementTree.ParseError as error:
        raise ImportFailed("Flux illisible : ce n'est pas du XML valide.") from error
    if channel is None:
        raise ImportFailed("Flux illisible : ce n'est pas un flux RSS.")

    host = urllib.parse.urlsplit(url).hostname
    items = []
    for element in channel.iter("item"):
        item = _item(element, host)
        if item is not None:
            items.append(item)
    if not items:
        # A blog does not go from some articles to none overnight: more likely
        # a broken feed, and emptying the section would be the wrong answer.
        raise ImportFailed("Le flux ne contient aucun article : rien n'a été modifié.")
    items.sort(key=lambda item: item["published_at"], reverse=True)
    listing = (channel.findtext("link") or "").strip()
    if urllib.parse.urlsplit(listing).hostname != host:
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
        "summary": (element.findtext("description") or "").strip(),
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


def _listing_pictures(listing):
    """Article link -> picture address, as the blog's listing shows them.

    Empty when there is no listing or it cannot be read: articles then come
    in without a picture, and are retried at the next import.
    """
    if not listing or not settings.UPLOADS_ENABLED:
        return {}
    try:
        parser = _ListingCards(listing)
        parser.feed(_fetch(listing, MAX_PAGE_BYTES).decode("utf-8", "replace"))
    except (ImportFailed, OSError, ValueError) as error:
        logger.warning("Blog listing unreadable at %s: %s", listing, error)
        return {}
    return {card["link"]: card["image"] for card in parser.cards if card["link"] and card["image"]}


def _thumbnail(source):
    """The picture at `source`, stored as an upload, or `""`.

    Copied rather than linked: the blog serves its images through signed
    bucket URLs that expire within the hour. Never fatal — a missing picture
    leaves a card without one, not the page without articles.
    """
    if not source or not settings.UPLOADS_ENABLED or urllib.parse.urlsplit(source).scheme != "https":
        return ""
    try:
        data = _fetch(source, uploads.MAX_BYTES)
        return uploads.store(ContentFile(data), max_width=IMAGE_MAX_WIDTH, ratio=IMAGE_RATIO)
    except (ImportFailed, ValidationError, OSError, ValueError) as error:
        logger.warning("No thumbnail from %s: %s", source.split("?")[0], error)
        return ""
