"""The « Pratiques métier » articles: imported off the request path, shown
from the database, and never a reason for the page not to render."""

import io
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from accueil import blog
from accueil.models import Article, ArticleImport, Section


FEED_URL = "https://inclusion.gouv.fr/pratiques-metier/rss/"
BLOG = "https://inclusion.gouv.fr/pratiques-metier/"


def _item(slug, day, title=None, host="inclusion.gouv.fr"):
    return f"""
    <item>
      <title>{title or f"Article {slug}"}</title>
      <link>https://{host}/pratiques-metier/{slug}/</link>
      <description>Chapô de {slug}</description>
      <pubDate>{day:02d} Dec 2026 10:00:00 +0000</pubDate>
    </item>"""


def _feed(*items):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Pratiques métier</title><link>{BLOG}</link>
{"".join(items)}
</channel></rss>""".encode()


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (1200, 630), "navy").save(buffer, format="PNG")
    return buffer.getvalue()


def _listing(*slugs):
    """The blog's listing page: one DSFR card per article, its picture last."""
    cards = "".join(
        f"""<div class="fr-col"><div class="fr-card fr-enlarge-link"><div class="fr-card__body">
        <h3 class="fr-card__title"><a href="/pratiques-metier/{slug}/">Article {slug}</a></h3></div>
        <div class="fr-card__header"><div class="fr-card__img">
        <img class="fr-responsive-img" src="https://s3.fr-par.scw.cloud/blog/{slug}.png?a=1&amp;b=2" alt="">
        </div></div>
        </div></div>"""
        for slug in slugs
    )
    return f'<html><head><meta property="og:image" content="https://s3.fr-par.scw.cloud/blog/site.png"></head><body>{cards}</body></html>'


class FakeBlog:
    """Stands in for the network: a feed, the blog's listing, and pictures."""

    def __init__(self, feed, *, pictures=("un", "deux", "trois", "quatre")):
        self.feed = feed
        self.pictures = pictures
        self.requested = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.requested.append(url)
        if url == FEED_URL:
            if isinstance(self.feed, Exception):
                raise self.feed
            return io.BytesIO(self.feed)
        if url.startswith("https://s3.fr-par.scw.cloud/blog/"):
            return io.BytesIO(_png())
        if url == BLOG:
            return io.BytesIO(_listing(*self.pictures).encode())
        raise urllib.error.URLError(f"unexpected {url}")


@pytest.fixture
def network():
    fake = FakeBlog(_feed(_item("un", 1), _item("deux", 2), _item("trois", 3), _item("quatre", 4)))
    with mock.patch("accueil.blog._open", side_effect=fake):
        yield fake


@pytest.fixture
def uploads(tmp_path):
    with override_settings(
        UPLOADS_ENABLED=True,
        LOCAL_UPLOADS_ENABLED=True,
        MEDIA_ROOT=tmp_path,
        MEDIA_URL="/media/",
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        },
    ):
        yield tmp_path


@pytest.fixture
def page():
    call_command("sync_sections", verbosity=0)


@pytest.fixture
def editor(page):
    return User.objects.create_user("nadia", "nadia@example.test", "x", is_staff=True)


# Without a database -----------------------------------------------------------


@override_settings(DATABASE_CONFIGURED=False)
def test_without_a_database_the_section_still_links_to_the_blog(client):
    body = client.get("/").content.decode()
    assert 'id="pratiques-metier"' in body
    assert f'href="{BLOG}"' in body
    assert "articles__liste" not in body


# The import -------------------------------------------------------------------


@pytest.mark.django_db
def test_an_import_stores_the_feed_newest_first(network):
    outcome = blog.run("command")

    assert outcome.succeeded
    assert [article.title for article in Article.objects.all()] == [
        "Article quatre",
        "Article trois",
        "Article deux",
        "Article un",
    ]
    assert Article.objects.first().published_at == datetime(2026, 12, 4, 10, tzinfo=UTC)
    run = ArticleImport.objects.get()
    assert run.succeeded and run.trigger == "commande" and "4 article(s)" in run.detail


