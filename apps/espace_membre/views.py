"""Vues de l'espace membre connecté.

Règle anti-IDOR (NON NÉGOCIABLE) : chaque écran filtre selon
`request.user.membre`, jamais selon un identifiant fourni dans l'URL. Pour les
projets, la propriété se vérifie par appartenance aux `porteurs` du spectacle :
`get_object_or_404(Spectacle, pk=pk, porteurs=membre)` renvoie 404 (et non 403)
si le membre n'est pas porteur, sans révéler l'existence de la fiche.
"""

from __future__ import annotations

import logging
from functools import wraps
from pathlib import PurePosixPath

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.agenda import services as agenda_services
from apps.agenda.models import Evenement
from apps.budget.models import RecuFiscal
from apps.budget.services import assurer_pdf_recu
from apps.coeur.models import BrouillonPageArtiste, ParametresAssociation, champs_images_artiste
from apps.coeur.roles import est_bureau, peut_ecrire_espace_membre
from apps.coeur.services import (
    abandonner_brouillon,
    brouillon_de,
    brouillon_en_attente,
    definir_image,
    publier_page_artiste,
    regler_visibilite_page,
    retirer_image,
    utilisateur_depuis_uidb64,
)
from apps.common.fiches import appliquer_images
from apps.common.fichiers import reponse_fichier_prive
from apps.common.moderation import (
    TransitionModerationInvalide,
    depublier_par_auteur,
    peut_etre_publie_par_auteur,
    publier_par_auteur,
    signaler_modification_apres_publication,
)
from apps.common.pdf import RenduPDFIndisponible
from apps.common.requetes import cle_entiere
from apps.documents import services as documents_services
from apps.documents.models import Document, Dossier, EnvoiBureau
from apps.documents.services import DossierNonVide, EnvoiDejaTraite
from apps.gouvernance import services as gouvernance_services
from apps.gouvernance.models import Presence, Reunion
from apps.medias.models import Media
from apps.spectacles import services as spectacles_services
from apps.spectacles.models import Spectacle
from apps.vitrine.views import apercu_fiche_membre

from .forms import (
    CoordonneesForm,
    DeplacerDossierForm,
    DepotDocumentForm,
    DocumentAssociationForm,
    DocumentMembreForm,
    DossierCommunForm,
    EnvoiBureauForm,
    EvenementMembreForm,
    LienReseauFormSet,
    NouvelleVersionForm,
    PageArtisteForm,
    ProjetMembreForm,
    ReponseConvocationForm,
)

logger = logging.getLogger(__name__)


def _membre_connecte(request):
    """Fiche membre du compte connecté, ou None (ex. compte technique).

    `RelatedObjectDoesNotExist` hérite d'`AttributeError`, donc `getattr`
    renvoie proprement None si le compte n'a pas de fiche membre.
    """
    return getattr(request.user, "membre", None)


MESSAGE_LECTURE_SEULE = (
    "Votre adhésion a pris fin : votre espace reste consultable — reçus, "
    "documents et historique — mais vous ne pouvez plus y déposer ni modifier. "
    "Contactez le bureau pour la renouveler."
)

# Méthodes qui ne changent rien : la fin d'adhésion ne doit pas les fermer.
METHODES_DE_LECTURE = frozenset({"GET", "HEAD", "OPTIONS"})


def _adhesion_terminee(request) -> bool:
    """Vrai pour un compte dont la fiche membre existe et n'est plus active.

    On distingue ce cas de « pas de fiche membre du tout » : ce dernier est
    déjà traité par chaque vue, et mieux — par un 404 qui ne révèle pas
    l'existence de l'objet visé (SEC-01). Le lui voler rendrait un 302 bavard
    et lui servirait un message d'adhésion qu'il n'a jamais eue.
    """
    return _membre_connecte(request) is not None and not peut_ecrire_espace_membre(request.user)


def ecriture_requise(view):
    """Ferme l'ÉCRITURE à un membre dont l'adhésion a pris fin, pas la lecture.

    Posé sur les écrans qui MÊLENT consultation et geste d'écriture (un dossier
    et son formulaire de dépôt, une convocation et sa réponse) : les fermer
    entièrement fermerait la consultation, qui reste ouverte par décision
    (SEC-05). Seules les méthodes qui écrivent sont refusées, et par un message
    plutôt qu'un 403 — l'ancien membre n'a rien fait de mal.

    Pour un écran qui n'est QUE le geste, voir `page_d_ecriture`.
    """

    @wraps(view)
    def _verifie_ecriture(request, *args, **kwargs):
        if request.method not in METHODES_DE_LECTURE and _adhesion_terminee(request):
            messages.error(request, MESSAGE_LECTURE_SEULE)
            return redirect("espace_membre:tableau_de_bord")
        return view(request, *args, **kwargs)

    return login_required(_verifie_ecriture)


def page_d_ecriture(view):
    """Écran dont le seul objet est un geste d'écriture : créer, modifier,
    renommer, déplacer.

    La consultation n'y perd rien, puisqu'il n'y a rien à y consulter — et
    laisser passer le GET serait pire que de le fermer : le formulaire
    s'afficherait, l'ancien membre le remplirait, et l'enregistrement seul
    serait refusé. Il aurait perdu sa saisie pour apprendre à la fin ce qu'on
    pouvait lui dire au début.
    """

    @wraps(view)
    def _verifie_page(request, *args, **kwargs):
        if _adhesion_terminee(request):
            messages.error(request, MESSAGE_LECTURE_SEULE)
            return redirect("espace_membre:tableau_de_bord")
        return view(request, *args, **kwargs)

    return login_required(_verifie_page)


@login_required
def tableau_de_bord(request):
    """Accueil de l'espace membre : rappels à traiter, prochaines dates, projets.

    Pensé comme un point d'entrée vivant (agenda, créations) plutôt qu'un
    pense-bête administratif : l'adhésion n'y figure qu'en statut discret."""
    membre = _membre_connecte(request)
    contexte = {"membre": membre}
    if membre is not None:
        maintenant = timezone.now()
        statut_mod = Spectacle.StatutModeration

        adhesion = membre.adhesions.select_related("saison").order_by("-saison__date_debut").first()

        projets = list(Spectacle.objects.filter(porteurs=membre).order_by("-date_modification")[:6])

        # Prochaines dates de la troupe visibles par un membre ; on marque celles
        # où le membre intervient.
        evenements = list(
            Evenement.objects.filter(
                statut_moderation=statut_mod.PUBLIE,
                visibilite__in=[Evenement.Visibilite.PUBLIC, Evenement.Visibilite.MEMBRES],
                date_debut__gte=maintenant,
            )
            .select_related("lieu")
            .order_by("date_debut")[:4]
        )
        mes_dates = set(
            membre.interventions.filter(evenement__in=evenements).values_list(
                "evenement_id", flat=True
            )
        )
        for evenement in evenements:
            evenement.je_participe = evenement.pk in mes_dates

        # « À traiter » : réponses attendues du membre. Une adhésion terminée
        # n'attend plus rien de lui — lui réclamer une réponse qu'il ne peut
        # plus donner serait une impasse (SEC-05).
        peut_ecrire = peut_ecrire_espace_membre(request.user)
        convocations = []
        brouillons = []
        if peut_ecrire and ParametresAssociation.load().module_assemblees:
            convocations = list(
                Reunion.objects.filter(
                    statut=Reunion.Statut.CONVOQUEE,
                    type_reunion__in=[
                        Reunion.TypeReunion.AG_ORDINAIRE,
                        Reunion.TypeReunion.AG_EXTRAORDINAIRE,
                    ],
                    date__gte=maintenant,
                )
                .exclude(presences__membre=membre)
                .order_by("date")
            )
        if peut_ecrire:
            brouillons = list(
                Spectacle.objects.filter(
                    porteurs=membre, statut_moderation=statut_mod.BROUILLON
                ).order_by("titre")
            )
        adhesion_en_attente = adhesion is not None and not adhesion.a_jour

        contexte.update(
            {
                "adhesion": adhesion,
                "projets": projets,
                "evenements": evenements,
                "convocations": convocations,
                "brouillons": brouillons,
                "adhesion_en_attente": adhesion_en_attente,
                "rien_a_traiter": not (convocations or brouillons or adhesion_en_attente),
            }
        )
    return render(request, "espace_membre/tableau_de_bord.html", contexte)


