"""The latest articles of the « Pratiques métier » blog, and a way to all of them.

The articles are not content of this page: `accueil.blog` copies them from
the blog's feed. What an editor sets here is the framing, and how many show.
"""

from django import forms

from accueil import blog
from accueil.sections.base import ExternalUrl, FeedUrl, SectionType, registry


@registry.register
class Blog(SectionType):
    key = "blog"
    label = "Blog Pratiques métier"
    # Right after the testimonials: both speak from the field.
    position = 75
    template = "accueil/sections/blog.html"
    anchor = "pratiques-metier"
    modifiers = "section--grisee articles"
    editing_panel = "edition/_blog_import.html"

    @property
    def articles(self):
        return blog.latest(self.content["count"])

    @classmethod
    def editing_context(cls):
        from accueil.models import Article, ArticleImport

        return {
            "last_import": ArticleImport.objects.first(),
            "last_success": ArticleImport.objects.filter(succeeded=True).first(),
            "articles": Article.objects.all()[: blog.MAX_ARTICLES],
        }

    class Form(forms.Form):
        kicker = forms.CharField(label="Surtitre", required=False, initial="Le blog")
        title = forms.CharField(label="Titre", initial="Pratiques métier")
        intro = forms.CharField(
            label="Introduction",
            required=False,
            widget=forms.Textarea,
            initial=(
                "Des articles concrets et des retours de terrain pour vous aider à orienter, "
                "accompagner et recruter au quotidien."
            ),
        )
        feed_url = FeedUrl(
            label="Adresse du flux RSS du blog",
            help_text="Les articles sont importés depuis ce flux, chaque nuit ou avec le bouton « Importer maintenant ».",
            initial="https://inclusion.gouv.fr/pratiques-metier/rss/",
            validators=[blog.validate_feed_url],
        )
        count = forms.IntegerField(
            label="Nombre d’articles affichés",
            min_value=1,
            max_value=blog.MAX_ARTICLES,
            initial=3,
        )
        cta_label = forms.CharField(label="Bouton", initial="Lire tous les articles")
        cta_href = ExternalUrl(label="Cible du bouton", initial="https://inclusion.gouv.fr/pratiques-metier/")
