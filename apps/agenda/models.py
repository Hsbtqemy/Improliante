"""Modèles du domaine « Agenda » (cf. cahier §7).

Un `Evenement` est une occurrence datée. Relié à un `Spectacle`, il en constitue
une **représentation** (et hérite à l'affichage de sa description, ses photos, sa
distribution). Visibilité à trois niveaux (public / membres / interne) ; cycle de
modération partagé : le membre propose, le bureau valide et fixe la visibilité.
En v1, un événement = une date (pas de récurrence).
"""

from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.common.models import Horodatage, Moderation


class Evenement(Horodatage, Moderation):
    """Occurrence datée, éventuellement représentation d'un spectacle."""

    class Visibilite(models.TextChoices):
        PUBLIC = "public", "Public"
        MEMBRES = "membres", "Membres"
        INTERNE = "interne", "Interne"

    titre = models.CharField(max_length=200)
    description = models.TextField(blank=True)

    date_debut = models.DateTimeField("début")
    date_fin = models.DateTimeField("fin", null=True, blank=True)

    lieu = models.ForeignKey(
        "coeur.Lieu",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="evenements",
        verbose_name="lieu (fiche)",
    )
    lieu_texte = models.CharField("lieu (texte libre)", max_length=255, blank=True)

    visibilite = models.CharField(
        "visibilité",
        max_length=8,
        choices=Visibilite.choices,
        default=Visibilite.PUBLIC,
    )

    places_max = models.PositiveIntegerField(
        "nombre de places",
        null=True,
        blank=True,
        help_text=(
            "Laisser vide pour ne pas ouvrir d'inscription. Renseigné, le public "
            "peut réserver jusqu'à épuisement de la jauge."
        ),
    )

    spectacle = models.ForeignKey(
        "spectacles.Spectacle",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="representations",
        verbose_name="représentation de",
    )

    affiche = models.ForeignKey(
        "medias.Media",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="affiche",
    )

    intervenants = models.ManyToManyField(
        "coeur.Membre",
        through="Intervention",
        related_name="evenements",
        blank=True,
        verbose_name="intervenants",
    )

    class Meta:
        verbose_name = "événement"
        verbose_name_plural = "événements"
        ordering = ["-date_debut"]

    def __str__(self) -> str:
        return self.titre

    @property
    def a_commence(self) -> bool:
        """Vrai dès l'heure de début passée : on ne réserve plus."""
        return self.date_debut <= timezone.now()

    @property
    def affiche_publique(self):
        """L'affiche de la date, à défaut celle du spectacle rattaché s'il est
        publié. `None` quand il n'y a rien à montrer : un média encore privé n'a
        pas de `fichier` et compte pour rien."""
        spectacle = self.spectacle_public
        for media in (self.affiche, spectacle.affiche if spectacle else None):
            if media and media.fichier:
                return media
        return None

    @property
    def spectacle_public(self):
        """Le spectacle rattaché **s'il est lui-même publié**, sinon `None`.

        Un événement public peut porter un spectacle encore en brouillon : la
        date est annoncée, l'œuvre ne l'est pas. Rien de ce spectacle ne doit
        alors paraître côté public — ni son titre, ni son affiche reprise en
        image de partage, ni un lien qui mènerait à une page introuvable. Les
        deux publications ont chacune leur interrupteur, et c'est voulu.

        Les gabarits et le JSON-LD publics passent par ici plutôt que par
        `spectacle` en direct : la règle tient à un seul endroit. Coût nul
        quand l'appelant a fait `select_related("spectacle")`, ce que font les
        vues concernées.
        """
        if not self.spectacle_id:
            return None
        spectacle = self.spectacle
        if spectacle.statut_moderation != spectacle.StatutModeration.PUBLIE:
            return None
        return spectacle

    def clean(self) -> None:
        """La fin, si renseignée, ne peut pas précéder le début."""
        if self.date_fin and self.date_debut and self.date_fin < self.date_debut:
            raise ValidationError({"date_fin": "La fin ne peut pas précéder le début."})


class Intervention(models.Model):
    """Participation d'un membre à un événement, avec son rôle."""

    evenement = models.ForeignKey(
        Evenement,
        on_delete=models.CASCADE,
        related_name="interventions",
    )
    membre = models.ForeignKey(
        "coeur.Membre",
        on_delete=models.PROTECT,
        related_name="interventions",
    )
    role = models.CharField(
        "rôle",
        max_length=120,
        blank=True,
        help_text="Ex. organisateur·rice, participant·e…",
    )

    class Meta:
        verbose_name = "intervenant·e"
        verbose_name_plural = "intervenants"
        constraints = [
            models.UniqueConstraint(
                fields=["evenement", "membre"],
                name="intervention_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.membre} — {self.role}" if self.role else str(self.membre)


class ImageEvenement(models.Model):
    """Image de la galerie d'un événement, avec ordre d'affichage."""

    evenement = models.ForeignKey(
        Evenement,
        on_delete=models.CASCADE,
        related_name="images",
    )
    media = models.ForeignKey(
        "medias.Media",
        on_delete=models.CASCADE,
        related_name="+",
    )
    ordre = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "image de la galerie"
        verbose_name_plural = "galerie"
        ordering = ["ordre", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["evenement", "media"],
                name="image_evenement_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.evenement} — image {self.ordre}"


class Inscription(Horodatage):
    """Réservation de places par une personne du public, sans compte.

    Feuille d'inscription GRATUITE, pas billetterie : aucun paiement, donc
    aucune donnée bancaire à conserver. Le cahier §15 écrit les deux sur la
    même ligne ; ce sont deux chantiers, et seul le premier est ouvert.

    L'identification se fait par un `jeton` aléatoire, jamais par l'identifiant
    de ligne : c'est ce qui permet à un porteur SANS COMPTE de retrouver et
    d'annuler sa réservation par un lien que personne d'autre ne devine
    (règle 5, transposée à un visiteur anonyme).
    """

    evenement = models.ForeignKey(
        Evenement,
        on_delete=models.CASCADE,
        related_name="inscriptions",
    )
    nom = models.CharField("nom", max_length=200)
    email = models.EmailField("adresse e-mail")
    places = models.PositiveSmallIntegerField("nombre de places", default=1)
    jeton = models.UUIDField("jeton", default=uuid.uuid4, unique=True, editable=False)
    annulee = models.BooleanField("annulée", default=False)

    class Meta:
        verbose_name = "inscription"
        verbose_name_plural = "inscriptions"
        ordering = ["-date_creation"]

    def __str__(self) -> str:
        return f"{self.nom} — {self.places} place(s) pour {self.evenement}"