@page_d_ecriture
def mon_profil(request):
    """Édition par le membre de SA page publique — dans son **brouillon**.

    Anti-IDOR par construction : on agit sur `request.user.membre`, jamais sur
    un identifiant d'URL — un membre ne peut éditer que sa fiche.

    Deux gestes, et ils ne font pas la même chose. « Enregistrer le brouillon »
    range le travail sans rien mettre en ligne. « Publier » enregistre PUIS
    recopie sur la fiche publique — enregistrer d'abord, parce que personne ne
    clique « Publier » en voulant mettre en ligne la version d'avant.

    Le téléphone et les réseaux sociaux ne passent pas par le brouillon : l'un
    n'est pas public, les autres sont une liste et non une présentation. Ils
    sont enregistrés tout de suite, et l'écran le dit là où ils se saisissent.
    """
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")

    # Créé seulement quand on écrit : afficher l'écran ne doit pas laisser une
    # ligne en base pour quelqu'un qui n'a fait que regarder.
    brouillon = brouillon_de(membre, creer=request.method == "POST")

    if request.method == "POST":
        form = PageArtisteForm(request.POST, request.FILES, instance=brouillon)
        coordonnees = CoordonneesForm(request.POST, instance=membre)
        formset = LienReseauFormSet(request.POST, instance=membre)
        if form.is_valid() and coordonnees.is_valid() and formset.is_valid():
            form.instance.modifie_par = request.user
            form.save()
            coordonnees.save()
            donnees = form.cleaned_data
            # Un seul passage pour toutes les images du jeu : deux blocs
            # jumeaux auraient divergé au premier correctif porté sur un seul.
            for champ, prefixe in PageArtisteForm.IMAGES.items():
                if donnees.get(f"{prefixe}_fichier"):
                    definir_image(
                        brouillon,
                        champ,
                        donnees[f"{prefixe}_fichier"],
                        donnees[f"{prefixe}_alt"],
                        cree_par=request.user,
                    )
                elif donnees.get(f"retirer_{prefixe}"):
                    retirer_image(brouillon, champ)
            formset.save()

            if request.POST.get("action") == "publier":
                nouveau = publier_page_artiste(membre, par=request.user)
                if regler_visibilite_page(membre, visible=True) or nouveau:
                    messages.success(request, "Votre page est en ligne et à jour.")
                else:
                    messages.info(
                        request, "Rien de neuf à publier : votre page en ligne dit déjà cela."
                    )
            else:
                messages.success(
                    request, "Brouillon enregistré. Votre page publique n'a pas changé."
                )
            return redirect("espace_membre:mon_profil")
    else:
        form = PageArtisteForm(instance=brouillon)
        coordonnees = CoordonneesForm(instance=membre)
        formset = LienReseauFormSet(instance=membre)

    return render(
        request,
        "espace_membre/profil_form.html",
        {
            "form": form,
            "coordonnees": coordonnees,
            "formset": formset,
            "membre": membre,
            "brouillon": brouillon,
            "en_attente": brouillon_en_attente(membre),
        },
    )


@page_d_ecriture
@require_POST
def abandonner_mon_brouillon(request):
    """Jette le travail en cours et repart de la version en ligne.

    Le pendant d'« Enregistrer le brouillon » : sans lui, une retouche
    malheureuse ne se défait pas. Le geste est destructeur mais borné — il ne
    perd que du non-publié —, et le libellé du bouton dit exactement cela,
    comme les autres suppressions de l'espace membre.
    """
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")

    if abandonner_brouillon(membre):
        messages.success(
            request, "Modifications abandonnées : vous repartez de votre page en ligne."
        )
    else:
        messages.info(request, "Il n'y avait rien à abandonner.")
    return redirect("espace_membre:mon_profil")


@ecriture_requise
@require_POST
def masquer_ma_page(request):
    """Le membre retire sa page du site. Son contenu reste, publier la ramène."""
    membre = _membre_connecte(request)
    if membre is None:
        raise Http404
    regler_visibilite_page(membre, visible=False)
    messages.success(request, "Votre page n'est plus visible sur le site.")
    return redirect("espace_membre:mon_profil")


@login_required
def apercu_ma_page(request):
    """Ma page publique telle qu'elle serait si je publiais maintenant.

    Rendue par le **gabarit public** et le **contexte public**, pas par une
    maquette entretenue à côté : c'est tout ce qu'on demande à un aperçu, et une
    seconde implémentation finirait par ne plus dire la même chose.

    Le membre affiché est une instance NON enregistrée portant les valeurs du
    brouillon. Un aperçu qui écrirait serait exactement le contraire de ce que
    ce chantier construit.

    Réservé à son propriétaire par construction — aucun identifiant dans l'URL —
    et servi sans cache partagé ni indexation. Le `noindex` ne protège pas
    l'accès (la session s'en charge) ; il empêche l'aperçu de devenir une
    seconde adresse pour la même page.
    """
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")

    return apercu_fiche_membre(request, membre, retour=reverse("espace_membre:mon_profil"))


@login_required
def image_de_brouillon(request, pk: int):
    """Sert une image NON PUBLIÉE d'un brouillon de page artiste.

    L'identifiant est dans l'URL, donc forgeable : c'est la seule route de ce
    chantier qui doit refuser, et elle refuse sur le **rattachement métier**.
    Pas « qui a téléversé ce fichier » — `Media.cree_par` décrit un geste, pas
    une propriété, et le bureau peut avoir téléversé pour quelqu'un — mais
    « quel brouillon le référence », et ce brouillon doit être celui du
    demandeur. Le bureau y a droit aussi : il accompagne les pages.

    Refus en 404 et non en 403, comme partout dans l'espace membre : un 403
    confirmerait l'existence du fichier.
    """
    media = get_object_or_404(Media, pk=pk)
    if not media.est_prive:
        raise Http404  # une image publiée se sert par la racine web, pas par ici
    # Le rattachement se cherche sur TOUTES les images du jeu déduit. Nommer
    # `photo` ici aurait laissé la couverture de vidéo sans porteur : refusée à
    # son propriétaire, donc invisible dans son propre aperçu — et le jour où
    # quelqu'un aurait « réparé » ça en retirant le garde, elle serait devenue
    # lisible par n'importe qui.
    rattachement = Q()
    for champ in champs_images_artiste():
        rattachement |= Q(**{champ: media})
    porteur = BrouillonPageArtiste.objects.filter(rattachement).first()
    if porteur is None:
        raise Http404
    membre = _membre_connecte(request)
    proprietaire = membre is not None and porteur.membre_id == membre.pk
    if not (proprietaire or est_bureau(request.user)):
        raise Http404
    return reponse_fichier_prive(media.fichier_prive, inline=True)


@login_required
def mes_projets(request):
    """« Mes spectacles et dates » : tout ce que le membre publie, sur un écran.

    Anti-IDOR : les spectacles se filtrent par `porteurs`, les dates par
    `cree_par` (un événement n'a pas de porteurs)."""
    membre = _membre_connecte(request)
    projets = Spectacle.objects.none()
    if membre is not None:
        projets = Spectacle.objects.filter(porteurs=membre).order_by("-date_modification")
    evenements = Evenement.objects.filter(cree_par=request.user).order_by("-date_debut")
    return render(
        request,
        "espace_membre/mes_creations.html",
        {"membre": membre, "projets": projets, "evenements": evenements},
    )


@login_required
def mes_evenements(request):
    """Ancienne page dédiée : les dates vivent sur « Mes spectacles et dates ».
    La route reste pour les liens et signets déjà distribués."""
    return redirect(reverse("espace_membre:mes_projets") + "#t-dates")


def _retirer_du_site(request, fiche, retour):
    """Repasse en brouillon une fiche dont la propriété est DÉJÀ vérifiée."""
    try:
        depublier_par_auteur(fiche)
    except TransitionModerationInvalide as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"« {fiche} » n'est plus en ligne. Il reste dans vos brouillons.")
    return redirect(retour, pk=fiche.pk)


@ecriture_requise
@require_POST
def retirer_projet(request, pk):
    """L'auteur retire son spectacle du site (anti-IDOR par `porteurs`)."""
    membre = _membre_connecte(request)
    if membre is None:
        raise Http404
    projet = get_object_or_404(Spectacle, pk=pk, porteurs=membre)
    return _retirer_du_site(request, projet, "espace_membre:voir_projet")


