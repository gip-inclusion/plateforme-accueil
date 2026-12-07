from django.urls import path

from accueil import editing


app_name = "edition"

urlpatterns = [
    path("", editing.plan, name="plan"),
    path("mot-de-passe/", editing.password, name="password"),
    path("blog/importer", editing.blog_import, name="blog-import"),
    path("section/<int:pk>/", editing.section, name="section"),
    path("section/<int:pk>/deplacer", editing.move, name="move"),
    path("section/<int:pk>/afficher", editing.toggle, name="toggle"),
    path("section/<int:pk>/reinitialiser/<str:name>", editing.reset_field, name="reset-field"),
    path("section/<int:pk>/liste/<str:name>/ajouter", editing.item_add, name="item-add"),
    path("section/<int:pk>/liste/<str:name>/<int:index>/", editing.item, name="item"),
    path("section/<int:pk>/liste/<str:name>/<int:index>/dupliquer", editing.item_duplicate, name="item-duplicate"),
    path("section/<int:pk>/liste/<str:name>/<int:index>/supprimer", editing.item_delete, name="item-delete"),
    path("section/<int:pk>/liste/<str:name>/<int:index>/deplacer", editing.item_move, name="item-move"),
]
