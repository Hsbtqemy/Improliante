"""Services de publication des fiches (mixin `Moderation`).

Depuis le 24 décembre 2026, un membre publie lui-même ses spectacles et ses
dates : `brouillon → publié`, sans passage par le bureau. Le contrôle est **a
posteriori** : chaque publication ou retouche lève `modifie_apres_publication`,
la fiche apparaît dans « À faire », et le bureau la marque « vue » ou la retire
en disant pourquoi (`refusé` + motif). Son auteur la corrige et la republie.

L'état « proposé » ne s'atteint plus depuis l'espace membre. Il reste lisible
pour les fiches déjà soumises : leur auteur peut les publier, le bureau aussi.

Les transitions vivent ici plutôt que dans chaque vue — CLAUDE.md règle 7.
"""

from __future__ import annotations

from django.utils import timezone

from apps.common.models import Moderation

# États depuis lesquels l'auteur peut mettre sa fiche en ligne. La MODIFIER, il le
# peut dans tous les états : plus rien n'attend le bureau.
ETATS_PUBLIABLES_PAR_AUTEUR = frozenset(
    {
        Moderation.StatutModeration.BROUILLON,
        Moderation.StatutModeration.PROPOSE,
        Moderation.StatutModeration.REFUSE,
    }
)


class TransitionModerationInvalide(Exception):
    """Transition demandée depuis un état qui ne l'autorise pas."""


def peut_etre_publie_par_auteur(fiche: Moderation) -> bool:
    """Vrai si la fiche n'est pas en ligne et que son auteur peut l'y mettre."""
    return fiche.statut_moderation in ETATS_PUBLIABLES_PAR_AUTEUR


def publier_par_auteur(fiche: Moderation) -> None:
    """Met en ligne la fiche d'un membre, sans validation préalable.

    Le drapeau `modifie_apres_publication` la signale au bureau, qui la regarde
    après coup. `valide_par` est vidé : personne du bureau ne l'a encore vue.
    Lève `TransitionModerationInvalide` si la fiche est déjà publiée.
    """
    if not peut_etre_publie_par_auteur(fiche):
        raise TransitionModerationInvalide("Cette fiche est déjà en ligne.")
    fiche.statut_moderation = Moderation.StatutModeration.PUBLIE
    fiche.motif_refus = ""
    fiche.valide_par = None
    fiche.modifie_apres_publication = True
    if fiche.date_publication is None:
        fiche.date_publication = timezone.now()
    fiche.save()


def depublier_par_auteur(fiche: Moderation) -> None:
    """Repasse en brouillon une fiche en ligne, à la demande de son auteur."""
    if not fiche.est_publie:
        raise TransitionModerationInvalide("Cette fiche n'est pas en ligne.")
    fiche.statut_moderation = Moderation.StatutModeration.BROUILLON
    fiche.modifie_apres_publication = False  # plus rien à regarder en ligne
    fiche.save()


def signaler_modification_apres_publication(fiche: Moderation) -> None:
    """Marque une fiche publiée retouchée par son auteur (contrôle bureau a posteriori).

    La fiche reste publiée : le changement est déjà en ligne. On lève seulement
    un drapeau que le bureau verra dans sa file « à revoir ». Sans effet si la
    fiche n'est pas publiée ou est déjà signalée (évite un `save` inutile).
    """
    if fiche.statut_moderation != Moderation.StatutModeration.PUBLIE:
        return
    if fiche.modifie_apres_publication:
        return
    fiche.modifie_apres_publication = True
    fiche.save(update_fields=["modifie_apres_publication"])


def marquer_revu(fiche: Moderation, *, par) -> None:
    """Le bureau a examiné une modification post-publication : efface le drapeau."""
    if not fiche.modifie_apres_publication:
        return
    fiche.modifie_apres_publication = False
    fiche.valide_par = par
    fiche.save(update_fields=["modifie_apres_publication", "valide_par"])


def valider(fiche: Moderation, *, par) -> None:
    """Publie une fiche `proposée` avant la publication directe (action du bureau).

    Enregistre le valideur et la date de publication. Lève
    `TransitionModerationInvalide` si la fiche n'est pas au statut « proposé ».
    """
    if fiche.statut_moderation != Moderation.StatutModeration.PROPOSE:
        raise TransitionModerationInvalide("Seule une fiche « proposée » peut être publiée.")
    fiche.statut_moderation = Moderation.StatutModeration.PUBLIE
    fiche.valide_par = par
    fiche.date_publication = timezone.now()
    fiche.motif_refus = ""
    fiche.save()


def publier(fiche: Moderation, *, par) -> None:
    """Publie directement une fiche (action du bureau), quel que soit son état.

    Contrairement à `valider` (réservé au flux « proposé → publié »), le bureau
    peut publier une fiche qu'il crée ou édite depuis n'importe quel statut. Pose
    les champs de publication mais **ne sauvegarde pas** : l'appelant fait le
    `save()` (compose avec `form.save(commit=False)`). La date de publication
    n'est posée que la première fois (une republication ne la réécrit pas)."""
    fiche.statut_moderation = Moderation.StatutModeration.PUBLIE
    fiche.valide_par = par
    if fiche.date_publication is None:
        fiche.date_publication = timezone.now()
    fiche.motif_refus = ""
    # Le bureau vient de (re)publier : plus rien à revoir a posteriori.
    fiche.modifie_apres_publication = False


def refuser(fiche: Moderation, *, par, motif: str) -> None:
    """Retire une fiche du site avec un motif (action du bureau).

    Vaut pour une fiche publiée par son auteur comme pour une fiche « proposée »
    d'avant la publication directe. Le motif est obligatoire : c'est lui que
    l'auteur verra pour corriger. Lève `TransitionModerationInvalide` depuis un
    autre état, `ValueError` si le motif est vide.
    """
    if fiche.statut_moderation not in (
        Moderation.StatutModeration.PROPOSE,
        Moderation.StatutModeration.PUBLIE,
    ):
        raise TransitionModerationInvalide(
            "Seule une fiche en ligne ou proposée peut être retirée."
        )
    if not motif.strip():
        raise ValueError("Dites pourquoi vous retirez cette fiche : son auteur le lira.")
    fiche.statut_moderation = Moderation.StatutModeration.REFUSE
    fiche.valide_par = par
    fiche.motif_refus = motif.strip()
    fiche.modifie_apres_publication = False
    fiche.save()