@ecriture_requise
@require_POST
def retirer_evenement(request, pk):
    """L'auteur retire sa date du site (anti-IDOR par `cree_par`)."""
    evenement = get_object_or_404(Evenement, pk=pk, cree_par=request.user)
    return _retirer_du_site(request, evenement, "espace_membre:voir_evenement")


@page_d_ecriture
def creer_projet(request):
    """Création d'un spectacle par un membre : gardé en brouillon, ou mis en ligne
    aussitôt (bouton « Publier »)."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(
            request, "Votre compte n'est pas rattaché à une fiche membre : création impossible."
        )
        return redirect("espace_membre:tableau_de_bord")

    if request.method == "POST":
        form = ProjetMembreForm(request.POST, request.FILES)
        if form.is_valid():
            projet = form.save(commit=False)
            projet.cree_par = request.user
            projet.save()  # pk nécessaire avant d'ajouter le M2M porteurs
            projet.porteurs.add(membre)
            appliquer_images(projet, form, request, spectacles_services)
            if request.POST.get("action") == "publier":
                publier_par_auteur(projet)
                messages.success(request, "Votre spectacle est en ligne.")
            else:
                messages.success(request, "Brouillon enregistré.")
            return redirect("espace_membre:voir_projet", pk=projet.pk)
    else:
        form = ProjetMembreForm()

    return render(
        request,
        "espace_membre/projet_form.html",
        {"form": form, "projet": None, "peut_publier": True},
    )


@login_required
def voir_projet(request, pk):
    """Fiche (lecture seule) d'un projet du membre — anti-IDOR par `porteurs`.
    Point d'entrée depuis « Mes projets » : on regarde, puis on édite au besoin."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")
    projet = get_object_or_404(Spectacle, pk=pk, porteurs=membre)
    # Une date appartient à qui l'a créée : le brouillon d'un autre porteur et
    # les dates internes du bureau ne paraissent pas ici.
    dates = (
        projet.representations.filter(
            Q(cree_par=request.user)
            | Q(
                statut_moderation=Evenement.StatutModeration.PUBLIE,
                visibilite__in=[Evenement.Visibilite.PUBLIC, Evenement.Visibilite.MEMBRES],
            )
        )
        .select_related("lieu")
        .order_by("date_debut")
    )
    return render(
        request,
        "espace_membre/projet_detail.html",
        {"projet": projet, "dates": dates},
    )


@page_d_ecriture
def editer_projet(request, pk):
    """Édition d'un spectacle du membre. La propriété est vérifiée par le filtre
    `porteurs=membre` (anti-IDOR). L'auteur édite dans tous les états ; sur une
    fiche en ligne, la retouche paraît immédiatement et la signale au bureau."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")

    projet = get_object_or_404(Spectacle, pk=pk, porteurs=membre)

    if request.method == "POST":
        etait_publie = projet.est_publie
        form = ProjetMembreForm(request.POST, request.FILES, instance=projet)
        if form.is_valid():
            form.save()
            appliquer_images(projet, form, request, spectacles_services)
            if request.POST.get("action") == "publier" and peut_etre_publie_par_auteur(projet):
                publier_par_auteur(projet)
                messages.success(request, "Votre spectacle est en ligne.")
            elif etait_publie:
                signaler_modification_apres_publication(projet)
                messages.success(request, "Modifications en ligne.")
            else:
                messages.success(request, "Modifications enregistrées.")
            return redirect("espace_membre:voir_projet", pk=projet.pk)
    else:
        form = ProjetMembreForm(instance=projet)

    return render(
        request,
        "espace_membre/projet_form.html",
        {
            "form": form,
            "projet": projet,
            "peut_publier": peut_etre_publie_par_auteur(projet),
        },
    )


# --- Dates du membre -------------------------------------
# Propriété par `cree_par` (l'événement n'a pas de « porteurs ») : le filtre
# `cree_par=request.user` est la garantie anti-IDOR.


@page_d_ecriture
def creer_evenement(request):
    """Création d'une date par un membre : gardée en brouillon, ou mise en ligne
    aussitôt (bouton « Publier »). Ouverte depuis un spectacle du membre
    (`?spectacle=<pk>`), elle lui est déjà reliée et y ramène ensuite."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(
            request, "Votre compte n'est pas rattaché à une fiche membre : proposition impossible."
        )
        return redirect("espace_membre:tableau_de_bord")

    # Anti-IDOR : le spectacle d'un autre est ignoré, sans révéler son titre.
    spectacle = Spectacle.objects.filter(
        pk=cle_entiere(request.GET.get("spectacle")), porteurs=membre
    ).first()
    evenement = Evenement(spectacle=spectacle, titre=spectacle.titre if spectacle else "")

    if request.method == "POST":
        form = EvenementMembreForm(request.POST, request.FILES, instance=evenement, membre=membre)
        if form.is_valid():
            evenement = form.save(commit=False)
            evenement.cree_par = request.user
            evenement.save()
            appliquer_images(evenement, form, request, agenda_services)
            if request.POST.get("action") == "publier":
                publier_par_auteur(evenement)
                messages.success(request, "Votre date est en ligne.")
            else:
                messages.success(request, "Brouillon enregistré.")
            if spectacle is not None:
                return redirect("espace_membre:voir_projet", pk=spectacle.pk)
            return redirect("espace_membre:voir_evenement", pk=evenement.pk)
    else:
        form = EvenementMembreForm(instance=evenement, membre=membre)

    return render(
        request,
        "espace_membre/evenement_form.html",
        {
            "form": form,
            "evenement": None,
            "peut_publier": True,
            "spectacle_retour": spectacle,
        },
    )


@login_required
def voir_evenement(request, pk):
    """Fiche (lecture seule) d'un événement du membre — anti-IDOR par `cree_par`.
    Point d'entrée depuis « Mes événements » : on regarde, puis on édite au besoin."""
    evenement = get_object_or_404(
        Evenement.objects.select_related("lieu", "spectacle", "affiche"),
        pk=pk,
        cree_par=request.user,
    )
    membre = _membre_connecte(request)
    spectacle_du_membre = (
        membre is not None
        and evenement.spectacle_id is not None
        and evenement.spectacle.porteurs.filter(pk=membre.pk).exists()
    )
    return render(
        request,
        "espace_membre/evenement_detail.html",
        {"evenement": evenement, "spectacle_du_membre": spectacle_du_membre},
    )


@page_d_ecriture
def editer_evenement(request, pk):
    """Édition d'une date du membre. Propriété vérifiée par `cree_par=request.user`
    (anti-IDOR). L'auteur édite dans tous les états ; sur une date en ligne, la
    retouche paraît immédiatement et la signale au bureau."""
    membre = _membre_connecte(request)
    evenement = get_object_or_404(Evenement, pk=pk, cree_par=request.user)

    if request.method == "POST":
        etait_publie = evenement.est_publie
        form = EvenementMembreForm(request.POST, request.FILES, instance=evenement, membre=membre)
        if form.is_valid():
            form.save()
            appliquer_images(evenement, form, request, agenda_services)
            if request.POST.get("action") == "publier" and peut_etre_publie_par_auteur(evenement):
                publier_par_auteur(evenement)
                messages.success(request, "Votre date est en ligne.")
            elif etait_publie:
                signaler_modification_apres_publication(evenement)
                messages.success(request, "Modifications en ligne.")
            else:
                messages.success(request, "Modifications enregistrées.")
            return redirect("espace_membre:voir_evenement", pk=evenement.pk)
    else:
        form = EvenementMembreForm(instance=evenement, membre=membre)

    return render(
        request,
        "espace_membre/evenement_form.html",
        {
            "form": form,
            "evenement": evenement,
            "peut_publier": peut_etre_publie_par_auteur(evenement),
        },
    )


# --- Activation de compte (lien envoyé/transmis par le bureau) --------------


