"""Inset pointing to the « Pratiques métier » blog, off the platform."""

from django import forms

from accueil.sections.base import ExternalUrl, SectionType, registry


@registry.register
class Blog(SectionType):
    key = "blog"
    label = "Encart Pratiques métier"
    # Right after the testimonials: both speak from the field.
    position = 75
    template = "accueil/sections/blog.html"
    anchor = "pratiques-metier"
    modifiers = "pratiques"

    class Form(forms.Form):
        kicker = forms.CharField(label="Surtitre", required=False, initial="Le blog")
        title = forms.CharField(label="Titre", initial="Pratiques métier")
        intro = forms.CharField(
            label="Introduction",
            required=False,
            widget=forms.Textarea,
            initial="Des articles concrets et des retours de terrain pour vous aider à orienter, accompagner et recruter au quotidien.",
        )
        cta_label = forms.CharField(label="Bouton", initial="Lire les articles")
        cta_href = ExternalUrl(label="Cible du bouton", initial="https://inclusion.gouv.fr/pratiques-metier/")
