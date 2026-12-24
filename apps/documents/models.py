"""Modèles du domaine « Documents / GED » (cf. cahier §9).

Arborescence de dossiers infinie (django-treebeard, materialized path) +
documents versionnés. Sert aussi à la vie associative (statuts, PV d'AG,
déclarations préfecture, récépissés).

Sécurité : les fichiers privés doivent être servis par une vue authentifiée
contrôlant les droits (ou X-Accel-Redirect), jamais par URL publique devinable,
et stockés hors racine web publique (cf. §9 et §10). La `FileField` ci-dessous
ne fait qu'organiser le stockage ; le contrôle d'accès se fait à la vue.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from treebeard.mp_tree import MP_Node

from apps.common.models import Horodatage
from apps.common.stockage import StockagePrive


class Dossier(MP_Node):
    """Dossier de la GED — nœud d'une arborescence infinie (treebeard).

    Trois espaces cohabitent dans le même arbre, distingués par ``espace`` :

    - ``PERSO`` : dossier d'un membre (``proprietaire`` renseigné, ``visibilite``
      privé/partagé/bureau) — écran « Mes fichiers » ;
    - ``COMMUN`` : espace collaboratif de la troupe (``proprietaire`` NULL) —
      tout membre y lit et écrit ;
    - ``ASSOCIATION`` : GED officielle gérée par le bureau (``proprietaire`` NULL).

    Invariant : un sous-arbre appartient au même espace (et au même
    ``proprietaire``) que sa racine — un sous-dossier hérite de son parent.
    ``proprietaire``/``visibilite`` ne s'appliquent qu'à l'espace ``PERSO``.
    """

    class Espace(models.TextChoices):
        PERSO = "perso", "Personnel"
        COMMUN = "commun", "Commun (troupe)"
        ASSOCIATION = "association", "Association (bureau)"

    class Visibilite(models.TextChoices):
        PRIVE = "prive", "Privé (moi seul)"
        PARTAGE = "partage", "Partagé (toute la troupe)"
        BUREAU = "bureau", "Transmis au bureau"

    nom = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    espace = models.CharField(
        max_length=12,
        choices=Espace.choices,
        default=Espace.ASSOCIATION,
        help_text="Personnel (membre), commun (troupe) ou association (bureau).",
    )
    proprietaire = models.ForeignKey(
        "coeur.Membre",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="dossiers",
        verbose_name="propriétaire",
        help_text="Renseigné uniquement pour l'espace personnel d'un membre.",
    )
    visibilite = models.CharField(
        "visibilité",
        max_length=8,
        choices=Visibilite.choices,
        default=Visibilite.PRIVE,
        help_text="Ne s'applique qu'aux dossiers personnels d'un membre.",
    )

    node_order_by = ["nom"]

    class Meta:
        verbose_name = "dossier"
        verbose_name_plural = "dossiers"

    def __str__(self) -> str:
        return self.nom


class Document(Horodatage):
    """Document rattaché à un dossier, versionné et à confidentialité réglable."""

    class Confidentialite(models.TextChoices):
        """Qui peut télécharger le document. AUCUN niveau n'ouvre au visiteur :
        tous passent par une vue authentifiée (règle 5 de CLAUDE.md).

        La valeur stockée de `CONNECTES` reste ``"public"`` : la renommer
        imposerait une migration de données sur les documents déjà classés sans
        rien changer aux droits. Seul le libellé mentait."""

        PRIVE = "prive", "Privé"
        MEMBRES = "membres", "Membres"
        CONNECTES = "public", "Tout compte connecté"

    titre = models.CharField(max_length=200)
    dossier = models.ForeignKey(
        Dossier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="documents",
    )
    # Stockage privé : hors racine web publique. L'accès passe obligatoirement
    # par une vue authentifiée (cf. apps.espace_membre.views.telecharger_document).
    fichier = models.FileField("fichier", upload_to="documents/%Y/%m/", storage=StockagePrive)
    description = models.TextField(blank=True)
    confidentialite = models.CharField(
        "confidentialité",
        max_length=8,
        choices=Confidentialite.choices,
        default=Confidentialite.PRIVE,
        help_text=(
            "Qui peut télécharger ce document une fois connecté. Aucun niveau ne "
            "le met en ligne : « Tout compte connecté » reste fermé aux visiteurs."
        ),
    )

    # Versionnement : une nouvelle version pointe vers celle qu'elle remplace ;
    # les anciennes versions sont conservées (`courant=False`).
    version = models.PositiveIntegerField(default=1)
    remplace = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="versions_suivantes",
        verbose_name="remplace la version",
    )
    courant = models.BooleanField("version courante", default=True)
    date_validite = models.DateField("date de validité", null=True, blank=True)

    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents_ajoutes",
        verbose_name="ajouté par",
    )

    class Meta:
        verbose_name = "document"
        verbose_name_plural = "documents"
        ordering = ["titre", "-version"]

    def __str__(self) -> str:
        return f"{self.titre} (v{self.version})"


class EnvoiBureau(models.Model):
    """Un document qu'un membre remet au bureau (justificatif, contrat signé…).

    Ce n'est pas une pièce de la GED : il arrive dans « À faire », le bureau le
    télécharge, le range où il veut, puis le marque traité. Le membre suit l'état
    depuis « Documents ». Lisible par lui et par le bureau, personne d'autre.
    """

    membre = models.ForeignKey(
        "coeur.Membre",
        on_delete=models.CASCADE,
        related_name="envois_bureau",
        verbose_name="membre",
    )
    titre = models.CharField("de quoi s'agit-il ?", max_length=200)
    message = models.TextField("un mot pour le bureau", blank=True)
    fichier = models.FileField("fichier", upload_to="envois/%Y/%m/", storage=StockagePrive)
    date_envoi = models.DateTimeField("envoyé le", auto_now_add=True)
    traite_le = models.DateTimeField("traité le", null=True, blank=True)
    traite_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="traité par",
    )

    class Meta:
        verbose_name = "envoi au bureau"
        verbose_name_plural = "envois au bureau"
        ordering = ["-date_envoi", "-id"]

    def __str__(self) -> str:
        return self.titre