def activer_compte(request, uidb64, token):
    """Le membre définit son mot de passe via un lien d'activation signé.

    Vue PUBLIQUE (le membre n'est pas encore connecté) mais protégée par un
    token à usage unique : il devient caduc dès que le mot de passe est défini,
    et expire selon `PASSWORD_RESET_TIMEOUT`. Un lien invalide n'en dit pas plus
    (pas de distinction utilisateur inconnu / token périmé)."""
    user = utilisateur_depuis_uidb64(uidb64)
    if user is None or not default_token_generator.check_token(user, token):
        return render(request, "espace_membre/activation.html", {"lien_valide": False})

    if request.method == "POST":
        form = SetPasswordForm(user, request.POST)
        if form.is_valid():
            form.save()
            messages.success(
                request, "Mot de passe défini : vous pouvez maintenant vous connecter."
            )
            return redirect("espace_membre:connexion")
    else:
        form = SetPasswordForm(user)

    return render(request, "espace_membre/activation.html", {"lien_valide": True, "form": form})


# --- Documents privés : consultation + téléchargement contrôlé -------------
# Les fichiers vivent hors racine web (StockagePrive) : l'accès passe TOUJOURS
# par une vue authentifiée qui contrôle la confidentialité (règle 5).


def _peut_voir_dossier_membre(user, dossier) -> bool:
    """Autorisation de lecture d'un dossier PERSONNEL (espace PERSO).

    - branche Perso (visibilité PRIVE) : le propriétaire uniquement (bureau exclu) ;
    - branche Bureau (visibilité BUREAU) : le propriétaire et le bureau.
    (Le partage avec la troupe passe désormais par la branche « Partagé » /
    espace commun, pas par les dossiers personnels.)
    """
    membre = getattr(user, "membre", None)
    if membre is not None and dossier.proprietaire_id == membre.pk:
        return True
    if dossier.visibilite == Dossier.Visibilite.BUREAU:
        return est_bureau(user)
    return False


def _dossiers_membre_visibles(user):
    """Queryset des dossiers PERSONNELS (espace PERSO) visibles par `user` :
    ses propres dossiers, plus — pour le bureau — les dossiers « transmis au
    bureau ». Base anti-IDOR des vues de la branche personnelle."""
    membre = getattr(user, "membre", None)
    portee = Q(pk__in=())
    if membre is not None:
        portee |= Q(proprietaire=membre)
    if est_bureau(user):
        portee |= Q(visibilite=Dossier.Visibilite.BUREAU)
    return Dossier.objects.filter(espace=Dossier.Espace.PERSO).filter(portee)


def _peut_voir_espace_commun(user) -> bool:
    """Lecture de l'espace commun : tout membre (et le bureau)."""
    return getattr(user, "membre", None) is not None or est_bureau(user)


def _peut_acceder_document(user, document) -> bool:
    """Autorisation d'accès à un document, selon l'espace de son dossier.

    - Dossier PERSONNEL : suit la visibilité du dossier (`_peut_voir_dossier_membre`)
      — un dossier privé n'est PAS visible du bureau.
    - Dossier COMMUN : tout membre (troupe collaborative).
    - Dossier ASSOCIATION / non classé : logique historique par confidentialité
      (PUBLIC → tout connecté ; MEMBRES → membres ; PRIVÉ → bureau ou déposant).

    Une ancienne version suit les droits de la version COURANTE : passer un
    document en « Privé » laissait sinon l'ancienne lisible à qui en gardait
    l'adresse.
    """
    document = documents_services.version_courante(document)
    dossier = document.dossier
    if dossier is not None:
        if dossier.espace == Dossier.Espace.PERSO:
            return _peut_voir_dossier_membre(user, dossier)
        if dossier.espace == Dossier.Espace.COMMUN:
            return _peut_voir_espace_commun(user)
    if est_bureau(user):
        return True
    conf = document.confidentialite
    if conf == Document.Confidentialite.CONNECTES:
        return True
    if conf == Document.Confidentialite.MEMBRES:
        return getattr(user, "membre", None) is not None
    return document.cree_par_id == user.id


def _documents_accessibles(user):
    """Documents ASSOCIATIFS (version courante) visibles par l'utilisateur.

    Les fichiers personnels et communs vivent dans leurs propres écrans et sont
    exclus ici ; les documents non classés (sans dossier) restent inclus."""
    base = Document.objects.filter(courant=True).filter(
        Q(dossier__isnull=True) | Q(dossier__espace=Dossier.Espace.ASSOCIATION)
    )
    if est_bureau(user):
        return base.order_by("titre")
    niveaux = {Document.Confidentialite.CONNECTES}
    if getattr(user, "membre", None) is not None:
        niveaux.add(Document.Confidentialite.MEMBRES)
    return base.filter(confidentialite__in=niveaux).order_by("titre")


@login_required
def telecharger_document(request, pk):
    """Sert un document privé après contrôle des droits. Renvoie 404 (et non
    403) sur un document interdit : on ne révèle pas son existence."""
    document = get_object_or_404(Document.objects.select_related("dossier"), pk=pk)
    if not _peut_acceder_document(request.user, document):
        raise Http404
    # Nom présenté = titre + extension réelle du fichier.
    extension = PurePosixPath(document.fichier.name).suffix
    return reponse_fichier_prive(
        document.fichier, nom_telechargement=f"{document.titre}{extension}"
    )


# --- Documents : deux espaces, et un envoi au bureau -------------------------
#   • Association : documents officiels (espace=ASSOCIATION) — rangés par le bureau,
#                   lecture membre filtrée par confidentialité ;
#   • Troupe      : espace commun collaboratif (espace=COMMUN) ;
#   • Envoyer au bureau : `EnvoiBureau`, une pièce remise puis traitée.
# Les anciennes branches « Perso » et « Bureau » (dossiers personnels) ne se créent
# plus depuis le 24 décembre 2026. Celles qui existent restent affichées et
# utilisables par leur propriétaire : on n'a rien effacé.
# Un sous-dossier hérite de la branche de sa racine (cf. services). Anti-accès :
# get_object_or_404 filtré par branche → un pk forgé d'une autre branche = 404.

PERSO = Dossier.Espace.PERSO
COMMUN = Dossier.Espace.COMMUN
ASSOCIATION = Dossier.Espace.ASSOCIATION
PRIVE = Dossier.Visibilite.PRIVE
BUREAU = Dossier.Visibilite.BUREAU


def _annoter_nb_docs(queryset):
    """Ajoute `nb_docs` (nombre de documents courants) à un queryset de dossiers."""
    return queryset.annotate(nb_docs=Count("documents", filter=Q(documents__courant=True)))


def _qs_branche(membre, branche, *, racines=False):
    """Queryset des dossiers d'une branche (`perso`/`partage`/`bureau`/`association`)."""
    base = Dossier.get_root_nodes() if racines else Dossier.objects
    if branche == "partage":
        return base.filter(espace=COMMUN)
    if branche == "association":
        return base.filter(espace=ASSOCIATION)
    if membre is None:
        return base.none()
    vis = BUREAU if branche == "bureau" else PRIVE
    return base.filter(espace=PERSO, proprietaire=membre, visibilite=vis)


# Les branches où l'on crée encore un dossier, dans l'ordre de la page.
BRANCHES_DOSSIER = ("association", "partage")


def _form_dossier(branche="dossier", donnees=None):
    """Formulaire de création de dossier, aux id préfixés par sa branche.

    La page « Documents » en rend DEUX (un par espace), et l'écran d'un
    dossier en rend un à côté du formulaire de téléversement, qui porte aussi un
    champ « description ». Sans préfixe distinct, toutes ces copies rendent les
    mêmes `id_nom` / `id_description` : un `label` cliqué envoie alors le focus
    dans le premier champ de la page au lieu de celui qu'on visait, et toute
    référence `aria-*` devient ambiguë.
    """
    return DossierCommunForm(donnees, auto_id=f"id_{branche}_%s")


def _arbres_fichiers(membre, dossier_courant_id=None, *, avec_association=False):
    """Contexte des arbres du panneau latéral. L'arbre Association (arborescence
    des dossiers officiels) n'est exposé qu'au bureau ; un membre n'a qu'une liste
    plate des documents accessibles (aucun nom de dossier officiel révélé)."""

    def annote(branche):
        return Dossier.get_annotated_list_qs(_qs_branche(membre, branche).order_by("path"))

    return {
        "arbre_perso": annote("perso"),
        "arbre_partage": annote("partage"),
        "arbre_bureau": annote("bureau"),
        "arbre_association": annote("association") if avec_association else [],
        "dossier_courant_id": dossier_courant_id,
    }


