"""Contexte de gabarit commun au back-office."""

from __future__ import annotations

from django.utils.functional import SimpleLazyObject

from apps.coeur.models import ParametresAssociation
from apps.coeur.roles import est_bureau, peut_ecrire_espace_membre

# Espaces applicatifs : à l'intérieur, le rail latéral porte la navigation et
# l'en-tête publique n'a plus lieu d'être déployée.
ESPACES_CONNECTES = frozenset({"espace_membre", "backoffice"})

# Entrée du rail à laquelle appartient chaque écran. Une dizaine d'entrées couvrent
# une centaine d'écrans : le repère « vous êtes ici » se décide donc par section,
# à un seul endroit, plutôt que par des comparaisons éparpillées dans le gabarit.
# Un test vérifie que chaque nom d'écran listé ici existe.
SECTIONS = {
    "espace_membre": {
        "accueil": ("tableau_de_bord",),
        "creations": (
            "mes_projets",
            "creer_projet",
            "voir_projet",
            "editer_projet",
            "mes_evenements",
            "creer_evenement",
            "voir_evenement",
            "editer_evenement",
        ),
        "documents": (
            "mes_fichiers",
            "dossier_membre",
            "editer_dossier_membre",
            "dossier_commun",
            "editer_dossier_commun",
            "dossier_association",
            "editer_dossier_association",
            "deplacer_dossier",
        ),
        "ma_page": ("mon_profil",),
        "convocations": ("mes_convocations", "detail_convocation"),
    },
    "backoffice": {
        "a_faire": ("tableau_de_bord", "file_moderation", "messages_contact", "fichiers_membres"),
        "programmation": (
            "liste_evenements",
            "creer_evenement",
            "editer_evenement",
            "inscriptions_evenement",
            "liste_projets",
            "creer_projet",
            "editer_projet",
        ),
        "membres": (
            "liste_membres",
            "creer_membre",
            "editer_membre",
            "ouvrir_acces_membre",
            "refaire_lien_membre",
            "relier_compte_membre",
            "liste_adhesions",
            "creer_adhesion",
            "editer_adhesion",
            "liste_recus",
            "creer_recu",
            "annuler_recu",
        ),
        "pieces": (
            "facturation",
            "creer_facture",
            "editer_facture",
            "valider_facture",
            "annuler_facture",
            "liste_modeles",
            "creer_modele",
            "editer_modele",
            "creer_devis",
            "editer_devis",
            "liste_clients",
        ),
        "budget": (
            "finances",
            "budget_transactions",
            "budget_creer_transaction",
            "budget_editer_transaction",
            "budget_bilan",
            "budget_saisons",
            "budget_categories",
        ),
        "assemblees": (
            "gouvernance_reunions",
            "gouvernance_reunion",
            "gouvernance_editer_reunion",
        ),
        "reglages": (
            "parametres_identite",
            "parametres_site",
            "parametres_contact",
            "parametres_signataires",
            "editer_signataire",
            "parametres_fonctions",
            "equipe_bureau",
        ),
    },
}
_SECTION_PAR_ECRAN = {
    f"{espace}:{ecran}": section
    for espace, sections in SECTIONS.items()
    for section, ecrans in sections.items()
    for ecran in ecrans
}


def roles(request):
    """Expose `est_bureau`, `peut_ecrire_espace`, `dans_espace_connecte`,
    `section` et `fonctions`.

    `fonctions` porte les cases `module_*` des réglages : le rail et quelques
    écrans s'en servent pour taire une fonction en veille. Il est paresseux — une
    page publique, qui ne le lit pas, ne paie pas la requête.

    `dans_espace_connecte` était calculé en gabarit par un
    `namespace in 'espace_membre backoffice'` — un test de SOUS-CHAÎNE, donc vrai
    pour un futur namespace « espace » ou « back ». Ici c'est une appartenance à
    un ensemble, et le test est écrit une fois.

    `peut_ecrire_espace` passe par le contexte plutôt que par chaque vue : une
    douzaine d'écrans offrent un geste d'écriture, et un drapeau oublié dans
    l'un d'eux redonnerait un bouton qui mène à un refus.
    """
    correspondance = getattr(request, "resolver_match", None)
    return {
        "fonctions": SimpleLazyObject(ParametresAssociation.load),
        "est_bureau": est_bureau(request.user),
        "section": _SECTION_PAR_ECRAN.get(correspondance.view_name if correspondance else ""),
        "peut_ecrire_espace": peut_ecrire_espace_membre(request.user),
        "dans_espace_connecte": bool(
            request.user.is_authenticated
            and correspondance
            and correspondance.namespace in ESPACES_CONNECTES
        ),
    }
