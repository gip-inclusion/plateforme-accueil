from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver


class Page(models.Model):
    """A page of the showcase. There is only one for now; it exists so that
    page-level settings and publications have somewhere to live."""

    slug = models.SlugField(unique=True, default="accueil", verbose_name="identifiant")
    label = models.CharField(max_length=120, default="Accueil", verbose_name="nom")

    class Meta:
        verbose_name = "page"

    def __str__(self):
        return self.label


class Section(models.Model):
    """Editor overrides for one section of a page.

    A section's content, order and template all have defaults declared in
    `accueil/sections/`; this table only records what an editor changed. A row
    whose `content` is empty renders exactly like the code.
    """

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="sections")
    kind = models.CharField(max_length=40, verbose_name="type de section")
    position = models.PositiveIntegerField(verbose_name="ordre")
    active = models.BooleanField(default=True, verbose_name="affichée")
    content = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="textes personnalisés",
        help_text=(
            "Uniquement les textes qui remplacent ceux du code, au format JSON — "
            'par exemple {"note": "Mon texte"}. Vide : la section affiche les textes du code.'
        ),
    )

    class Meta:
        verbose_name = "section"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["page", "kind"], name="unique_kind_per_page"),
        ]

    def __str__(self):
        return f"{self.kind} ({self.position})"

    def clean(self):
        """Check the overrides against the fields the section declares.

        Rendering drops anything unusable so the page always works; that is a
        safety net, not feedback. This is where an editor is told what is
        wrong, before it is saved.
        """
        from accueil.sections import registry

        declared = {section_type.key: section_type for section_type in registry.types()}.get(self.kind)
        if declared is None or not self.content:
            return
        if not isinstance(self.content, dict):
            raise ValidationError({"content": "Le contenu doit être un objet JSON."})

        problemes = []
        for name, value in self.content.items():
            if name not in declared.Form.base_fields:
                # No declared field to read a label from: this key is not
                # (or no longer) in the code at all, so there is no French
                # name to show instead — unlike the branch below, where one
                # always exists.
                problemes.append(f"{name} : ce champ n'existe pas dans cette section.")
                continue
            try:
                declared.clean_value(name, value)
            except ValidationError as erreur:
                # The field's own *label* ("Témoignages"), not `name` (`quotes`):
                # this message reaches an editor through `SectionForm`'s
                # form-wide error (see `accueil.forms.SectionForm._update_errors`),
                # and identifiers are English precisely because they are never
                # meant to be displayed (CLAUDE.md) — the same leak the
                # injected credit labels were caught making.
                label = declared.Form.base_fields[name].label or name
                problemes.append(f"{label} : {erreur.messages[0]}")
        if problemes:
            raise ValidationError({"content": problemes})


@receiver(post_save, sender=Section)
@receiver(post_delete, sender=Section)
def _forget_cached_overrides(sender, **kwargs):
    """An edit shows up on the page at once, instead of waiting for the cache to
    lapse. Across several instances the TTL remains the upper bound: this only
    invalidates the cache of the process that saved."""
    from accueil.content import OVERRIDES_CACHE_KEY

    cache.delete(OVERRIDES_CACHE_KEY)


class Article(models.Model):
    """A post of the « Pratiques métier » blog, as its feed last listed it.

    Written only by `accueil.blog.run`, never by hand: the blog is the
    authority, and this table is a copy kept so the page never has to reach it.
    """

    link = models.URLField(max_length=500, unique=True, verbose_name="adresse")
    title = models.CharField(max_length=300, verbose_name="titre")
    summary = models.TextField(blank=True, verbose_name="chapô")
    published_at = models.DateTimeField(verbose_name="publié le")
    # An upload key (`uploads/<hash>.webp`), resolved by the `illustration`
    # filter like any other image of the page. Empty: no thumbnail.
    image = models.CharField(max_length=200, blank=True, verbose_name="vignette")

    class Meta:
        verbose_name = "article du blog"
        verbose_name_plural = "articles du blog"
        ordering = ["-published_at"]

    def __str__(self):
        return self.title


class ArticleImport(models.Model):
    """One run of the blog import, kept so the team can see when it last worked."""

    ran_at = models.DateTimeField(auto_now_add=True, verbose_name="lancé le")
    trigger = models.CharField(max_length=20, verbose_name="déclenché par")
    succeeded = models.BooleanField(verbose_name="réussi")
    detail = models.CharField(max_length=500, blank=True, verbose_name="détail")

    class Meta:
        verbose_name = "import du blog"
        verbose_name_plural = "imports du blog"
        ordering = ["-ran_at"]

    def __str__(self):
        return f"{self.ran_at:%Y-%m-%d %H:%M} ({'réussi' if self.succeeded else 'échec'})"