def _deposer_document(form, par) -> None:
    """Range un dépôt validé à la destination choisie dans `DepotDocumentForm`."""
    destination = form.cleaned_data["destination"]
    dossier, confidentialite = None, None
    if destination == form.ASSO_MEMBRES:
        confidentialite = Document.Confidentialite.MEMBRES
    elif destination == form.ASSO_BUREAU:
        confidentialite = Document.Confidentialite.PRIVE
    elif destination == form.TROUPE:
        dossier = documents_services.dossier_general_troupe()
    else:
        dossier = Dossier.objects.get(pk=destination.removeprefix("dossier-"), espace=COMMUN)
    documents_services.televerser_fichier(
        dossier,
        titre=form.cleaned_data["titre"],
        fichier=form.cleaned_data["fichier"],
        par=par,
        confidentialite=confidentialite,
    )


def _creer_dossier_racine(form, branche) -> None:
    creer = (
        documents_services.creer_dossier_association
        if branche == "association"
        else documents_services.creer_dossier_commun
    )
    creer(nom=form.cleaned_data["nom"], description=form.cleaned_data["description"])


@ecriture_requise
def mes_fichiers(request):
    """« Documents » : l'association, la troupe, et l'envoi au bureau.

    Trois gestes POST, distingués par `form_type` : déposer un document, l'envoyer
    au bureau, créer un dossier. L'espace Association n'est ouvert qu'au bureau."""
    membre = _membre_connecte(request)
    peut_ecrire_asso = est_bureau(request.user)
    # Le bureau (staff/superuser) peut ne pas avoir de fiche membre : on le laisse
    # tout de même accéder aux documents pour gérer l'espace Association.
    if membre is None and not peut_ecrire_asso:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")

    geste = request.POST.get("form_type") if request.method == "POST" else None
    branche = request.POST.get("branche")

    def donnees(nom):
        return (request.POST, request.FILES) if geste == nom else (None, None)

    depot_form = DepotDocumentForm(
        *donnees("document"),
        dans_la_troupe=membre is not None,
        bureau=peut_ecrire_asso,
        auto_id="id_depot_%s",
    )
    envoi_form = EnvoiBureauForm(*donnees("envoi"), auto_id="id_envoi_%s")
    formulaires_dossier = {b: _form_dossier(b) for b in BRANCHES_DOSSIER}

    if geste == "document" and depot_form.is_valid():
        _deposer_document(depot_form, request.user)
        messages.success(request, "Document déposé.")
        return redirect("espace_membre:mes_fichiers")
    if geste == "envoi":
        if membre is None:
            raise Http404  # un envoi vient d'un membre
        if envoi_form.is_valid():
            envoi_form.instance.membre = membre
            envoi_form.save()
            messages.success(request, "C'est envoyé. Le bureau le verra dans ses choses à faire.")
            return redirect(reverse("espace_membre:mes_fichiers") + "#t-envoi")
    if geste == "dossier":
        if branche not in BRANCHES_DOSSIER:
            raise Http404
        if (branche == "association" and not peut_ecrire_asso) or (
            branche == "partage" and membre is None
        ):
            raise Http404
        formulaires_dossier[branche] = _form_dossier(branche, request.POST)
        if formulaires_dossier[branche].is_valid():
            _creer_dossier_racine(formulaires_dossier[branche], branche)
            messages.success(request, "Dossier créé.")
            return redirect("espace_membre:mes_fichiers")

    # Espace Association : le bureau voit l'arborescence (dossiers) + les documents
    # non classés ; un membre n'a qu'une liste PLATE des documents qu'il peut lire
    # (filtrés par confidentialité — aucun nom de dossier officiel exposé).
    association_docs = _documents_accessibles(request.user).select_related("dossier")
    if peut_ecrire_asso:
        association_roots = _annoter_nb_docs(_qs_branche(membre, "association", racines=True))
        association_docs = association_docs.filter(dossier__isnull=True)
    else:
        association_roots = Dossier.objects.none()

    recus = RecuFiscal.objects.none()
    if membre is not None and ParametresAssociation.load().module_recus:
        recus = RecuFiscal.objects.filter(membre=membre).order_by("-date_versement", "-numero")

    contexte = {
        "membre": membre,
        "depot_form": depot_form,
        "envoi_form": envoi_form,
        "envois": membre.envois_bureau.all() if membre is not None else [],
        "partage_roots": _annoter_nb_docs(_qs_branche(membre, "partage", racines=True)),
        "association_roots": association_roots,
        "association_docs": association_docs.order_by("titre"),
        # D'avant les deux espaces : montrés seulement s'il en reste.
        "perso_roots": _annoter_nb_docs(_qs_branche(membre, "perso", racines=True)),
        "bureau_roots": _annoter_nb_docs(_qs_branche(membre, "bureau", racines=True)),
        "peut_ecrire_asso": peut_ecrire_asso,
        "formulaires_dossier": formulaires_dossier,
        "branche_active": branche,
        # Les reçus fiscaux ne sont pas des `Document` (ils vivent dans budget,
        # avec leur PDF rendu à la demande) : ils forment leur propre section.
        "recus": recus,
    }
    contexte.update(_arbres_fichiers(membre, avec_association=peut_ecrire_asso))
    return render(request, "espace_membre/mes_fichiers.html", contexte)


@login_required
def telecharger_envoi(request, pk):
    """Sert une pièce remise au bureau : à son auteur et au bureau seulement.
    404 sinon, sans révéler l'existence de l'envoi (anti-IDOR)."""
    envois = EnvoiBureau.objects.all()
    if not est_bureau(request.user):
        envois = envois.filter(membre__user=request.user)
    envoi = get_object_or_404(envois, pk=pk)
    extension = PurePosixPath(envoi.fichier.name).suffix
    return reponse_fichier_prive(envoi.fichier, nom_telechargement=f"{envoi.titre}{extension}")


@ecriture_requise
@require_POST
def reprendre_envoi(request, pk):
    """Le membre reprend un document envoyé par erreur, tant qu'il n'est pas traité."""
    membre = _membre_connecte(request)
    if membre is None:
        raise Http404
    envoi = get_object_or_404(EnvoiBureau, pk=pk, membre=membre)
    try:
        documents_services.retirer_envoi(envoi)
    except EnvoiDejaTraite as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Envoi repris : le bureau ne le voit plus.")
    return redirect(reverse("espace_membre:mes_fichiers") + "#t-envoi")


@ecriture_requise
def dossier_membre(request, pk):
    """Détail d'un dossier personnel (branche Perso ou Bureau). Le propriétaire y
    crée des sous-dossiers / téléverse ; le bureau peut lire les dossiers
    « transmis au bureau »."""
    membre = _membre_connecte(request)
    dossier = get_object_or_404(_dossiers_membre_visibles(request.user), pk=pk)
    est_proprio = membre is not None and dossier.proprietaire_id == membre.pk

    dossier_form = _form_dossier()
    document_form = DocumentMembreForm()
    if request.method == "POST":
        if not est_proprio:
            raise Http404  # seul le propriétaire modifie son dossier
        if request.POST.get("form_type") == "dossier":
            dossier_form = _form_dossier(donnees=request.POST)
            if dossier_form.is_valid():
                documents_services.creer_dossier_membre(
                    membre,
                    nom=dossier_form.cleaned_data["nom"],
                    description=dossier_form.cleaned_data["description"],
                    parent=dossier,  # hérite de la branche du parent
                )
                messages.success(request, "Sous-dossier créé.")
                return redirect("espace_membre:dossier_membre", pk=dossier.pk)
        elif request.POST.get("form_type") == "document":
            document_form = DocumentMembreForm(request.POST, request.FILES)
            if document_form.is_valid():
                documents_services.televerser_fichier(
                    dossier,
                    titre=document_form.cleaned_data["titre"],
                    fichier=document_form.cleaned_data["fichier"],
                    description=document_form.cleaned_data["description"],
                    par=request.user,
                )
                messages.success(request, "Fichier ajouté.")
                return redirect("espace_membre:dossier_membre", pk=dossier.pk)

    visibles = _dossiers_membre_visibles(request.user)
    sous_dossiers = _annoter_nb_docs(visibles.filter(pk__in=dossier.get_children().values("pk")))
    ancetres = visibles.filter(pk__in=dossier.get_ancestors().values("pk"))
    documents = dossier.documents.filter(courant=True).select_related("cree_par").order_by("titre")
    contexte = {
        "dossier": dossier,
        "est_proprio": est_proprio,
        "branche_bureau": dossier.visibilite == BUREAU,
        "ancetres": ancetres,
        "sous_dossiers": sous_dossiers,
        "documents": documents,
        "dossier_form": dossier_form,
        "document_form": document_form,
        "url_dossier": "espace_membre:dossier_membre",
        "url_suppr_doc": "espace_membre:supprimer_document_membre",
        "url_editer": "espace_membre:editer_dossier_membre",
        "url_suppr_dossier": "espace_membre:supprimer_dossier_membre",
        # Propriétaire ET adhésion en cours : la fin d'adhésion ferme le dépôt
        # dans ses propres dossiers, sans en fermer la lecture (SEC-05).
        "peut_ecrire": est_proprio and peut_ecrire_espace_membre(request.user),
    }
    contexte.update(_arbres_fichiers(membre, dossier.pk, avec_association=est_bureau(request.user)))
    return render(request, "espace_membre/dossier_detail.html", contexte)