@pytest.mark.django_db
def test_the_page_shows_as_many_articles_as_the_section_asks(client, network, page):
    blog.run("command")

    body = client.get("/").content.decode()
    assert body.count('class="article"') == 3  # the declared default
    assert "Article quatre" in body and "Article un" not in body
    assert 'datetime="2026-12-04"' in body

    Section.objects.filter(kind="blog").update(content={"count": 4})
    cache.clear()
    body = client.get("/?fresh").content.decode()
    assert body.count('class="article"') == 4


@pytest.mark.django_db
def test_an_article_leaving_the_feed_leaves_the_page(network):
    blog.run("command")
    network.feed = _feed(_item("trois", 3), _item("quatre", 4))
    blog.run("command")
    assert sorted(Article.objects.values_list("title", flat=True)) == ["Article quatre", "Article trois"]


@pytest.mark.django_db
def test_only_the_most_recent_articles_are_kept(network):
    network.feed = _feed(*(_item(f"a{day}", day) for day in range(1, 10)))
    blog.run("command")
    assert Article.objects.count() == blog.MAX_ARTICLES
    assert Article.objects.last().title == "Article a4"


@pytest.mark.django_db
def test_items_that_leave_the_blog_or_lack_a_date_are_skipped(network):
    undated = "<item><title>Sans date</title><link>https://inclusion.gouv.fr/x/</link></item>"
    network.feed = _feed(_item("ici", 1), _item("ailleurs", 2, host="evil.example"), undated)
    blog.run("command")
    assert list(Article.objects.values_list("title", flat=True)) == ["Article ici"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("feed", "reason"),
    [
        (urllib.error.URLError("down"), "injoignable"),
        (b"<html>maintenance</html", "illisible"),
        (_feed(), "aucun article"),
        (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "a">]><rss/>', "DOCTYPE"),
    ],
    ids=["unreachable", "not-xml", "empty", "doctype"],
)
def test_a_failed_import_keeps_what_was_there(client, network, page, feed, reason):
    blog.run("command")
    network.feed = feed

    outcome = blog.run("command")

    assert not outcome.succeeded and reason in outcome.detail
    assert Article.objects.count() == 4
    assert not ArticleImport.objects.first().succeeded
    assert "Article quatre" in client.get("/").content.decode()


@pytest.mark.django_db
def test_a_feed_declaring_a_doctype_in_utf16_is_refused(network):
    network.feed = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE r [<!ENTITY a "a">]><rss/>'.encode("utf-16")
    outcome = blog.run("command")
    assert not outcome.succeeded and "DOCTYPE" in outcome.detail


@pytest.mark.django_db
def test_an_unreachable_feed_does_not_say_why(network):
    network.feed = urllib.error.URLError("[Errno 111] Connection refused to 10.0.0.3")
    outcome = blog.run("command")
    assert outcome.detail == "Flux injoignable."


@pytest.mark.django_db
def test_the_summary_is_plain_and_short(network):
    long = "<p>Un <strong>chapô</strong> " + "très " * 200 + "long.</p>"
    network.feed = _feed(_item("un", 1).replace("Chapô de un", long.replace("<", "&lt;").replace(">", "&gt;")))
    blog.run("command")
    summary = Article.objects.get().summary
    assert summary.startswith("Un chapô très") and "<" not in summary
    assert len(summary) <= blog.SUMMARY_LENGTH


@pytest.mark.django_db
def test_an_import_stops_when_its_time_is_up(network):
    with mock.patch.object(blog, "BUDGET", 0):
        outcome = blog.run("command")
    assert not outcome.succeeded and "trop de temps" in outcome.detail


@pytest.mark.django_db
def test_an_import_that_cannot_be_recorded_still_reports(network):
    with mock.patch.object(ArticleImport.objects, "create", side_effect=RuntimeError("database gone")):
        outcome = blog.run("command")
    assert outcome.succeeded


# Where requests go ------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["http://inclusion.gouv.fr/pratiques-metier/rss/", "https://169.254.169.254/latest/", "ftp://inclusion.gouv.fr/"],
)
def test_a_redirect_leaves_neither_https_nor_the_blog(target):
    request = urllib.request.Request(FEED_URL)
    with pytest.raises(blog.ImportFailed):
        blog._Redirects().redirect_request(request, None, 302, "Found", {}, target)