@page_d_ecriture
def editer_dossier_membre(request, pk):
    """Renomme / redécrit un dossier personnel — propriétaire seul (404 sinon)."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")
    dossier = get_object_or_404(Dossier, pk=pk, proprietaire=membre)
    if request.method == "POST":
        form = DossierCommunForm(request.POST, instance=dossier)
        if form.is_valid():
            documents_services.renommer_dossier(
                dossier,
                nom=form.cleaned_data["nom"],
                description=form.cleaned_data["description"],
            )
            messages.success(request, "Dossier mis à jour.")
            return redirect("espace_membre:dossier_membre", pk=dossier.pk)
    else:
        form = DossierCommunForm(instance=dossier)
    return render(
        request,
        "espace_membre/dossier_form.html",
        {"form": form, "dossier": dossier, "url_dossier": "espace_membre:dossier_membre"},
    )


# --- Déplacement d'un dossier ------------------------------------------------


def _cibles_de_deplacement(dossier):
    """Dossiers où `dossier` peut légitimement atterrir.

    L'exclusion par `path__startswith` écarte d'un seul coup le dossier lui-même
    et tout son sous-arbre — c'est ce que le chemin matérialisé de treebeard
    permet de faire en une requête, là où un parcours des descendants en
    coûterait une par nœud."""
    cibles = Dossier.objects.filter(espace=dossier.espace).exclude(path__startswith=dossier.path)
    if dossier.espace == PERSO:
        cibles = cibles.filter(proprietaire_id=dossier.proprietaire_id)
    return cibles.order_by("path")


def _peut_deplacer(user, membre, dossier) -> bool:
    """Qui a le droit de déplacer quoi, en un seul endroit.

    Le déplacement est plus lourd de conséquences qu'un simple renommage : il
    change la visibilité de tout un sous-arbre. Centraliser la décision ici
    évite qu'une des trois branches de la GED se retrouve un jour plus permissive
    que les autres par accident (règle 1)."""
    if dossier.espace == PERSO:
        return membre is not None and dossier.proprietaire_id == membre.pk
    if dossier.espace == COMMUN:
        return membre is not None
    return est_bureau(user)


@page_d_ecriture
def deplacer_dossier(request, pk):
    """Range un dossier ailleurs dans SON espace.

    Une seule vue pour les trois branches : le contrôle d'accès dépend de
    l'espace du dossier, et le rassembler ici vaut mieux que de le répéter."""
    dossier = get_object_or_404(Dossier, pk=pk)
    membre = _membre_connecte(request)
    if not _peut_deplacer(request.user, membre, dossier):
        raise Http404

    retours = {
        PERSO: "espace_membre:dossier_membre",
        COMMUN: "espace_membre:dossier_commun",
        ASSOCIATION: "espace_membre:dossier_association",
    }
    cibles = _cibles_de_deplacement(dossier)
    form = DeplacerDossierForm(request.POST or None, cibles=cibles)

    if request.method == "POST" and form.is_valid():
        try:
            documents_services.deplacer_dossier(dossier, nouveau_parent=form.cleaned_data["parent"])
        except documents_services.DeplacementInterdit as erreur:
            messages.error(request, str(erreur))
        else:
            messages.success(request, f"« {dossier.nom} » a été déplacé.")
            return redirect(retours[dossier.espace], pk=dossier.pk)

    return render(
        request,
        "espace_membre/dossier_deplacer.html",
        {
            "form": form,
            "dossier": dossier,
            "url_dossier": retours[dossier.espace],
            # Le sous-arbre suit : l'écran doit le dire avant, pas après.
            "nb_sous_dossiers": dossier.get_descendant_count(),
            "avec_visibilite": dossier.espace == PERSO,
        },
    )


@ecriture_requise
@require_POST
def supprimer_dossier_membre(request, pk):
    """Supprime un dossier personnel VIDE (propriétaire seul)."""
    membre = _membre_connecte(request)
    if membre is None:
        # Sans fiche, `proprietaire=None` désignerait les dossiers officiels et communs.
        raise Http404
    dossier = get_object_or_404(Dossier, pk=pk, espace=PERSO, proprietaire=membre)
    parent = dossier.get_parent()
    try:
        documents_services.supprimer_dossier_membre(dossier)
    except DossierNonVide:
        messages.error(request, "Le dossier doit être vide pour être supprimé.")
        return redirect("espace_membre:dossier_membre", pk=dossier.pk)
    messages.success(request, "Dossier supprimé.")
    if parent is not None:
        return redirect("espace_membre:dossier_membre", pk=parent.pk)
    return redirect("espace_membre:mes_fichiers")


@ecriture_requise
@require_POST
def supprimer_document_membre(request, pk):
    """Supprime un fichier personnel (anti-IDOR via le dossier)."""
    membre = _membre_connecte(request)
    if membre is None:
        # Sans fiche, `dossier__proprietaire=None` viserait aussi les documents
        # officiels, communs et non classés (PV…).
        raise Http404
    document = get_object_or_404(
        Document, pk=pk, dossier__espace=PERSO, dossier__proprietaire=membre
    )
    dossier_id = document.dossier_id
    documents_services.supprimer_document(document)
    messages.success(request, "Fichier supprimé.")
    return redirect("espace_membre:dossier_membre", pk=dossier_id)


# --- Branche « Partagé » : espace commun collaboratif ----------------------
# Tout membre y lit ET écrit. Les vues n'ouvrent que des dossiers `espace=COMMUN`.


@ecriture_requise
def dossier_commun(request, pk):
    """Détail d'un dossier commun : tout membre peut créer / téléverser."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")
    dossier = get_object_or_404(Dossier, pk=pk, espace=COMMUN)

    dossier_form = _form_dossier()
    document_form = DocumentMembreForm()
    if request.method == "POST":
        if request.POST.get("form_type") == "dossier":
            dossier_form = _form_dossier(donnees=request.POST)
            if dossier_form.is_valid():
                documents_services.creer_dossier_commun(
                    nom=dossier_form.cleaned_data["nom"],
                    description=dossier_form.cleaned_data["description"],
                    parent=dossier,
                )
                messages.success(request, "Sous-dossier créé.")
                return redirect("espace_membre:dossier_commun", pk=dossier.pk)
        elif request.POST.get("form_type") == "document":
            document_form = DocumentMembreForm(request.POST, request.FILES)
            if document_form.is_valid():
                documents_services.televerser_fichier(
                    dossier,
                    titre=document_form.cleaned_data["titre"],
                    fichier=document_form.cleaned_data["fichier"],
                    description=document_form.cleaned_data["description"],
                    par=request.user,
                )
                messages.success(request, "Fichier ajouté.")
                return redirect("espace_membre:dossier_commun", pk=dossier.pk)

    sous_dossiers = _annoter_nb_docs(dossier.get_children())
    documents = dossier.documents.filter(courant=True).select_related("cree_par").order_by("titre")
    contexte = {
        "dossier": dossier,
        "est_proprio": True,  # espace collaboratif : tout membre écrit
        "branche_bureau": False,
        "ancetres": dossier.get_ancestors(),
        "sous_dossiers": sous_dossiers,
        "documents": documents,
        "dossier_form": dossier_form,
        "document_form": document_form,
        "url_dossier": "espace_membre:dossier_commun",
        "url_suppr_doc": "espace_membre:supprimer_document_commun",
        "url_editer": "espace_membre:editer_dossier_commun",
        "url_suppr_dossier": "espace_membre:supprimer_dossier_commun",
        "peut_ecrire": peut_ecrire_espace_membre(request.user),
    }
    contexte.update(_arbres_fichiers(membre, dossier.pk, avec_association=est_bureau(request.user)))
    return render(request, "espace_membre/dossier_detail.html", contexte)


@page_d_ecriture
def editer_dossier_commun(request, pk):
    """Renomme / redécrit un dossier commun (tout membre)."""
    membre = _membre_connecte(request)
    if membre is None:
        messages.error(request, "Votre compte n'est pas rattaché à une fiche membre.")
        return redirect("espace_membre:tableau_de_bord")
    dossier = get_object_or_404(Dossier, pk=pk, espace=COMMUN)
    if request.method == "POST":
        form = DossierCommunForm(request.POST, instance=dossier)
        if form.is_valid():
            documents_services.renommer_dossier(
                dossier,
                nom=form.cleaned_data["nom"],
                description=form.cleaned_data["description"],
            )
            messages.success(request, "Dossier mis à jour.")
            return redirect("espace_membre:dossier_commun", pk=dossier.pk)
    else:
        form = DossierCommunForm(instance=dossier)
    return render(
        request,
        "espace_membre/dossier_form.html",
        {"form": form, "dossier": dossier, "url_dossier": "espace_membre:dossier_commun"},
    )


@ecriture_requise
@require_POST
def supprimer_dossier_commun(request, pk):
    """Supprime un dossier commun VIDE (tout membre)."""
    if _membre_connecte(request) is None:
        raise Http404
    dossier = get_object_or_404(Dossier, pk=pk, espace=COMMUN)
    parent = dossier.get_parent()
    try:
        documents_services.supprimer_dossier_membre(dossier)
    except DossierNonVide:
        messages.error(request, "Le dossier doit être vide pour être supprimé.")
        return redirect("espace_membre:dossier_commun", pk=dossier.pk)
    messages.success(request, "Dossier supprimé.")
    if parent is not None:
        return redirect("espace_membre:dossier_commun", pk=parent.pk)
    return redirect("espace_membre:mes_fichiers")


@ecriture_requise
@require_POST
def supprimer_document_commun(request, pk):
    """Supprime un fichier de la branche partagée (tout membre)."""
    if _membre_connecte(request) is None:
        raise Http404
    document = get_object_or_404(Document, pk=pk, dossier__espace=COMMUN)
    dossier_id = document.dossier_id
    documents_services.supprimer_document(document)
    messages.success(request, "Fichier supprimé.")
    return redirect("espace_membre:dossier_commun", pk=dossier_id)


# --- Branche « Association » : documents officiels de l'asso ----------------
# La NAVIGATION dans l'arborescence officielle (dossiers) est réservée au bureau,
# qui y crée / dépose / versionne / supprime. Un membre n'a PAS accès à l'arbre :
# il consulte une liste plate des documents accessibles (cf. `mes_fichiers`), sans
# jamais voir les noms de dossiers. Toute vue ci-dessous → 404 pour un non-bureau
# (on ne révèle jamais l'existence), et un pk hors espace=ASSOCIATION → 404.


@ecriture_requise
def dossier_association(request, pk):
    """Détail d'un dossier officiel (espace ASSOCIATION) — réservé au bureau
    (création de sous-dossiers, dépôt, versionnement)."""
    if not est_bureau(request.user):
        raise Http404  # les membres consultent via la liste plate, pas l'arbre
    membre = _membre_connecte(request)
    dossier = get_object_or_404(Dossier, pk=pk, espace=ASSOCIATION)
    peut_ecrire = True

    dossier_form = _form_dossier()
    document_form = DocumentAssociationForm()
    if request.method == "POST":
        if request.POST.get("form_type") == "dossier":
            dossier_form = _form_dossier(donnees=request.POST)
            if dossier_form.is_valid():
                documents_services.creer_dossier_association(
                    nom=dossier_form.cleaned_data["nom"],
                    description=dossier_form.cleaned_data["description"],
                    parent=dossier,
                )
                messages.success(request, "Sous-dossier créé.")
                return redirect("espace_membre:dossier_association", pk=dossier.pk)
        elif request.POST.get("form_type") == "document":
            document_form = DocumentAssociationForm(request.POST, request.FILES)
            if document_form.is_valid():
                documents_services.televerser_fichier(
                    dossier,
                    titre=document_form.cleaned_data["titre"],
                    fichier=document_form.cleaned_data["fichier"],
                    description=document_form.cleaned_data["description"],
                    par=request.user,
                    confidentialite=document_form.cleaned_data["confidentialite"],
                    date_validite=document_form.cleaned_data.get("date_validite"),
                )
                messages.success(request, "Fichier ajouté.")
                return redirect("espace_membre:dossier_association", pk=dossier.pk)

    # Documents du dossier filtrés par confidentialité (tout pour le bureau).
    documents = (
        _documents_accessibles(request.user)
        .filter(dossier=dossier)
        .select_related("cree_par")
        .order_by("titre")
    )
    contexte = {
        "dossier": dossier,
        "est_proprio": peut_ecrire,
        "branche_association": True,
        "branche_bureau": False,
        "ancetres": dossier.get_ancestors(),
        "sous_dossiers": _annoter_nb_docs(dossier.get_children()),
        "documents": documents,
        "dossier_form": dossier_form,
        "document_form": document_form,
        "url_dossier": "espace_membre:dossier_association",
        "url_suppr_doc": "espace_membre:supprimer_document_association",
        "url_editer": "espace_membre:editer_dossier_association",
        "url_suppr_dossier": "espace_membre:supprimer_dossier_association",
        "url_nouvelle_version": "espace_membre:nouvelle_version_association",
        "avec_confidentialite": True,
        "peut_ecrire": peut_ecrire,
    }
    contexte.update(_arbres_fichiers(membre, dossier.pk, avec_association=True))
    return render(request, "espace_membre/dossier_detail.html", contexte)


@page_d_ecriture
def editer_dossier_association(request, pk):
    """Renomme / redécrit un dossier officiel — bureau seul (404 sinon)."""
    if not est_bureau(request.user):
        raise Http404
    dossier = get_object_or_404(Dossier, pk=pk, espace=ASSOCIATION)
    if request.method == "POST":
        form = DossierCommunForm(request.POST, instance=dossier)
        if form.is_valid():
            documents_services.renommer_dossier(
                dossier,
                nom=form.cleaned_data["nom"],
                description=form.cleaned_data["description"],
            )
            messages.success(request, "Dossier mis à jour.")
            return redirect("espace_membre:dossier_association", pk=dossier.pk)
    else:
        form = DossierCommunForm(instance=dossier)
    return render(
        request,
        "espace_membre/dossier_form.html",
        {"form": form, "dossier": dossier, "url_dossier": "espace_membre:dossier_association"},
    )


@ecriture_requise
@require_POST
def supprimer_dossier_association(request, pk):
    """Supprime un dossier officiel VIDE — bureau seul."""
    if not est_bureau(request.user):
        raise Http404
    dossier = get_object_or_404(Dossier, pk=pk, espace=ASSOCIATION)
    parent = dossier.get_parent()
    try:
        documents_services.supprimer_dossier_membre(dossier)
    except DossierNonVide:
        messages.error(request, "Le dossier doit être vide pour être supprimé.")
        return redirect("espace_membre:dossier_association", pk=dossier.pk)
    messages.success(request, "Dossier supprimé.")
    if parent is not None:
        return redirect("espace_membre:dossier_association", pk=parent.pk)
    return redirect("espace_membre:mes_fichiers")


@ecriture_requise
@require_POST
def supprimer_document_association(request, pk):
    """Supprime un document officiel (dossier ou non classé) — bureau seul."""
    if not est_bureau(request.user):
        raise Http404
    document = get_object_or_404(
        Document, Q(dossier__espace=ASSOCIATION) | Q(dossier__isnull=True), pk=pk
    )
    dossier_id = document.dossier_id
    documents_services.supprimer_document(document)
    messages.success(request, "Fichier supprimé.")
    if dossier_id:
        return redirect("espace_membre:dossier_association", pk=dossier_id)
    return redirect("espace_membre:mes_fichiers")


@ecriture_requise
@require_POST
def nouvelle_version_association(request, pk):
    """Remplace un document officiel par une nouvelle version — bureau seul.

    Couvre aussi les documents non classés (`dossier=None`) — corrige un trou de
    l'ancienne GED."""
    if not est_bureau(request.user):
        raise Http404
    ancien = get_object_or_404(
        Document, Q(dossier__espace=ASSOCIATION) | Q(dossier__isnull=True), pk=pk
    )
    form = NouvelleVersionForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            documents_services.remplacer_document(
                ancien, fichier=form.cleaned_data["fichier"], par=request.user
            )
        except documents_services.VersionPerimee as erreur:
            messages.error(request, str(erreur))
        else:
            messages.success(request, "Nouvelle version enregistrée.")
    else:
        messages.error(request, "Aucun fichier fourni.")
    if ancien.dossier_id:
        return redirect("espace_membre:dossier_association", pk=ancien.dossier_id)
    return redirect("espace_membre:mes_fichiers")