def test_a_redirect_within_the_blog_is_followed():
    request = urllib.request.Request(FEED_URL)
    followed = blog._Redirects().redirect_request(request, None, 301, "Moved", {}, BLOG + "feed/")
    assert followed.full_url == BLOG + "feed/"


@pytest.mark.django_db
def test_a_picture_is_only_taken_from_the_blogs_bucket(network, uploads):
    network.pictures = ()
    assert blog._thumbnail("https://evil.example/un.png", time.monotonic() + 5) == ""
    assert blog._thumbnail("http://s3.fr-par.scw.cloud/blog/un.png", time.monotonic() + 5) == ""
    assert network.requested == []


@pytest.mark.django_db
def test_a_feed_off_the_blog_is_never_requested(network, page):
    Section.objects.filter(kind="blog").update(content={"feed_url": "https://evil.example/rss/"})
    blog.run("command")
    # A stored value the form would refuse is not used: the code's feed is.
    assert "https://evil.example/rss/" not in network.requested
    assert network.requested[0] == FEED_URL
    with pytest.raises(blog.ImportFailed, match="inclusion.gouv.fr"):
        blog._read_feed("https://evil.example/rss/", time.monotonic() + 5)


# Thumbnails -------------------------------------------------------------------


@pytest.mark.django_db
def test_a_thumbnail_is_copied_once_from_the_blog_listing(client, network, uploads, page):
    blog.run("command")

    article = Article.objects.first()
    assert article.image.startswith("uploads/") and article.image.endswith(".webp")
    assert (uploads / article.image).exists()
    with Image.open(uploads / article.image) as stored:
        assert stored.size == (blog.IMAGE_MAX_WIDTH, round(blog.IMAGE_MAX_WIDTH * 9 / 16))
    # The signed, expiring URL is fetched once, unescaped, and never stored;
    # the site-wide sharing image is never taken for an article's own.
    assert "https://s3.fr-par.scw.cloud/blog/quatre.png?a=1&b=2" in network.requested
    assert "https://s3.fr-par.scw.cloud/blog/site.png" not in network.requested
    assert "s3.fr-par.scw.cloud" not in client.get("/").content.decode()

    network.requested.clear()
    blog.run("command")
    assert network.requested == [FEED_URL]  # nothing missing: not even the listing


@pytest.mark.django_db
def test_a_picture_missing_from_the_listing_is_retried_next_time(network, uploads):
    network.pictures = ("un", "deux", "trois")
    outcome = blog.run("command")
    assert outcome.succeeded and "1 sans vignette" in outcome.detail
    assert Article.objects.get(title="Article quatre").image == ""

    network.pictures = ("un", "deux", "trois", "quatre")
    blog.run("command")
    assert Article.objects.get(title="Article quatre").image.startswith("uploads/")


@pytest.mark.django_db
def test_an_article_without_a_picture_is_still_imported(network, uploads):
    network.pictures = ()
    outcome = blog.run("command")
    assert outcome.succeeded and "4 sans vignette" in outcome.detail
    assert set(Article.objects.values_list("image", flat=True)) == {""}


@pytest.mark.django_db
def test_without_uploads_no_picture_is_fetched(network):
    with override_settings(UPLOADS_ENABLED=False):
        blog.run("command")
    assert network.requested == [FEED_URL]


# Where the feed is ----------------------------------------------------------


@pytest.mark.django_db
def test_the_feed_address_is_set_in_the_section(network, page):
    other = "https://inclusion.gouv.fr/autre-blog/rss/"
    Section.objects.filter(kind="blog").update(content={"feed_url": other})
    outcome = blog.run("command")
    assert not outcome.succeeded  # the fake blog only knows the default feed
    assert network.requested == [other]


@pytest.mark.django_db
def test_the_feed_address_must_be_https(editor, client):
    client.force_login(editor)
    row = Section.objects.get(kind="blog")
    data = {"position": row.position, "active": "on", "title": "Pratiques métier", "count": 3}
    data |= {"cta_label": "Lire", "cta_href": BLOG, "feed_url": "http://inclusion.gouv.fr/pratiques-metier/rss/"}
    response = client.post(reverse("edition:section", args=[row.pk]), data)
    assert response.status_code == 200 and "https://" in response.content.decode()
    row.refresh_from_db()
    assert "feed_url" not in row.content