# --- Convocations / comptes-rendus d'AG ------------------------------------
# Périmètre (anti-IDOR par queryset) : un membre voit les ASSEMBLÉES GÉNÉRALES
# une fois convoquées ; les réunions de bureau restent réservées au bureau
# (staff). Les réunions en préparation ne sont jamais exposées.

_STATUTS_REUNION_VISIBLES = [
    Reunion.Statut.CONVOQUEE,
    Reunion.Statut.TENUE,
    Reunion.Statut.ARCHIVEE,
]


def _reunions_visibles(user):
    """Réunions consultables par l'utilisateur, selon son rôle."""
    qs = Reunion.objects.filter(statut__in=_STATUTS_REUNION_VISIBLES)
    if est_bureau(user):
        return qs  # le bureau voit aussi les réunions de bureau
    if getattr(user, "membre", None) is None:
        return Reunion.objects.none()
    return qs.filter(
        type_reunion__in=[
            Reunion.TypeReunion.AG_ORDINAIRE,
            Reunion.TypeReunion.AG_EXTRAORDINAIRE,
        ]
    )


@login_required
def mes_convocations(request):
    """Liste des réunions (AG) auxquelles le membre connecté est convié."""
    reunions = _reunions_visibles(request.user).order_by("-date", "-id")
    return render(request, "espace_membre/mes_convocations.html", {"reunions": reunions})


def _reponse_du_membre(reunion, membre):
    """Présence et pouvoirs actuels du membre pour cette réunion (ou None)."""
    if membre is None:
        return None, None, None
    ma_presence = reunion.presences.filter(membre=membre).first()
    pouvoirs = gouvernance_services.pouvoirs_de_la_reunion(reunion)
    pouvoir_donne = next((p for p in pouvoirs if p.mandant_id == membre.pk), None)
    pouvoir_recu = next((p for p in pouvoirs if p.mandataire_id == membre.pk), None)
    return ma_presence, pouvoir_donne, pouvoir_recu


@ecriture_requise
def detail_convocation(request, pk):
    """Détail d'une convocation : ordre du jour, documents, PV, situation du
    membre, et — tant que l'AG est « Convoquée » — sa réponse (présence /
    pouvoir). 404 hors périmètre de visibilité (anti-IDOR)."""
    reunion = get_object_or_404(_reunions_visibles(request.user), pk=pk)
    membre = _membre_connecte(request)
    # Une adhésion terminée laisse lire la convocation mais retire le droit de
    # s'y déclarer : l'ancien membre n'est plus électeur (SEC-05).
    peut_repondre = (
        membre is not None
        and reunion.statut == Reunion.Statut.CONVOQUEE
        and peut_ecrire_espace_membre(request.user)
    )

    ma_presence, pouvoir_donne, pouvoir_recu = _reponse_du_membre(reunion, membre)

    form = None
    if peut_repondre:
        if request.method == "POST":
            form = ReponseConvocationForm(request.POST, membre=membre)
            if form.is_valid():
                statut = form.cleaned_data["statut"]
                try:
                    if statut == Presence.Statut.REPRESENTE:
                        gouvernance_services.donner_pouvoir(
                            reunion, membre, form.cleaned_data["mandataire"]
                        )
                    else:
                        gouvernance_services.enregistrer_presence_membre(reunion, membre, statut)
                except gouvernance_services.ReponseConvocationImpossible as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, "Votre réponse a été enregistrée.")
                    if statut != Presence.Statut.PRESENT and pouvoir_recu is not None:
                        # Aucun courriel ne part encore : c'est à la personne qui
                        # se décommande de prévenir celle qui comptait sur elle.
                        messages.warning(
                            request,
                            f"{pouvoir_recu.mandant} vous avait donné pouvoir : sans vous, "
                            "ce pouvoir ne compte pas dans le quorum. Prévenez cette personne "
                            "pour qu'elle choisisse quelqu'un d'autre.",
                        )
                    return redirect("espace_membre:detail_convocation", pk=reunion.pk)
        else:
            initial = {}
            if pouvoir_donne is not None:
                initial = {
                    "statut": Presence.Statut.REPRESENTE,
                    "mandataire": pouvoir_donne.mandataire_id,
                }
            elif ma_presence is not None:
                initial = {"statut": ma_presence.statut}
            form = ReponseConvocationForm(membre=membre, initial=initial)

    ordre_du_jour = reunion.sujets.order_by("ordre_du_jour", "id")

    # On ne présente que les documents que l'utilisateur a le droit d'ouvrir
    # (pas de lien mort/interdit) — le téléchargement re-contrôle les droits.
    documents = [d for d in reunion.documents.all() if _peut_acceder_document(request.user, d)]
    # La version courante, et non celle que la réunion pointe : un PV corrigé
    # depuis la GED laissait le membre sur celui d'avant.
    compte_rendu = gouvernance_services.compte_rendu_courant(reunion)
    if compte_rendu is not None and not _peut_acceder_document(request.user, compte_rendu):
        compte_rendu = None

    return render(
        request,
        "espace_membre/convocation_detail.html",
        {
            "reunion": reunion,
            "ordre_du_jour": ordre_du_jour,
            "documents": documents,
            "compte_rendu": compte_rendu,
            "ma_presence": ma_presence,
            "pouvoir_donne": pouvoir_donne,
            "pouvoir_recu": pouvoir_recu,
            "form": form,
            "peut_repondre": peut_repondre,
        },
    )


# --- Reçus fiscaux du membre -----------------------------------------------


@login_required
def mes_recus(request):
    """Ancienne page dédiée. Les reçus sont désormais une section de « Fichiers » :
    on garde la route pour les liens et signets déjà distribués."""
    return redirect(reverse("espace_membre:mes_fichiers") + "#t-recus")


@login_required
def telecharger_recu(request, pk):
    """Téléchargement d'un reçu par le membre concerné (anti-IDOR : filtre
    `membre=`). Rend le PDF au premier accès, puis sert le fichier privé."""
    membre = _membre_connecte(request)
    if membre is None:
        raise Http404
    recu = get_object_or_404(RecuFiscal, pk=pk, membre=membre)
    if recu.est_annule:
        messages.error(
            request, f"Le reçu {recu.numero} a été annulé par le bureau : il ne vaut plus."
        )
        return redirect(reverse("espace_membre:mes_fichiers") + "#t-recus")
    try:
        assurer_pdf_recu(recu)
    except RenduPDFIndisponible as exc:
        # Le membre n'a rien à faire d'une erreur 500 — ni du nom des
        # bibliothèques manquantes. Il doit savoir que le document n'a pas pu
        # être produit, que ce n'est pas lui, et à qui s'adresser.
        logger.warning("Rendu du reçu #%s impossible : %s", recu.pk, exc)
        messages.error(
            request,
            "Votre reçu n'a pas pu être produit pour le moment. Réessayez plus "
            "tard ; si cela dure, signalez-le au bureau.",
        )
        return redirect("espace_membre:mes_fichiers")
    extension = PurePosixPath(recu.fichier.name).suffix
    return reponse_fichier_prive(recu.fichier, nom_telechargement=f"recu-{recu.numero}{extension}")