@pytest.mark.django_db
def test_the_feed_address_must_be_on_the_blog(editor, client):
    client.force_login(editor)
    row = Section.objects.get(kind="blog")
    data = {"position": row.position, "active": "on", "title": "Pratiques métier", "count": 3}
    data |= {"cta_label": "Lire", "cta_href": BLOG, "feed_url": "https://evil.example/rss/"}
    response = client.post(reverse("edition:section", args=[row.pk]), data)
    assert response.status_code == 200 and "Le flux doit être sur inclusion.gouv.fr" in response.content.decode()
    row.refresh_from_db()
    assert "feed_url" not in row.content


# The nightly trigger ----------------------------------------------------------


@pytest.mark.django_db
@override_settings(BLOG_IMPORT_TOKEN="s3cret")
def test_the_trigger_imports_with_the_token(client, network):
    response = client.post("/blog/import", headers={"Authorization": "Bearer s3cret"})
    assert response.status_code == 200 and response.json()["ok"]
    assert Article.objects.count() == 4
    assert ArticleImport.objects.get().trigger == "tâche planifiée"


@pytest.mark.django_db
@override_settings(BLOG_IMPORT_TOKEN="s3cret")
def test_the_trigger_is_refused_without_the_token(client, network):
    assert client.post("/blog/import").status_code == 403
    assert client.post("/blog/import", headers={"Authorization": "Bearer nope"}).status_code == 403
    assert client.get("/blog/import", headers={"Authorization": "Bearer s3cret"}).status_code == 405
    assert not ArticleImport.objects.exists()


@pytest.mark.django_db
@override_settings(BLOG_IMPORT_TOKEN="")
def test_the_trigger_does_not_exist_until_a_token_is_set(client, network):
    assert client.post("/blog/import", headers={"Authorization": "Bearer "}).status_code == 404
    assert client.get("/blog/import").status_code == 404


@pytest.mark.django_db
@override_settings(BLOG_IMPORT_TOKEN="s3cret")
def test_a_failed_import_fails_the_trigger(client, network):
    network.feed = urllib.error.URLError("down")
    response = client.post("/blog/import", headers={"Authorization": "Bearer s3cret"})
    assert response.status_code == 502 and not response.json()["ok"]


# /edition/ --------------------------------------------------------------------


@pytest.mark.django_db
def test_the_blog_screen_shows_the_last_import(client, editor, network):
    blog.run("command")
    client.force_login(editor)
    row = Section.objects.get(kind="blog")

    body = client.get(reverse("edition:section", args=[row.pk])).content.decode()

    assert "Importer maintenant" in body
    assert "réussi" in body and "Article quatre" in body
    assert "Nombre d’articles affichés" in body


@pytest.mark.django_db
def test_an_editor_can_import_now(client, editor, network):
    client.force_login(editor)
    response = client.post(reverse("edition:blog-import"), follow=True)
    assert response.redirect_chain[-1][0] == reverse("edition:section", args=[Section.objects.get(kind="blog").pk])
    assert "Import réussi" in response.content.decode()
    assert ArticleImport.objects.get().trigger == "édition"


@pytest.mark.django_db
def test_a_visitor_cannot_import(client, page, network):
    assert client.post(reverse("edition:blog-import")).status_code == 302
    assert not ArticleImport.objects.exists()


@pytest.mark.django_db
def test_the_count_is_bounded(editor):
    from accueil.sections.blog import Blog

    with pytest.raises(ValidationError):
        Blog.clean_value("count", blog.MAX_ARTICLES + 1)
    assert Blog.clean_value("count", 5) == 5


# The command ------------------------------------------------------------------


@pytest.mark.django_db
def test_the_command_reports_a_failure(network):
    network.feed = urllib.error.URLError("down")
    with pytest.raises(CommandError, match="injoignable"):
        call_command("import_blog")
