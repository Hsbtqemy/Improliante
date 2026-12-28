"""Vues du back-office (réservées au bureau).

Les membres publient directement (espace membre) ; le bureau regarde après coup,
et peut retirer une fiche. La logique de transition vit dans le service
partagé `apps.common.moderation` ; ces vues ne font qu'orchestrer et donner
un retour à l'utilisateur.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import PurePosixPath

from django.contrib import messages
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.agenda import services as agenda_services
from apps.agenda.models import Evenement
from apps.budget import graphiques as budget_graphiques
from apps.budget.models import (
    Adhesion,
    Categorie,
    RecuFiscal,
    Saison,
    SoldeTresorerie,
    Transaction,
)
from apps.budget.services import (
    AdhesionAvecRecu,
    RecuDejaEmis,
    RecuNonAnnulable,
    VersementInvalide,
    annuler_recu,
    assurer_pdf_recu,
    bilan_par_categorie,
    classeur_bilan,
    controler_versement,
    donnees_depuis_adhesion,
    emettre_recu,
    pdf_de_recu,
    resume_cotisations,
    supprimer_adhesion,
    tresorerie,
)
from apps.coeur import services as coeur_services
from apps.coeur.models import Membre, ParametresAssociation, Signataire, Utilisateur
from apps.coeur.roles import NOM_GROUPE_BUREAU, bureau_requis
from apps.common.fiches import appliquer_images
from apps.common.fichiers import reponse_fichier_prive
from apps.common.moderation import (
    TransitionModerationInvalide,
    marquer_revu,
    publier,
    refuser,
    valider,
)
from apps.common.pagination import paginer
from apps.common.pdf import RenduPDFIndisponible
from apps.common.requetes import cle_entiere
from apps.documents.models import Document, Dossier, EnvoiBureau
from apps.documents.services import VersionPerimee, marquer_envoi_traite
from apps.facturation.models import Client, Devis, Facture, ModelePiece
from apps.facturation.services import (
    AvoirNonDuplicable,
    DevisDejaFacture,
    FactureDejaValidee,
    FactureNonAvoirable,
    FactureNonPayable,
    ValidationRefusee,
    annuler_facture,
    assurer_pdf_facture,
    creer_avoir,
    devis_deja_facture,
    dupliquer_facture,
    factures_impayees,
    lignes_du_modele,
    marquer_payee,
    modele_depuis_piece,
    numeroter_devis,
    pdf_de_devis,
    pdf_de_facture,
    reste_apres_avoirs,
    resume_facturation,
    transformer_en_facture,
    valider_facture,
)
from apps.gouvernance.models import Reunion
from apps.gouvernance.services import (
    ReponseConvocationImpossible,
    ReunionClose,
    ajouter_bloc_de_recit,
    ajouter_sujet_a_l_ordre_du_jour,
    calcul_quorum,
    compte_rendu_courant,
    contenu_scelle,
    donner_pouvoir,
    enregistrer_compte_rendu,
    enregistrer_resolution,
    figer_les_regles,
    generer_compte_rendu,
    mandataires_en_exces,
    pouvoirs_de_la_reunion,
    preremplir_droit_de_vote,
    regles_applicables,
    resultat_resolution,
    retirer_pouvoir,
    saisir_presence,
    voix_en_trop,
)
from apps.spectacles import services as spectacles_services
from apps.spectacles.models import Spectacle
from apps.vitrine.models import MessageContact
from apps.vitrine.views import apercu_fiche_membre

from .forms import (
    AdhesionForm,
    AnnulationRecuForm,
    BlocCompteRenduForm,
    CategorieForm,
    ClientForm,
    CompteRenduForm,
    ContactPublicFormSet,
    ContactPubliqueForm,
    DevisForm,
    EvenementBureauForm,
    FactureForm,
    FonctionsForm,
    IdentiteAssociationForm,
    InterventionFormSet,
    LigneDevisFormSet,
    LigneDistributionFormSet,
    LigneFactureFormSet,
    LigneModeleFormSet,
    MembreForm,
    MembreRapideForm,
    ModelePieceForm,
    PouvoirForm,
    PresenceForm,
    ProjetBureauForm,
    RecuFiscalForm,
    RelierCompteForm,
    ResolutionForm,
    ReunionForm,
    SaisonForm,
    SignataireForm,
    SignataireParDefautForm,
    SoldeTresorerieForm,
    SujetOrdreDuJourForm,
    TextesSiteForm,
    TransactionForm,
)

Propose = Spectacle.StatutModeration.PROPOSE  # même énum via le mixin Moderation
Publie = Spectacle.StatutModeration.PUBLIE


def appliquer_tri(request, queryset, tris, defaut_order):
    """Trie `queryset` selon `?tri=<clé>` (préfixe « - » = décroissant).

    `tris` est une **whitelist** {clé: [champs ORM]} (jamais de champ arbitraire
    depuis l'URL). Une clé absente/inconnue applique `defaut_order`. Renvoie
    `(queryset trié, tri_courant)`, où `tri_courant` est la clé signée active
    (« nom » / « -nom ») ou "" si tri par défaut — pour l'affichage des en-têtes."""
    demande = request.GET.get("tri", "")
    cle = demande.lstrip("-")
    if cle in tris:
        sens = "-" if demande.startswith("-") else ""
        return queryset.order_by(*[f"{sens}{champ}" for champ in tris[cle]]), demande
    return queryset.order_by(*defaut_order), ""


@bureau_requis
def tableau_de_bord(request):
    """« À faire » : ce qui attend un geste du bureau, et ce qui arrive."""
    fonctions = ParametresAssociation.load()
    contexte = {
        "signaux": [signal for signal in _signaux(fonctions) if signal["nombre"]],
        "envois": EnvoiBureau.objects.filter(traite_le=None)
        .select_related("membre")
        .order_by("date_envoi"),
        "en_attente": _fiches_a_regarder(),
        "en_retard": _en_retard(fonctions),
        "echeances": _prochaines_echeances(fonctions),
        # Les dossiers « transmis au bureau » d'avant l'envoi direct.
        "anciens_dossiers": Dossier.objects.filter(
            visibilite=Dossier.Visibilite.BUREAU, proprietaire__isnull=False
        ).exists(),
    }
    contexte["rien_a_faire"] = not any(
        contexte[cle] for cle in ("signaux", "envois", "en_attente", "en_retard")
    )
    return render(request, "backoffice/tableau_de_bord.html", contexte)


def _signaux(fonctions):
    """Les compteurs de « À faire », chacun menant à son écran.

    Ceux qui sont à zéro ne s'affichent pas : la page dit ce qu'il y a à faire, et
    le rail garde les portes. Ce qui se traite sur la page même (documents reçus,
    publications, retards) n'a pas de compteur. Une fonction en veille se tait.

    Une liste plutôt que des blocs de gabarit : un signal s'ajoute en une ligne, et
    l'ordre, le plus urgent d'abord, se décide ici."""
    signaux = [
        {
            "nombre": MessageContact.objects.filter(traite=False).count(),
            "label": "message(s) reçu(s) par le site",
            "url": reverse("backoffice:messages_contact"),
        },
        {
            "nombre": Adhesion.objects.filter(statut=Adhesion.Statut.EN_ATTENTE).count(),
            "label": "cotisation(s) en attente de paiement",
            "url": reverse("backoffice:liste_adhesions"),
        },
        {
            "nombre": Facture.objects.filter(
                statut=Facture.Statut.BROUILLON, type_piece=Facture.TypePiece.FACTURE
            ).count(),
            "label": "facture(s) en brouillon",
            "url": f"{reverse('backoffice:facturation')}?onglet=factures&statut=brouillon",
        },
        {
            "nombre": Devis.objects.filter(
                statut__in=[Devis.Statut.ENVOYE, Devis.Statut.ACCEPTE]
            ).count(),
            "label": "devis à suivre",
            "url": f"{reverse('backoffice:facturation')}?onglet=devis",
        },
    ]
    if fonctions.module_recus:
        signaux.append(
            {
                # Un constat, pas une injonction : toutes les cotisations ne donnent
                # pas lieu à un reçu. Un reçu annulé attend son remplaçant.
                "nombre": Adhesion.objects.filter(statut=Adhesion.Statut.PAYEE)
                .exclude(
                    pk__in=RecuFiscal.objects.filter(annule_le=None, adhesion__isnull=False).values(
                        "adhesion"
                    )
                )
                .count(),
                "label": "cotisation(s) payée(s) sans reçu fiscal",
                "url": reverse("backoffice:liste_adhesions"),
            }
        )
    return signaux


@bureau_requis
@require_POST
def traiter_envoi(request, pk):
    """« C'est traité » sur un document remis par un membre."""
    envoi = get_object_or_404(EnvoiBureau, pk=pk)
    if marquer_envoi_traite(envoi, par=request.user):
        messages.success(request, f"« {envoi} » est traité. {envoi.membre} le voit de son côté.")
    else:
        messages.info(request, f"« {envoi} » était déjà traité.")
    return redirect("backoffice:tableau_de_bord")


def _en_retard(fonctions, limite=6):
    """Ce qui aurait dû être fait, nommé plutôt que compté.

    Deux sources, dérivables de données déjà là et que personne n'interrogeait :

    - une facture dont l'échéance est passée et qui doit encore quelque chose,
      avoirs déduits (`factures_impayees`). `date_echeance` était
      saisie et imprimée sur le PDF, jamais comparée à la date du jour ;
    - une réunion CONVOQUÉE dont la date est passée : elle s'est tenue mais
      n'a jamais été basculée en « tenue », donc pas de compte-rendu et pas de
      résolutions actées. L'application ne demandait jamais que les réunions
      `date >= maintenant` — celles d'avant tombaient dans un angle mort.
      Seulement si la fonction « Assemblées » est active.
    """
    aujourdhui = timezone.localdate()
    maintenant = timezone.now()
    retards = [
        {
            "genre": "Facture",
            "titre": f"{facture.numero or 'brouillon'} — {facture.client}",
            # L'ancienneté plutôt que la date : la colonne de droite porte
            # déjà l'échéance, et « impayée depuis 45 jours » se juge d'un coup
            # d'œil là où une date demande un calcul.
            "motif": f"impayée depuis {(aujourdhui - facture.date_echeance).days} jours",
            "quand": facture.date_echeance,
            "url": reverse("backoffice:editer_facture", args=[facture.pk]),
        }
        for facture in factures_impayees()
        if facture.date_echeance and facture.date_echeance < aujourdhui
    ][:limite]
    reunions = Reunion.objects.filter(statut=Reunion.Statut.CONVOQUEE, date__lt=maintenant)
    if not fonctions.module_assemblees:
        reunions = reunions.none()
    retards += [
        {
            "genre": "Réunion",
            "titre": reunion.titre,
            "motif": "tenue, mais sans compte-rendu",
            "quand": reunion.date.date(),
            "url": reverse("backoffice:gouvernance_reunion", args=[reunion.pk]),
        }
        for reunion in reunions.order_by("date")[:limite]
    ]
    retards.sort(key=lambda r: r["quand"])
    return retards[:limite]


def _fiches_a_regarder(limite=6):
    """Ce que les membres ont publié ou retouché, spectacles et dates mêlés, le plus
    ancien d'abord. Les fiches « proposées » datent d'avant la publication directe."""
    fiches = []
    for modele, genre, ecran in (
        (Spectacle, "Spectacle", "backoffice:editer_projet"),
        (Evenement, "Date", "backoffice:editer_evenement"),
    ):
        objets = modele.objects.filter(
            Q(statut_moderation=Propose) | Q(modifie_apres_publication=True)
        ).select_related("cree_par__membre")
        fiches += [
            {
                "titre": objet.titre,
                "genre": genre,
                "motif": "à publier"
                if objet.statut_moderation == Propose
                else f"par {objet.cree_par.nom_lisible}"
                if objet.cree_par
                else "retouché",
                "quand": objet.date_modification,
                "url": reverse(ecran, args=[objet.pk]),
            }
            for objet in objets.order_by("date_modification")[:limite]
        ]
    fiches.sort(key=lambda f: f["quand"])
    return fiches[:limite]


def _prochaines_echeances(fonctions, limite=6):
    """Dates publiées à venir, et réunions convoquées si la fonction est active."""
    maintenant = timezone.now()
    echeances = []
    if fonctions.module_assemblees:
        echeances += [
            {"titre": r.titre, "genre": "Réunion", "quand": r.date}
            for r in Reunion.objects.filter(
                statut=Reunion.Statut.CONVOQUEE, date__gte=maintenant
            ).order_by("date")[:limite]
        ]
    echeances += [
        {"titre": e.titre, "genre": "Date", "quand": e.date_debut}
        for e in Evenement.objects.filter(
            statut_moderation=Publie, date_debut__gte=maintenant
        ).order_by("date_debut")[:limite]
    ]
    echeances.sort(key=lambda e: e["quand"])
    return echeances[:limite]


@bureau_requis
def finances(request):
    """Hub Finances : chiffres clés + porte d'entrée vers les sections.

    Agrège la facturation (devis/factures) et le budget (cotisations, reçus,
    bilan) de la **saison courante** (`Saison.objects.first()` — la plus récente
    par date de début). Les écrans spécialisés restent les points de gestion ;
    ce hub ne fait que donner la vue d'ensemble et router."""
    saison = Saison.objects.first()
    contexte = {
        "saison": saison,
        "facturation": resume_facturation(),
        "cotisations": resume_cotisations(saison),
        "bilan": bilan_par_categorie(saison)["totaux"] if saison else None,
        "tresorerie": tresorerie(saison),
    }
    return render(request, "backoffice/finances.html", contexte)


# --- Paramètres & équipe ----------------------------------------------------


def _page_reglages(request, *, form_class, gabarit, vue_retour, formset_class=None):
    """Une des pages de réglages. Toutes éditent le même singleton.

    D'où `update_fields` : chaque écran n'écrit QUE ses propres colonnes. Un
    `save()` complet recopierait l'objet entier, et l'enregistrement d'une page
    écraserait au passage ce qu'une autre vient de changer — invisible et
    difficile à comprendre quand deux personnes du bureau travaillent en même
    temps."""
    params = ParametresAssociation.load()
    form = form_class(request.POST or None, instance=params)
    formset = formset_class(request.POST or None, instance=params) if formset_class else None
    if request.method == "POST" and form.is_valid() and (formset is None or formset.is_valid()):
        objet = form.save(commit=False)
        objet.save(update_fields=list(form_class.Meta.fields))
        if formset is not None:
            formset.save()
        messages.success(request, "Réglages enregistrés.")
        return redirect(vue_retour)
    return render(request, gabarit, {"form": form, "formset": formset})


@bureau_requis
def parametres_identite(request):
    """Identité légale : ce qui s'imprime sur les reçus fiscaux et les factures."""
    return _page_reglages(
        request,
        form_class=IdentiteAssociationForm,
        gabarit="backoffice/parametres_identite.html",
        vue_retour="backoffice:parametres_identite",
    )


@bureau_requis
def parametres_site(request):
    """Textes du site : l'accroche et la présentation publique."""
    return _page_reglages(
        request,
        form_class=TextesSiteForm,
        gabarit="backoffice/parametres_site.html",
        vue_retour="backoffice:parametres_site",
    )


@bureau_requis
def parametres_contact(request):
    """Page Contact : coordonnées publiées et interlocuteurs affichés."""
    return _page_reglages(
        request,
        form_class=ContactPubliqueForm,
        gabarit="backoffice/parametres_contact.html",
        vue_retour="backoffice:parametres_contact",
        formset_class=ContactPublicFormSet,
    )


@bureau_requis
def parametres_fonctions(request):
    """Fonctions affichées ou mises en veille (budget, assemblées, reçus)."""
    return _page_reglages(
        request,
        form_class=FonctionsForm,
        gabarit="backoffice/parametres_fonctions.html",
        vue_retour="backoffice:parametres_fonctions",
    )


def _pieces_signees_par(signataire) -> int:
    """Nombre de pièces qui désignent ce signataire.

    Les clés étrangères portent `related_name="+"` (pas d'accès inverse) : on
    compte explicitement. Sert à interdire la suppression d'un signataire dont
    des documents portent le nom — on le retire du service à la place."""
    return (
        Facture.objects.filter(signataire=signataire).count()
        + Devis.objects.filter(signataire=signataire).count()
        + RecuFiscal.objects.filter(signataire=signataire).count()
    )


@bureau_requis
def parametres_signataires(request):
    """Liste des signataires, création, et choix du signataire par défaut."""
    params = ParametresAssociation.load()
    # Deux formulaires sur l'écran : on ne lie QUE celui qui a été soumis. Lier
    # les deux ferait apparaître « ce champ est obligatoire » sous la création
    # alors que c'est le défaut qu'on enregistrait.
    modifie_defaut = request.method == "POST" and request.POST.get("form_type") == "defaut"
    donnees = None if modifie_defaut else (request.POST or None)
    form = SignataireForm(donnees, request.FILES or None)
    form_defaut = SignataireParDefautForm(request.POST if modifie_defaut else None, instance=params)

    if request.method == "POST":
        if modifie_defaut:
            if form_defaut.is_valid():
                objet = form_defaut.save(commit=False)
                objet.save(update_fields=["signataire_par_defaut"])
                messages.success(request, "Signataire par défaut enregistré.")
                return redirect("backoffice:parametres_signataires")
        elif form.is_valid():
            form.save()
            messages.success(request, "Signataire enregistré.")
            return redirect("backoffice:parametres_signataires")

    signataires = list(Signataire.objects.all())
    for signataire in signataires:
        signataire.nb_pieces = _pieces_signees_par(signataire)
    return render(
        request,
        "backoffice/parametres_signataires.html",
        {
            "form": form,
            "form_defaut": form_defaut,
            "signataires": signataires,
            "defaut": params.signataire_par_defaut,
        },
    )


@bureau_requis
def editer_signataire(request, pk):
    """Édition d'un signataire (dont le remplacement de l'image de signature)."""
    signataire = get_object_or_404(Signataire, pk=pk)
    form = SignataireForm(request.POST or None, request.FILES or None, instance=signataire)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Signataire mis à jour.")
        return redirect("backoffice:parametres_signataires")
    return render(
        request,
        "backoffice/signataire_form.html",
        {
            "form": form,
            "signataire": signataire,
            "nb_pieces": _pieces_signees_par(signataire),
        },
    )


@bureau_requis
@require_POST
def supprimer_signataire(request, pk):
    """Suppression, refusée dès qu'une pièce porte ce signataire.

    Les clés étrangères sont en `SET_NULL` : supprimer effacerait le lien sans
    bruit sur des devis, factures ou reçus déjà établis. Retirer du service
    (`actif = False`) le fait disparaître des choix sans toucher au passé."""
    signataire = get_object_or_404(Signataire, pk=pk)
    nb_pieces = _pieces_signees_par(signataire)
    if nb_pieces:
        messages.error(
            request,
            f"{signataire.nom} figure sur {nb_pieces} document(s) : "
            "retirez-le du service plutôt que de le supprimer.",
        )
    else:
        signataire.delete()
        messages.success(request, "Signataire supprimé.")
    return redirect("backoffice:parametres_signataires")


@bureau_requis
def equipe_bureau(request):
    """Gère l'appartenance au groupe « Bureau » (accès au back-office).

    Ne touche que le groupe : l'accès des comptes techniques (staff /
    superutilisateur) ne dépend pas de lui (cf. apps.coeur.roles.est_bureau)."""
    groupe, _ = Group.objects.get_or_create(name=NOM_GROUPE_BUREAU)
    if request.method == "POST":
        user = Utilisateur.objects.filter(pk=cle_entiere(request.POST.get("utilisateur"))).first()
        if user is None:
            messages.error(request, "Utilisateur introuvable.")
        elif request.POST.get("action") == "ajouter":
            user.groups.add(groupe)
            messages.success(request, f"{user} a désormais accès au bureau.")
        elif request.POST.get("action") == "retirer":
            user.groups.remove(groupe)
            messages.success(request, f"Accès bureau retiré à {user}.")
        return redirect("backoffice:equipe_bureau")

    utilisateurs = Utilisateur.objects.filter(is_active=True).order_by("username")
    membres_bureau = set(groupe.user_set.values_list("pk", flat=True))
    return render(
        request,
        "backoffice/equipe_bureau.html",
        {"utilisateurs": utilisateurs, "membres_bureau": membres_bureau},
    )


# --- Membres (création de comptes par le bureau) ---------------------------


_TRIS_MEMBRES = {"nom": ["nom", "prenom"], "email": ["email"]}


@bureau_requis
def liste_membres(request):
    """Liste des personnes (membres/adhérents) + accès à la création.

    Inclut les personnes sans compte de connexion (adhérents seuls). Triable
    par nom ou e-mail (clic sur l'en-tête, `?tri=`)."""
    membres = Membre.objects.select_related("user")
    membres, tri = appliquer_tri(request, membres, _TRIS_MEMBRES, ["nom", "prenom"])
    page = paginer(request, membres)
    return render(
        request,
        "backoffice/membres_liste.html",
        {"membres": page, "page": page, "tri_courant": tri},
    )


@bureau_requis
@require_POST
def basculer_visibilite_membre(request, pk):
    """Publie/dépublie un membre sur le site public (bascule `visible_sur_site`).

    Le membre le fait aussi depuis « Ma page » (publication directe) ; le bureau
    garde la main ici, pour accompagner ou pour retirer."""
    membre = get_object_or_404(Membre, pk=pk)
    membre.visible_sur_site = not membre.visible_sur_site
    membre.save(update_fields=["visible_sur_site", "date_modification"])
    etat = "visible sur le site" if membre.visible_sur_site else "masqué du site"
    messages.success(request, f"{membre} est désormais {etat}.")
    return redirect("backoffice:liste_membres")


@bureau_requis
@require_POST
def basculer_mise_en_avant_membre(request, pk):
    """Met/retire un membre « à la une » (vedette accordéon de la page asso)."""
    membre = get_object_or_404(Membre, pk=pk)
    membre.mis_en_avant = not membre.mis_en_avant
    membre.save(update_fields=["mis_en_avant", "date_modification"])
    etat = "à la une" if membre.mis_en_avant else "retiré de la une"
    messages.success(request, f"{membre} est désormais {etat}.")
    return redirect("backoffice:liste_membres")


def _lien_activation(request, uidb64, token):
    """URL absolue du lien d'activation (le membre y choisit son mot de passe)."""
    return request.build_absolute_uri(reverse("espace_membre:activer_compte", args=[uidb64, token]))


@bureau_requis
def creer_membre(request):
    """Crée la fiche d'une personne (adhérent/membre).

    L'accès en ligne est optionnel : si le bureau coche « ouvrir un accès », un
    compte est créé et un lien d'activation est produit (la personne y choisit
    son mot de passe — le bureau ne manipule aucun mot de passe)."""
    lien_activation = None
    if request.method == "POST":
        form = MembreForm(request.POST)
        if form.is_valid():
            membre = coeur_services.creer_membre(
                prenom=form.cleaned_data["prenom"],
                nom=form.cleaned_data["nom"],
                email=form.cleaned_data["email"],
                role_public=form.cleaned_data["role_public"],
                telephone=form.cleaned_data["telephone"],
            )
            if form.cleaned_data.get("ouvrir_acces"):
                try:
                    uidb64, token = coeur_services.ouvrir_compte(membre)
                except coeur_services.OuvertureCompteImpossible as exc:
                    messages.error(request, str(exc))
                else:
                    lien_activation = _lien_activation(request, uidb64, token)
            messages.success(request, f"Fiche créée pour {membre}.")
            form = MembreForm()  # formulaire vierge pour un éventuel suivant
    else:
        form = MembreForm()

    return render(
        request,
        "backoffice/membre_form.html",
        {"form": form, "lien_activation": lien_activation},
    )


@bureau_requis
def editer_membre(request, pk):
    """Édite l'identité d'une personne. Si elle a un compte, l'identité est
    recopiée vers le compte (l'identifiant de connexion reste inchangé).

    Écrire ici, c'est **publier** : la fiche porte la version publique de la page
    artiste. Si la personne a un brouillon en attente, sa prochaine publication
    recouvrira ce qu'on écrit maintenant — l'écran le dit, plutôt que de laisser
    la surprise arriver des semaines plus tard.
    """
    membre = get_object_or_404(Membre, pk=pk)
    # Capturé ici, et pas après `is_valid()` : la validation d'un ModelForm POSE
    # déjà les valeurs reçues sur l'instance. Lire plus bas, c'était lire
    # l'après en croyant lire l'avant — et le brouillon ne suivait jamais.
    contenu_avant = dict(membre.contenu_public)
    form = MembreForm(
        request.POST or None,
        instance=membre,
        edition=True,
        email_reserve=coeur_services.email_reserve(membre, request.user),
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        coeur_services.synchroniser_compte(membre, par=request.user)
        coeur_services.aligner_brouillon_apres_saisie(membre, contenu_avant)
        messages.success(request, "Fiche mise à jour.")
        return redirect("backoffice:liste_membres")
    return _page_fiche_membre(request, membre, form)


def _page_fiche_membre(request, membre, form=None, **contexte):
    """La fiche d'une personne et son accès en ligne, commune aux gestes qui y restent."""
    par = request.user
    if form is None:
        form = MembreForm(
            instance=membre,
            edition=True,
            email_reserve=coeur_services.email_reserve(membre, par),
        )
    contexte.setdefault("relier_form", None if membre.a_un_compte else RelierCompteForm(par=par))
    return render(
        request,
        "backoffice/membre_form.html",
        {
            "form": form,
            "membre": membre,
            "brouillon_en_attente": coeur_services.brouillon_en_attente(membre),
            "peut_refaire_lien": coeur_services.peut_refaire_lien(membre, par),
            **contexte,
        },
    )


@bureau_requis
def apercu_page_artiste(request, pk):
    """La page d'une personne telle qu'elle serait si son brouillon était publié.

    Le bureau accompagne les pages : il relit un brouillon avant d'en parler à
    son autrice, et il doit pouvoir le faire sans se connecter à sa place.

    Deuxième porte du même aperçu, et elle ne se ferme pas comme l'autre :
    l'espace membre n'a pas d'identifiant d'URL — la propriété est acquise par
    construction —, celle-ci en a un et s'en remet au rôle. C'est la décision du
    13 septembre : le bureau d'une association de cette taille est indivisible.
    """
    membre = get_object_or_404(Membre, pk=pk)
    return apercu_fiche_membre(
        request,
        membre,
        retour=reverse("backoffice:editer_membre", args=[membre.pk]),
        titulaire=membre,
    )


@bureau_requis
@require_POST
def ouvrir_acces_membre(request, pk):
    """Ouvre un accès en ligne pour une personne sans compte : crée le compte et
    produit le lien d'activation à lui transmettre."""
    membre = get_object_or_404(Membre, pk=pk)
    lien_activation = None
    try:
        uidb64, token = coeur_services.ouvrir_compte(membre)
    except coeur_services.OuvertureCompteImpossible as exc:
        messages.error(request, str(exc))
    else:
        lien_activation = _lien_activation(request, uidb64, token)
        messages.success(
            request,
            f"Accès ouvert pour {membre}. Transmettez-lui le lien d'activation ci-dessous.",
        )
    return _page_fiche_membre(request, membre, lien_activation=lien_activation)


@bureau_requis
@require_POST
def refaire_lien_membre(request, pk):
    """Refait le lien d'activation d'une personne qui n'a pas encore activé son compte."""
    membre = get_object_or_404(Membre.objects.select_related("user"), pk=pk)
    try:
        uidb64, token = coeur_services.refaire_lien_activation(membre, par=request.user)
    except coeur_services.NouveauLienImpossible as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:editer_membre", pk=membre.pk)
    return _page_fiche_membre(
        request,
        membre,
        lien_activation=_lien_activation(request, uidb64, token),
        lien_refait=True,
    )


@bureau_requis
@require_POST
def relier_compte_membre(request, pk):
    """Relie la fiche d'une personne au compte de connexion qu'elle a déjà."""
    membre = get_object_or_404(Membre, pk=pk)
    form = RelierCompteForm(request.POST, par=request.user)
    if not form.is_valid():
        return _page_fiche_membre(request, membre, relier_form=form)
    compte = form.cleaned_data["compte"]
    try:
        coeur_services.relier_compte(membre, compte, par=request.user)
    except coeur_services.LiaisonCompteImpossible as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Fiche de {membre} reliée au compte « {compte.username} ».")
    return redirect("backoffice:editer_membre", pk=membre.pk)


@bureau_requis
def file_moderation(request):
    """« Publications à regarder » : ce que les membres viennent de publier ou de
    retoucher (`modifie_apres_publication`), et les fiches encore « proposées »
    d'avant la publication directe."""
    projets = Spectacle.objects.filter(statut_moderation=Propose).order_by("date_modification")
    evenements = (
        Evenement.objects.filter(statut_moderation=Propose)
        .select_related("cree_par__membre")
        .order_by("date_debut")
    )
    projets_a_revoir = Spectacle.objects.filter(modifie_apres_publication=True).order_by(
        "-date_modification"
    )
    evenements_a_revoir = (
        Evenement.objects.filter(modifie_apres_publication=True)
        .select_related("cree_par__membre")
        .order_by("-date_modification")
    )
    return render(
        request,
        "backoffice/file_moderation.html",
        {
            "projets": projets,
            "evenements": evenements,
            "projets_a_revoir": projets_a_revoir,
            "evenements_a_revoir": evenements_a_revoir,
            "visibilites": Evenement.Visibilite.choices,
        },
    )


@bureau_requis
@require_POST
def moderer_projet(request, pk):
    """Publie un projet proposé, ou retire un projet du site."""
    projet = get_object_or_404(Spectacle, pk=pk)
    _appliquer_decision(request, projet, libelle="Spectacle")
    return redirect("backoffice:file_moderation")


@bureau_requis
@require_POST
def moderer_evenement(request, pk):
    """Publie une date proposée (en fixant sa visibilité), ou la retire du site."""
    evenement = get_object_or_404(Evenement, pk=pk)
    if request.POST.get("action") == "valider":
        visibilite = request.POST.get("visibilite", "")
        if visibilite not in Evenement.Visibilite.values:
            messages.error(request, "Visibilité invalide : validation annulée.")
            return redirect("backoffice:file_moderation")
        # Le bureau fixe la visibilité au moment de la validation (cf. modèle).
        evenement.visibilite = visibilite
    _appliquer_decision(request, evenement, libelle="Date")
    return redirect("backoffice:file_moderation")


@bureau_requis
@require_POST
def marquer_projet_revu(request, pk):
    """Le bureau acquitte une modification post-publication d'un projet."""
    projet = get_object_or_404(Spectacle, pk=pk)
    marquer_revu(projet, par=request.user)
    messages.success(request, f"Spectacle « {projet} » : vu.")
    return redirect("backoffice:file_moderation")


@bureau_requis
@require_POST
def marquer_evenement_revu(request, pk):
    """Le bureau acquitte une modification post-publication d'un événement."""
    evenement = get_object_or_404(Evenement, pk=pk)
    marquer_revu(evenement, par=request.user)
    messages.success(request, f"Date « {evenement} » : vue.")
    return redirect("backoffice:file_moderation")


def _appliquer_decision(request, fiche, *, libelle: str) -> None:
    """Applique « valider » ou « refuser » selon le champ POST `action`."""
    action = request.POST.get("action")
    try:
        if action == "valider":
            valider(fiche, par=request.user)
            messages.success(request, f"{libelle} « {fiche} » : en ligne.")
        elif action == "refuser":
            refuser(fiche, par=request.user, motif=request.POST.get("motif", ""))
            messages.success(request, f"{libelle} « {fiche} » : hors ligne.")
        else:
            messages.error(request, "Action inconnue.")
    except TransitionModerationInvalide as exc:
        messages.error(request, str(exc))
    except ValueError as exc:
        messages.error(request, str(exc))


# --- Programmation : événements & projets (gestion directe par le bureau) ----
# Le bureau crée directement (publication immédiate possible), édite n'importe
# quelle fiche (tous statuts, sans filtre de propriété) et gère intervenants /
# distribution. Complète la modération (validation/refus des propositions membres).


def _editer_fiche_programmation(
    request,
    *,
    fiche,
    form_cls,
    formset_cls,
    service,
    gabarit,
    url_edit,
    renumeroter=False,
    spectacle_retour=None,
    contexte=None,
):
    """Création/édition bureau d'une fiche à modération (événement ou projet).

    En-tête (form) + images (`appliquer_images`) + intervenants/distribution
    (formset inline). Publication pilotée par le bouton : « publier » →
    `publier(...)` ; « brouillon » → statut brouillon ; en édition sans bouton,
    on conserve le statut courant. `spectacle_retour` : la date a été ouverte
    depuis ce spectacle, on y revient après l'enregistrement."""
    form = form_cls(request.POST or None, request.FILES or None, instance=fiche)
    formset = formset_cls(request.POST or None, instance=fiche, prefix="lignes")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            objet = form.save(commit=False)
            if fiche.pk is None:
                objet.cree_par = request.user
            action = request.POST.get("action")
            if action == "publier":
                publier(objet, par=request.user)
            elif action == "brouillon":
                objet.statut_moderation = objet.StatutModeration.BROUILLON
            objet.save()
            form.save_m2m()
            formset.instance = objet
            formset.save()
            if renumeroter:
                _renumeroter_lignes(formset)
            appliquer_images(objet, form, request, service)
        if spectacle_retour is not None:
            messages.success(request, "Date enregistrée.")
            return redirect("backoffice:editer_projet", pk=spectacle_retour.pk)
        messages.success(request, "Fiche enregistrée.")
        return redirect(url_edit, pk=objet.pk)
    return render(
        request,
        gabarit,
        {
            "form": form,
            "formset": formset,
            "fiche": fiche if fiche.pk else None,
            "spectacle_retour": spectacle_retour,
            **(contexte or {}),
        },
    )


def _spectacle_d_origine(request):
    """Le spectacle depuis lequel la date est ouverte (`?spectacle=<pk>`), ou `None`."""
    return Spectacle.objects.filter(pk=cle_entiere(request.GET.get("spectacle"))).first()


_TRIS_EVENEMENTS = {"titre": ["titre"], "date": ["date_debut"]}


@bureau_requis
def liste_evenements(request):
    """Tous les événements (tous statuts), filtrables et triables."""
    evenements = Evenement.objects.select_related("spectacle", "lieu")
    statut = request.GET.get("statut_moderation")
    if statut in Evenement.StatutModeration.values:
        evenements = evenements.filter(statut_moderation=statut)
    else:
        statut = ""
    visibilite = request.GET.get("visibilite")
    if visibilite in Evenement.Visibilite.values:
        evenements = evenements.filter(visibilite=visibilite)
    else:
        visibilite = ""
    evenements, tri = appliquer_tri(request, evenements, _TRIS_EVENEMENTS, ["-date_debut"])
    page = paginer(request, evenements)
    return render(
        request,
        "backoffice/evenements_liste.html",
        {
            "evenements": page,
            "page": page,
            "tri_courant": tri,
            "statuts": Evenement.StatutModeration.choices,
            "statut_courant": statut,
            "visibilites": Evenement.Visibilite.choices,
            "visibilite_courant": visibilite,
        },
    )


@bureau_requis
def creer_evenement(request):
    """Nouvelle date ; ouverte depuis un spectacle, elle lui est déjà reliée."""
    spectacle = _spectacle_d_origine(request)
    return _editer_fiche_programmation(
        request,
        fiche=Evenement(spectacle=spectacle, titre=spectacle.titre if spectacle else ""),
        form_cls=EvenementBureauForm,
        formset_cls=InterventionFormSet,
        service=agenda_services,
        gabarit="backoffice/evenement_form.html",
        url_edit="backoffice:editer_evenement",
        spectacle_retour=spectacle,
    )


@bureau_requis
def editer_evenement(request, pk):
    return _editer_fiche_programmation(
        request,
        fiche=get_object_or_404(Evenement, pk=pk),
        form_cls=EvenementBureauForm,
        formset_cls=InterventionFormSet,
        service=agenda_services,
        gabarit="backoffice/evenement_form.html",
        url_edit="backoffice:editer_evenement",
        spectacle_retour=_spectacle_d_origine(request),
    )


@bureau_requis
@require_POST
def supprimer_evenement(request, pk):
    evenement = get_object_or_404(Evenement, pk=pk)
    evenement.delete()
    messages.success(request, "Date supprimée.")
    spectacle = _spectacle_d_origine(request)
    if spectacle is not None:
        return redirect("backoffice:editer_projet", pk=spectacle.pk)
    return redirect("backoffice:liste_evenements")


_TRIS_PROJETS = {"titre": ["titre"]}


@bureau_requis
def liste_projets(request):
    """Tous les projets/spectacles (tous statuts), filtrables et triables."""
    projets = Spectacle.objects.all()
    statut = request.GET.get("statut_moderation")
    if statut in Spectacle.StatutModeration.values:
        projets = projets.filter(statut_moderation=statut)
    else:
        statut = ""
    statut_projet = request.GET.get("statut_projet")
    if statut_projet in Spectacle.StatutProjet.values:
        projets = projets.filter(statut_projet=statut_projet)
    else:
        statut_projet = ""
    portage = request.GET.get("type_portage")
    if portage in Spectacle.TypePortage.values:
        projets = projets.filter(type_portage=portage)
    else:
        portage = ""
    projets, tri = appliquer_tri(request, projets, _TRIS_PROJETS, ["titre"])
    page = paginer(request, projets)
    return render(
        request,
        "backoffice/projets_liste.html",
        {
            "projets": page,
            "page": page,
            "tri_courant": tri,
            "statuts": Spectacle.StatutModeration.choices,
            "statut_courant": statut,
            "statuts_projet": Spectacle.StatutProjet.choices,
            "statut_projet_courant": statut_projet,
            "portages": Spectacle.TypePortage.choices,
            "portage_courant": portage,
        },
    )


@bureau_requis
def creer_projet(request):
    return _editer_fiche_programmation(
        request,
        fiche=Spectacle(),
        form_cls=ProjetBureauForm,
        formset_cls=LigneDistributionFormSet,
        service=spectacles_services,
        gabarit="backoffice/projet_form.html",
        url_edit="backoffice:editer_projet",
        renumeroter=True,
    )


@bureau_requis
def editer_projet(request, pk):
    projet = get_object_or_404(Spectacle, pk=pk)
    return _editer_fiche_programmation(
        request,
        fiche=projet,
        form_cls=ProjetBureauForm,
        formset_cls=LigneDistributionFormSet,
        service=spectacles_services,
        gabarit="backoffice/projet_form.html",
        url_edit="backoffice:editer_projet",
        renumeroter=True,
        contexte=agenda_services.dates_par_periode(projet.representations.select_related("lieu")),
    )


@bureau_requis
@require_POST
def supprimer_projet(request, pk):
    projet = get_object_or_404(Spectacle, pk=pk)
    projet.delete()
    messages.success(request, "Spectacle supprimé.")
    return redirect("backoffice:liste_projets")


logger = logging.getLogger(__name__)


def _pdf_indisponible(request, exc, vue, **kwargs):
    """Le moteur PDF manque : le dire et revenir, plutôt qu'une erreur 500.

    WeasyPrint a besoin de bibliothèques natives (Pango, Cairo), installées sur
    le VPS mais absentes d'un poste Windows. La vue du PV traitait déjà ce cas ;
    factures, devis et reçus tombaient en 500, sans rien apprendre à qui
    demandait le document.

    Le détail technique part dans les journaux, pas à l'écran : « installez
    GTK/Pango » ne veut rien dire pour un trésorier, et expose la tuyauterie."""
    logger.warning("Rendu PDF impossible (%s) : %s", request.path, exc)
    messages.error(
        request,
        "Le document n'a pas pu être produit : le moteur PDF est indisponible sur "
        "cette machine. Le détail figure dans les journaux du serveur.",
    )
    return redirect(vue, **kwargs)


# --- Reçus fiscaux ----------------------------------------------------------


@bureau_requis
def liste_recus(request):
    """Registre des reçus fiscaux émis (dons + cotisations).

    L'émission depuis une adhésion se fait désormais depuis l'écran Adhésions
    (bouton « Émettre un reçu ») ; ici, on saisit un reçu manuel (don) et on
    consulte/télécharge tous les reçus."""
    recus = RecuFiscal.objects.select_related("membre").all()
    page = paginer(request, recus)
    return render(request, "backoffice/recus_liste.html", {"recus": page, "page": page})


@bureau_requis
def creer_recu(request):
    """Émet un reçu fiscal, éventuellement pré-rempli depuis une adhésion.

    Une seule voie pour les deux cas (saisie manuelle et depuis un
    enregistrement) : le formulaire est simplement pré-rempli quand une
    adhésion source est fournie (`?adhesion=<pk>`)."""
    adhesion_pk = cle_entiere(request.POST.get("adhesion") or request.GET.get("adhesion"))
    # Paramètre non numérique → aucune adhésion source (évite un 500 sur ?adhesion=abc).
    adhesion = get_object_or_404(Adhesion, pk=adhesion_pk) if adhesion_pk else None

    if request.method == "POST":
        form = RecuFiscalForm(request.POST)
        if form.is_valid():
            # Avant l'aperçu comme avant l'émission : on ne montre pas un Cerfa
            # que le service refusera. Lui seul relit l'adhésion sous verrou.
            try:
                controler_versement(
                    montant=form.cleaned_data["montant"],
                    date_versement=form.cleaned_data["date_versement"],
                    adhesion=adhesion,
                )
            except VersementInvalide as exc:
                form.add_error(None, str(exc))
        if form.is_valid():
            if request.POST.get("action") == "previsualiser":
                # Reçu transitoire (non enregistré, sans numéro) pour contrôle.
                recu = RecuFiscal(**form.cleaned_data, date_emission=timezone.localdate())
                try:
                    octets = pdf_de_recu(recu, apercu=True)
                except RenduPDFIndisponible as exc:
                    # On revient au formulaire plutôt que de rediriger : la
                    # saisie en cours ne doit pas être perdue pour autant.
                    logger.warning("Rendu PDF impossible (aperçu de reçu) : %s", exc)
                    messages.error(
                        request,
                        "L'aperçu n'a pas pu être produit : le moteur PDF est "
                        "indisponible sur cette machine. Votre saisie est conservée.",
                    )
                    return render(
                        request,
                        "backoffice/recu_form.html",
                        {"form": form, "adhesion": adhesion},
                    )
                reponse = HttpResponse(octets, content_type="application/pdf")
                reponse["Content-Disposition"] = 'inline; filename="apercu-recu.pdf"'
                return reponse
            # Garde-fou légal (un versement = un seul reçu Cerfa) : porté par le
            # service, qui relit l'adhésion sous verrou — ici, un double clic
            # passait entre deux contrôles.
            try:
                recu = emettre_recu(
                    **form.cleaned_data,
                    membre=adhesion.membre if adhesion else None,
                    adhesion=adhesion,
                    emis_par=request.user,
                )
            except RecuDejaEmis as exc:
                messages.error(request, str(exc))
                return redirect("backoffice:liste_recus")
            except VersementInvalide as exc:
                # L'adhésion a changé entre le contrôle ci-dessus et l'émission.
                form.add_error(None, str(exc))
                return render(
                    request, "backoffice/recu_form.html", {"form": form, "adhesion": adhesion}
                )
            messages.success(request, f"Reçu fiscal {recu.numero} émis.")
            return redirect("backoffice:liste_recus")
    else:
        initial = donnees_depuis_adhesion(adhesion) if adhesion else None
        form = RecuFiscalForm(initial=initial)

    return render(request, "backoffice/recu_form.html", {"form": form, "adhesion": adhesion})


@bureau_requis
def annuler_recu_vue(request, pk):
    """Annulation d'un reçu, en deux temps : le motif est demandé, et le geste
    ne se défait pas. Le reçu reste au registre avec son numéro."""
    recu = get_object_or_404(RecuFiscal, pk=pk)
    if recu.est_annule:
        messages.info(request, f"Le reçu {recu.numero} est déjà annulé : rien n'a changé.")
        return redirect("backoffice:liste_recus")
    form = AnnulationRecuForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            annuler_recu(recu, par=request.user, motif=form.cleaned_data["motif"])
        except RecuNonAnnulable as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Reçu {recu.numero} annulé. Il reste au registre ; prévenez "
                f"{recu.donateur_nom} de ne plus l'utiliser.",
            )
        return redirect("backoffice:liste_recus")
    return render(request, "backoffice/recu_annuler.html", {"form": form, "recu": recu})


@bureau_requis
def telecharger_recu(request, pk):
    """Téléchargement d'un reçu pour le bureau (rend le PDF au besoin)."""
    recu = get_object_or_404(RecuFiscal, pk=pk)
    try:
        return servir_recu(recu)
    except RenduPDFIndisponible as exc:
        return _pdf_indisponible(request, exc, "backoffice:liste_recus")


def servir_recu(recu: RecuFiscal):
    """Garantit le PDF (rendu à la demande + archive) puis le sert depuis le privé.

    L'appelant attrape `RenduPDFIndisponible` : cette fonction ne sait pas où
    revenir. L'espace membre a sa propre vue, filtrée par membre (anti-IDOR)."""
    assurer_pdf_recu(recu)
    # Le PDF archivé ne se réécrit pas : c'est son nom qui dit qu'il est annulé.
    etat = "-ANNULE" if recu.est_annule else ""
    nom = f"recu-{recu.numero}{etat}{PurePosixPath(recu.fichier.name).suffix}"
    return reponse_fichier_prive(recu.fichier, nom_telechargement=nom)


# --- Facturation ------------------------------------------------------------


_ONGLETS_PIECES = ("tous", "devis", "factures", "avoirs")


def _pieces(onglet, statut):
    """Devis, factures et avoirs en une seule liste : brouillons d'abord, puis du
    plus récent au plus ancien.

    Fusion en Python plutôt qu'en SQL : deux tables aux statuts différents, et
    quelques dizaines de pièces par an."""
    pieces = []
    if onglet in ("tous", "devis"):
        pieces += Devis.objects.select_related("client").prefetch_related("lignes")
    if onglet != "devis":
        factures = Facture.objects.select_related("client").prefetch_related("lignes")
        if onglet != "tous":
            avoir = onglet == "avoirs"
            factures = factures.filter(
                type_piece=Facture.TypePiece.AVOIR if avoir else Facture.TypePiece.FACTURE
            )
        pieces += factures
    if statut:
        pieces = [piece for piece in pieces if piece.statut == statut]
    pieces.sort(
        key=lambda piece: (
            piece.statut == "brouillon",
            piece.date or timezone.localdate(piece.date_creation),
            piece.pk,
        ),
        reverse=True,
    )
    return pieces


@bureau_requis
def facturation(request):
    """« Factures et devis » : toutes les pièces au même endroit, filtrables par
    type (`?onglet=`) et par statut. Écran de lecture : chaque pièce s'ouvre sur sa
    propre page."""
    onglet = request.GET.get("onglet")
    if onglet not in _ONGLETS_PIECES:
        onglet = "tous"
    statuts = {}
    if onglet in ("tous", "devis"):
        statuts |= dict(Devis.Statut.choices)
    if onglet != "devis":
        statuts |= dict(Facture.Statut.choices)
    statut = request.GET.get("statut")
    if statut not in statuts:
        statut = ""
    page = paginer(request, _pieces(onglet, statut))
    return render(
        request,
        "backoffice/facturation.html",
        {
            "onglet": onglet,
            "objets": page,
            "page": page,
            "statuts": statuts.items(),
            "statut_courant": statut,
        },
    )


# --- Modèles de devis et de factures ----------------------------------------


@bureau_requis
def liste_modeles(request):
    """Les modèles, chacun utilisable en facture ou en devis."""
    modeles = ModelePiece.objects.prefetch_related("lignes")
    return render(request, "backoffice/modeles.html", {"modeles": modeles})


@bureau_requis
def creer_modele(request):
    return _editer_modele(request, modele=ModelePiece())


@bureau_requis
def editer_modele(request, pk):
    return _editer_modele(request, modele=get_object_or_404(ModelePiece, pk=pk))


def _editer_modele(request, *, modele: ModelePiece):
    form = ModelePieceForm(request.POST or None, instance=modele)
    formset = LigneModeleFormSet(request.POST or None, instance=modele, prefix="lignes")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            formset.instance = form.save()
            formset.save()
            _renumeroter_lignes(formset)
        messages.success(request, "Modèle enregistré.")
        return redirect("backoffice:liste_modeles")
    return render(
        request,
        "backoffice/modele_form.html",
        {"form": form, "formset": formset, "modele": modele if modele.pk else None},
    )


@bureau_requis
@require_POST
def supprimer_modele(request, pk):
    """Les pièces faites à partir du modèle n'y sont pas liées : rien d'autre ne bouge."""
    modele = get_object_or_404(ModelePiece, pk=pk)
    modele.delete()
    messages.success(request, f"Modèle « {modele} » supprimé.")
    return redirect("backoffice:liste_modeles")


@bureau_requis
@require_POST
def garder_en_modele(request, genre, pk):
    """« Enregistrer comme modèle », depuis une facture ou un devis."""
    piece = get_object_or_404(Devis if genre == "devis" else Facture, pk=pk)
    if isinstance(piece, Facture) and piece.type_piece == Facture.TypePiece.AVOIR:
        raise Http404  # montants inversés : rien à réutiliser
    modele = modele_depuis_piece(piece)
    messages.success(request, "Modèle créé. Donnez-lui un nom parlant.")
    return redirect("backoffice:editer_modele", pk=modele.pk)


def _modele_demande(request) -> ModelePiece | None:
    """Le modèle désigné par `?modele=` (absent ou illisible : aucun)."""
    return ModelePiece.objects.filter(pk=cle_entiere(request.GET.get("modele"))).first()


def _formset_prerempli(formset_cls, piece, modele):
    """Formset d'une pièce, ses lignes reprises du modèle s'il y en a un."""
    lignes = lignes_du_modele(modele) if modele else []
    formset = formset_cls(instance=piece, prefix="lignes", initial=lignes)
    if lignes:
        formset.extra = len(lignes)
    return formset


@bureau_requis
def liste_factures(request):
    """Redirection vers l'onglet Factures de l'écran unifié (compat. anciens liens)."""
    params = request.GET.urlencode()
    cible = f"{reverse('backoffice:facturation')}?onglet=factures"
    return redirect(f"{cible}&{params}" if params else cible)


@bureau_requis
def creer_facture(request):
    """Crée une facture (brouillon) avec ses lignes."""
    return _editer_facture(request, facture=Facture(), modele=_modele_demande(request))


@bureau_requis
def editer_facture(request, pk):
    """Édite une facture. Une facture validée n'est plus modifiable (document
    légal) : elle est présentée en lecture seule avec le lien de téléchargement."""
    facture = get_object_or_404(Facture, pk=pk)
    if facture.statut != Facture.Statut.BROUILLON:
        attend_paiement = (
            facture.statut == Facture.Statut.VALIDEE
            and facture.type_piece == Facture.TypePiece.FACTURE
        )
        reste_du = reste_apres_avoirs(facture) if attend_paiement else None
        return render(
            request,
            "backoffice/facture_detail.html",
            {"facture": facture, "reste_du": reste_du},
        )
    return _editer_facture(request, facture=facture)


CLIENT_NOUVEAU = "__nouveau__"  # valeur du <select> pour « créer un client »


def _client_depuis_post(post):
    """Résout le client d'un devis/facture, avec création inline optionnelle.

    Si le <select> vaut « __nouveau__ », crée le client à partir des champs
    préfixés `nouveau_client-…` et renvoie un POST pointant vers lui. À appeler
    DANS une transaction : le client créé est annulé si la suite est invalide
    (pas de client orphelin). Renvoie (post, client_form, ok)."""
    if post.get("client") != CLIENT_NOUVEAU:
        return post, ClientForm(prefix="nouveau_client"), True
    client_form = ClientForm(post, prefix="nouveau_client")
    if not client_form.is_valid():
        return post, client_form, False
    nouveau = client_form.save()
    post = post.copy()
    post["client"] = str(nouveau.pk)
    return post, client_form, True


def _renumeroter_lignes(formset):
    """Attribue `ordre` selon la position d'affichage des lignes.

    « Ordre » n'est plus une colonne saisie à la main : les lignes conservent
    simplement l'ordre dans lequel elles apparaissent (position dans le formset),
    les lignes supprimées étant exclues. À appeler après `formset.save()`."""
    ordre = 0
    for form in formset.forms:
        if form.instance.pk and form not in formset.deleted_forms:
            if form.instance.ordre != ordre:
                form.instance.ordre = ordre
                form.instance.save(update_fields=["ordre"])
            ordre += 1


def _editer_facture(request, *, facture: Facture, modele: ModelePiece | None = None):
    """En-tête + lignes (formset) d'une facture brouillon."""
    client_form = ClientForm(prefix="nouveau_client")
    client_nouveau = False
    if request.method == "POST":
        client_nouveau = request.POST.get("client") == CLIENT_NOUVEAU
        with transaction.atomic():
            if facture.pk:
                # Relue sous verrou, comme à la validation : `form.save()` réécrit
                # TOUTE l'instance lue à l'ouverture de la page. Validée entre-temps,
                # la facture repasserait « brouillon », son numéro effacé.
                facture = Facture.objects.select_for_update().get(pk=facture.pk)
                if facture.statut != Facture.Statut.BROUILLON:
                    messages.error(
                        request,
                        f"La facture {facture} a été finalisée entre-temps : "
                        "vos modifications n'ont pas été enregistrées.",
                    )
                    return redirect("backoffice:editer_facture", pk=facture.pk)
            post, client_form, client_ok = _client_depuis_post(request.POST)
            form = FactureForm(post, instance=facture)
            formset = LigneFactureFormSet(post, instance=facture, prefix="lignes")
            if client_ok and form.is_valid() and formset.is_valid():
                facture = form.save()
                formset.instance = facture
                formset.save()
                _renumeroter_lignes(formset)
                messages.success(request, "Facture enregistrée.")
                return redirect("backoffice:editer_facture", pk=facture.pk)
            transaction.set_rollback(True)  # annule un client éventuellement créé
    else:
        initial = {"objet": modele.objet, "mentions_legales": modele.mentions} if modele else None
        form = FactureForm(instance=facture, initial=initial)
        formset = _formset_prerempli(LigneFactureFormSet, facture, modele)
    return render(
        request,
        "backoffice/facture_form.html",
        {
            "form": form,
            "formset": formset,
            "client_form": client_form,
            "client_nouveau": client_nouveau,
            "facture": facture if facture.pk else None,
            "modeles": [] if facture.pk else ModelePiece.objects.all(),
        },
    )


@bureau_requis
def valider_facture_vue(request, pk):
    """Émission d'une facture, en deux temps.

    GET récapitule ce qui est ENREGISTRÉ — client, lignes, totaux. L'édition et
    la validation étant deux formulaires distincts, on pouvait sinon valider une
    version qu'on n'avait pas sous les yeux : celle d'avant la dernière saisie.
    POST émet la pièce.

    Les refus (sans ligne, avoir excessif) viennent du service, pour que l'admin
    les applique aussi. Une pièce déjà émise n'est pas une erreur : c'est le
    second clic d'un double clic, et le numéro du premier tient — on le dit sans
    alarmer.
    """
    facture = get_object_or_404(Facture, pk=pk)
    if request.method == "POST":
        try:
            valider_facture(facture)
            messages.success(request, f"Facture finalisée sous le numéro {facture.numero}.")
        except FactureDejaValidee:
            messages.info(request, f"La facture {facture} était déjà finalisée : rien n'a changé.")
        except ValidationRefusee as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:editer_facture", pk=facture.pk)

    if facture.statut != Facture.Statut.BROUILLON:
        return redirect("backoffice:editer_facture", pk=facture.pk)
    return render(request, "backoffice/facture_valider.html", {"facture": facture})


@bureau_requis
def telecharger_facture(request, pk):
    """Sert le PDF d'une facture validée (figé à l'émission, sinon rendu ici)."""
    facture = get_object_or_404(Facture, pk=pk)
    if facture.statut == Facture.Statut.BROUILLON:
        raise Http404  # pas de PDF légal pour un brouillon
    try:
        assurer_pdf_facture(facture)
    except RenduPDFIndisponible as exc:
        return _pdf_indisponible(request, exc, "backoffice:editer_facture", pk=facture.pk)
    return reponse_fichier_prive(
        facture.fichier, nom_telechargement=f"facture-{facture.numero}.pdf"
    )


@bureau_requis
def previsualiser_facture(request, pk):
    """Aperçu PDF d'une facture. Brouillon : rendu à la volée, filigrané
    « brouillon », sans consommer de numéro. Pièce émise : le PDF ARCHIVÉ, celui
    qu'on télécharge — un nouveau rendu reprendrait les données du jour."""
    facture = get_object_or_404(Facture, pk=pk)
    try:
        if facture.statut != Facture.Statut.BROUILLON:
            assurer_pdf_facture(facture)
            return reponse_fichier_prive(
                facture.fichier, nom_telechargement=f"facture-{facture.numero}.pdf", inline=True
            )
        octets = pdf_de_facture(facture, apercu=True)
    except RenduPDFIndisponible as exc:
        return _pdf_indisponible(request, exc, "backoffice:editer_facture", pk=facture.pk)
    reponse = HttpResponse(octets, content_type="application/pdf")
    reponse["Content-Disposition"] = 'inline; filename="apercu-facture.pdf"'
    return reponse


@bureau_requis
@require_POST
def marquer_payee_vue(request, pk):
    """Le bureau constate le paiement d'une facture validée."""
    facture = get_object_or_404(Facture, pk=pk)
    try:
        change = marquer_payee(facture)
    except FactureNonPayable as exc:
        messages.error(request, str(exc))
    else:
        if change:
            messages.success(request, f"Facture {facture.numero} marquée payée.")
        else:
            messages.info(request, f"La facture {facture.numero} était déjà marquée payée.")
    return redirect("backoffice:editer_facture", pk=facture.pk)


@bureau_requis
@require_POST
def creer_avoir_vue(request, pk):
    """Crée un avoir (brouillon) sur une facture validée, à corriger puis
    valider comme une pièce à part entière (numéro de série « A… »)."""
    facture = get_object_or_404(Facture, pk=pk)
    try:
        avoir = creer_avoir(facture)
    except FactureNonAvoirable as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:editer_facture", pk=facture.pk)
    messages.success(request, "Avoir créé en brouillon. Ajustez les lignes, puis finalisez-le.")
    return redirect("backoffice:editer_facture", pk=avoir.pk)


@bureau_requis
def annuler_facture_vue(request, pk):
    """Annulation d'une facture finalisée. GET explique, POST émet l'avoir."""
    facture = get_object_or_404(Facture, pk=pk)
    if request.method == "POST":
        try:
            avoir = annuler_facture(facture)
        except (FactureNonAvoirable, ValidationRefusee) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request, f"Facture {facture.numero} annulée par l'avoir {avoir.numero}."
            )
        return redirect("backoffice:editer_facture", pk=facture.pk)
    if not facture.numero or facture.type_piece == Facture.TypePiece.AVOIR:
        return redirect("backoffice:editer_facture", pk=facture.pk)
    return render(request, "backoffice/facture_annuler.html", {"facture": facture})


@bureau_requis
@require_POST
def dupliquer_facture_vue(request, pk):
    """Recopie une facture en brouillon, prêt à être ajusté.

    L'écran d'un avoir n'offre pas le bouton ; l'adresse reste tapable, d'où le
    refus ici aussi — le service est seul juge."""
    facture = get_object_or_404(Facture, pk=pk)
    try:
        copie = dupliquer_facture(facture)
    except AvoirNonDuplicable as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:editer_facture", pk=facture.pk)
    messages.success(
        request,
        "Copie créée en brouillon. Ajustez-la, puis finalisez-la.",
    )
    return redirect("backoffice:editer_facture", pk=copie.pk)


@bureau_requis
def liste_clients(request):
    """Liste des clients + création."""
    if request.method == "POST":
        form = ClientForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Client enregistré.")
            return redirect("backoffice:liste_clients")
    else:
        form = ClientForm()
    return render(
        request,
        "backoffice/clients.html",
        {"form": form, "clients": Client.objects.all()},
    )


# --- Devis ------------------------------------------------------------------

# Statut -> action de changement de statut autorisée depuis le back-office.
_ACTIONS_STATUT_DEVIS = {
    "envoyer": Devis.Statut.ENVOYE,
    "accepter": Devis.Statut.ACCEPTE,
    "refuser": Devis.Statut.REFUSE,
}


@bureau_requis
def liste_devis(request):
    """Redirection vers l'onglet Devis de l'écran unifié (compat. anciens liens)."""
    params = request.GET.urlencode()
    cible = f"{reverse('backoffice:facturation')}?onglet=devis"
    return redirect(f"{cible}&{params}" if params else cible)


@bureau_requis
def creer_devis(request):
    """Crée un devis (brouillon) avec ses lignes ; numéro attribué à la création."""
    return _editer_devis(request, devis=Devis(), modele=_modele_demande(request))


@bureau_requis
def editer_devis(request, pk):
    """Édite un devis tant qu'il n'est pas transformé en facture.

    Le verrou porte sur l'existence de la facture, pas sur le statut : un devis
    étiqueté « Facturé » dont la facture a été supprimée depuis restait sinon
    sur cet écran en lecture seule, annonçant une facture qu'il ne pouvait même
    plus lier, sans aucun geste offert."""
    devis = get_object_or_404(Devis, pk=pk)
    if devis_deja_facture(devis):
        return render(request, "backoffice/devis_detail.html", {"devis": devis})
    return _editer_devis(request, devis=devis)


def _editer_devis(request, *, devis: Devis, modele: ModelePiece | None = None):
    client_form = ClientForm(prefix="nouveau_client")
    client_nouveau = False
    if request.method == "POST":
        client_nouveau = request.POST.get("client") == CLIENT_NOUVEAU
        with transaction.atomic():
            post, client_form, client_ok = _client_depuis_post(request.POST)
            form = DevisForm(post, instance=devis)
            formset = LigneDevisFormSet(post, instance=devis, prefix="lignes")
            if client_ok and form.is_valid() and formset.is_valid():
                devis = form.save()
                formset.instance = devis
                formset.save()
                _renumeroter_lignes(formset)
                numeroter_devis(devis)  # attribue un numéro s'il n'en a pas
                messages.success(request, "Devis enregistré.")
                return redirect("backoffice:editer_devis", pk=devis.pk)
            transaction.set_rollback(True)  # annule un client éventuellement créé
    else:
        initial = {} if devis.pk else {"date": timezone.localdate()}
        if modele:
            initial |= {"objet": modele.objet, "conditions": modele.mentions}
        form = DevisForm(instance=devis, initial=initial)
        formset = _formset_prerempli(LigneDevisFormSet, devis, modele)
    return render(
        request,
        "backoffice/devis_form.html",
        {
            "form": form,
            "formset": formset,
            "client_form": client_form,
            "client_nouveau": client_nouveau,
            "devis": devis if devis.pk else None,
            "modeles": [] if devis.pk else ModelePiece.objects.all(),
        },
    )


@bureau_requis
@require_POST
def changer_statut_devis(request, pk):
    """Fait évoluer le statut d'un devis (envoyé / accepté / refusé)."""
    devis = get_object_or_404(Devis, pk=pk)
    nouveau = _ACTIONS_STATUT_DEVIS.get(request.POST.get("action"))
    # Même lecture que l'écran d'édition : la facture émise, pas l'étiquette.
    if nouveau is None or devis_deja_facture(devis):
        messages.error(request, "Changement de statut impossible.")
    else:
        devis.statut = nouveau
        devis.save(update_fields=["statut"])
        messages.success(request, f"Devis marqué « {devis.get_statut_display()} ».")
    return redirect("backoffice:editer_devis", pk=devis.pk)


@bureau_requis
@require_POST
def transformer_devis(request, pk):
    """Transforme un devis en facture brouillon (client + lignes copiés)."""
    devis = get_object_or_404(Devis, pk=pk)
    try:
        facture = transformer_en_facture(devis)
    except DevisDejaFacture as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:editer_devis", pk=devis.pk)
    messages.success(request, "Devis transformé en facture (brouillon). Complétez puis finalisez.")
    return redirect("backoffice:editer_facture", pk=facture.pk)


@bureau_requis
def telecharger_devis(request, pk):
    """Sert le PDF d'un devis, rendu à la volée."""
    devis = get_object_or_404(Devis, pk=pk)
    try:
        octets = pdf_de_devis(devis)
    except RenduPDFIndisponible as exc:
        return _pdf_indisponible(request, exc, "backoffice:editer_devis", pk=devis.pk)
    reponse = HttpResponse(octets, content_type="application/pdf")
    reponse["Content-Disposition"] = f'attachment; filename="devis-{devis.numero or devis.pk}.pdf"'
    return reponse


# --- Fichiers transmis au bureau -------------------------------------------
# Un membre remet désormais un document par `EnvoiBureau` (voir « À faire »). Ne
# reste ici que la lecture des anciens dossiers « transmis au bureau » (visibilité
# BUREAU de dossiers personnels), que « À faire » ne propose que s'il en existe.


@bureau_requis
def fichiers_membres(request):
    """Fichiers que des membres ont transmis au bureau (dossiers `visibilite=BUREAU`).

    Lecture seule : les dossiers privés des membres ne sont jamais exposés ici."""
    dossiers = (
        Dossier.objects.filter(visibilite=Dossier.Visibilite.BUREAU, proprietaire__isnull=False)
        .select_related("proprietaire")
        .prefetch_related(
            Prefetch(
                "documents",
                queryset=Document.objects.filter(courant=True).order_by("titre"),
            )
        )
        .order_by("proprietaire__nom", "proprietaire__prenom", "nom")
    )
    return render(request, "backoffice/fichiers_membres.html", {"dossiers": dossiers})


# --- Adhésions --------------------------------------------------------------

_TRIS_ADHESIONS = {
    "personne": ["membre__nom", "membre__prenom"],
    "saison": ["saison__date_debut", "saison__nom"],
    "statut": ["statut"],
    "attendu": ["montant_attendu"],
    "verse": ["montant_verse"],
}


@bureau_requis
def messages_contact(request):
    """Messages reçus par le formulaire public.

    Ils n'étaient lisibles QUE dans l'admin Django : le formulaire écrivait
    dans une boîte que personne n'ouvrait depuis l'interface métier, et le
    champ `traite` du modèle — prévu pour ça — n'était jamais basculé.

    Par défaut on montre les non traités : c'est ce qui appelle une action.
    """
    if request.method == "POST":
        message = get_object_or_404(MessageContact, pk=cle_entiere(request.POST.get("message")))
        message.traite = request.POST.get("action") == "traiter"
        message.save(update_fields=["traite"])
        messages.success(
            request,
            "Message marqué comme traité." if message.traite else "Message rouvert.",
        )
        return redirect(
            f"{reverse('backoffice:messages_contact')}?etat={request.GET.get('etat', '')}"
        )

    etat = request.GET.get("etat", "a_traiter")
    tous = MessageContact.objects.order_by("-date_creation")
    return render(
        request,
        "backoffice/messages_contact.html",
        {
            "messages_recus": tous if etat == "tous" else tous.filter(traite=False),
            "etat": etat,
            "nb_a_traiter": tous.filter(traite=False).count(),
            "nb_total": tous.count(),
        },
    )


@bureau_requis
def liste_adhesions(request):
    """Adhésions, filtrables par saison et par statut, triables par colonne.

    Comble le manque d'un écran dédié : jusqu'ici les adhésions ne se géraient
    que dans l'admin Django."""
    adhesions = Adhesion.objects.select_related(
        "membre", "membre__user", "saison"
    ).prefetch_related("recus_fiscaux")
    saison = _saison_demandee(request)
    if saison is not None:
        adhesions = adhesions.filter(saison=saison)
    statut = request.GET.get("statut")
    if statut in Adhesion.Statut.values:
        adhesions = adhesions.filter(statut=statut)
    else:
        statut = ""
    adhesions, tri = appliquer_tri(
        request,
        adhesions,
        _TRIS_ADHESIONS,
        ["-saison__date_debut", "membre__nom", "membre__prenom"],
    )
    page = paginer(request, adhesions)
    return render(
        request,
        "backoffice/adhesions_liste.html",
        {
            "adhesions": page,
            "page": page,
            "saisons": Saison.objects.all(),
            "saison_courante": saison,
            "statuts": Adhesion.Statut.choices,
            "statut_courant": statut,
            "tri_courant": tri,
        },
    )


def _personne_saisie(post):
    """Vrai si au moins un champ « nouvelle personne » du formulaire est renseigné."""
    return any((post.get(f"nouveau-{champ}") or "").strip() for champ in ("prenom", "nom", "email"))


def _editer_adhesion(request, *, adhesion):
    """Création/édition d'une adhésion. À la création, la personne peut être
    choisie parmi l'existant OU créée à la volée (sans compte)."""
    creation = adhesion is None
    form = AdhesionForm(request.POST or None, instance=adhesion, membre_optionnel=creation)
    form_personne = MembreRapideForm(request.POST or None, prefix="nouveau") if creation else None

    if request.method == "POST" and form.is_valid():
        membre = form.cleaned_data.get("membre")
        nouvelle_personne = creation and _personne_saisie(request.POST)
        if creation and bool(membre) == nouvelle_personne:
            # Il faut exactement une source de personne : ni les deux, ni aucune.
            form.add_error(
                "membre",
                "Choisissez une personne existante OU renseignez une nouvelle personne.",
            )
        elif nouvelle_personne and not form_personne.is_valid():
            pass  # les erreurs s'affichent sous le bloc « nouvelle personne »
        else:
            objet = form.save(commit=False)
            if nouvelle_personne:
                objet.membre = form_personne.save()
            try:
                with transaction.atomic():
                    objet.save()
            except IntegrityError:
                form.add_error(None, "Cette personne a déjà une cotisation pour cette saison.")
            else:
                messages.success(request, "Cotisation enregistrée.")
                return redirect("backoffice:liste_adhesions")

    return render(
        request,
        "backoffice/adhesion_form.html",
        {"form": form, "form_personne": form_personne, "adhesion": adhesion},
    )


@bureau_requis
def creer_adhesion(request):
    return _editer_adhesion(request, adhesion=None)


@bureau_requis
def editer_adhesion(request, pk):
    return _editer_adhesion(request, adhesion=get_object_or_404(Adhesion, pk=pk))


@bureau_requis
@require_POST
def supprimer_adhesion_vue(request, pk):
    """Supprime une adhésion — refus si un reçu fiscal en est issu.

    Nommée `_vue` parce que le service porte le même nom, comme
    `valider_facture_vue`. L'écran n'offre plus le bouton quand un reçu existe ;
    ce refus-ci ferme l'adresse, que le bouton retiré laisse ouverte."""
    adhesion = get_object_or_404(Adhesion, pk=pk)
    try:
        supprimer_adhesion(adhesion)
    except AdhesionAvecRecu as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Cotisation supprimée.")
    return redirect("backoffice:liste_adhesions")


# --- Budget -----------------------------------------------------------------


def _saison_demandee(request, defaut_premiere=False):
    """Saison sélectionnée via ?saison=<pk> (ou la plus récente en repli).

    On valide que le paramètre est numérique : un `?saison=abc` ne doit pas
    provoquer d'erreur de conversion de type côté PostgreSQL (500)."""
    saison_pk = cle_entiere(request.GET.get("saison"))
    if saison_pk is not None:
        return Saison.objects.filter(pk=saison_pk).first()
    return Saison.objects.first() if defaut_premiere else None


@bureau_requis
def budget_transactions(request):
    """Liste des mouvements, filtrable par saison, type, statut et catégorie.

    Porte aussi le **solde de trésorerie de référence** (repère global saisi par
    le trésorier) : POST du panneau → mise à jour du singleton, puis retour à la
    même vue (filtres conservés)."""
    form_tresorerie = SoldeTresorerieForm(request.POST or None, instance=SoldeTresorerie.charger())
    if request.method == "POST" and form_tresorerie.is_valid():
        form_tresorerie.save()
        messages.success(request, "Solde de trésorerie mis à jour.")
        return redirect(request.get_full_path())

    saison = _saison_demandee(request)
    transactions = Transaction.objects.select_related("categorie", "saison").order_by(
        "-date", "-id"
    )
    if saison is not None:
        transactions = transactions.filter(saison=saison)

    type_flux = request.GET.get("type_flux")
    if type_flux in Transaction.TypeFlux.values:
        transactions = transactions.filter(type_flux=type_flux)
    statut = request.GET.get("statut")
    if statut in Transaction.Statut.values:
        transactions = transactions.filter(statut=statut)
    categorie_pk = cle_entiere(request.GET.get("categorie"))
    if categorie_pk is not None:
        transactions = transactions.filter(categorie_id=categorie_pk)

    page = paginer(request, transactions)
    return render(
        request,
        "backoffice/budget_transactions.html",
        {
            "saisons": Saison.objects.all(),
            "saison_courante": saison,
            "transactions": page,
            "page": page,
            "categories": Categorie.objects.all(),
            "types": Transaction.TypeFlux.choices,
            "statuts": Transaction.Statut.choices,
            "type_courant": type_flux,
            "statut_courant": statut,
            "categorie_courante": categorie_pk,
            "form_tresorerie": form_tresorerie,
            "tresorerie": tresorerie(saison),
        },
    )


@bureau_requis
def budget_creer_transaction(request):
    return _editer_transaction(request, mouvement=None)


@bureau_requis
def budget_editer_transaction(request, pk):
    return _editer_transaction(request, mouvement=get_object_or_404(Transaction, pk=pk))


def _editer_transaction(request, *, mouvement):
    form = TransactionForm(request.POST or None, instance=mouvement)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Mouvement enregistré.")
        return redirect("backoffice:budget_transactions")
    return render(
        request,
        "backoffice/transaction_form.html",
        {"form": form, "mouvement": mouvement},
    )


@bureau_requis
@require_POST
def budget_supprimer_transaction(request, pk):
    get_object_or_404(Transaction, pk=pk).delete()
    messages.success(request, "Mouvement supprimé.")
    return redirect("backoffice:budget_transactions")


@bureau_requis
def budget_bilan(request):
    """Bilan par catégorie (recettes/dépenses, prévu/réalisé) d'une saison.

    L'écran porte le tableau de bord — chiffres clés, réalisé face au budget,
    répartition des dépenses — puis le tableau détaillé, qui en est le jumeau
    accessible : chaque valeur mise en image y est lisible en toutes lettres."""
    saison = _saison_demandee(request, defaut_premiere=True)
    bilan = bilan_par_categorie(saison) if saison is not None else None
    contexte = {"saisons": Saison.objects.all(), "saison_courante": saison, "bilan": bilan}
    if bilan is not None:
        contexte.update(
            tuiles=budget_graphiques.tuiles(bilan, tresorerie(saison)),
            comparaison=budget_graphiques.comparaison_au_budget(bilan),
            repartition=budget_graphiques.repartition_depenses(bilan),
            etiquette_autres=budget_graphiques.ETIQUETTE_AUTRES,
        )
    return render(request, "backoffice/budget_bilan.html", contexte)


@bureau_requis
def budget_bilan_excel(request):
    """Exporte le bilan de la saison sélectionnée au format Excel (.xlsx)."""
    saison = _saison_demandee(request, defaut_premiere=True)
    if saison is None:
        messages.error(request, "Aucune saison à exporter.")
        return redirect("backoffice:budget_bilan")
    reponse = HttpResponse(
        classeur_bilan(saison),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    reponse["Content-Disposition"] = f'attachment; filename="bilan-{saison.pk}.xlsx"'
    return reponse


@bureau_requis
def budget_saisons(request):
    form = SaisonForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saison enregistrée.")
        return redirect("backoffice:budget_saisons")
    return render(
        request,
        "backoffice/budget_saisons.html",
        {"form": form, "saisons": Saison.objects.all()},
    )


@bureau_requis
def budget_categories(request):
    form = CategorieForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Catégorie enregistrée.")
        return redirect("backoffice:budget_categories")
    return render(
        request,
        "backoffice/budget_categories.html",
        {"form": form, "categories": Categorie.objects.all()},
    )


# --- Gouvernance (réunions / AG) --------------------------------------------


@bureau_requis
def gouvernance_reunions(request):
    """Liste des réunions/AG + création."""
    form = ReunionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        reunion = form.save()
        # Une réunion peut naître DÉJÀ archivée : on saisit après coup une
        # séance passée. Ses règles se figent donc ici aussi — sinon elles
        # suivraient les paramètres pour toujours, ce que la clôture est
        # justement censée empêcher.
        if figer_les_regles(reunion):
            messages.info(
                request, "Réunion close : le quorum et les majorités de ce jour sont figés."
            )
        messages.success(request, "Réunion créée.")
        return redirect("backoffice:gouvernance_reunion", pk=reunion.pk)
    return render(
        request,
        "backoffice/gouvernance_reunions.html",
        {"form": form, "reunions": Reunion.objects.all()},
    )


@bureau_requis
def gouvernance_reunion(request, pk):
    """Détail d'une réunion : quorum, ordre du jour, présences, pouvoirs,
    résolutions (avec résultat calculé)."""
    reunion = get_object_or_404(Reunion, pk=pk)
    # Les règles se lisent une fois pour la réunion, pas une fois par résolution.
    regles = regles_applicables(reunion)
    resolutions = [(r, resultat_resolution(r, regles=regles)) for r in reunion.resolutions.all()]

    # Déroulé du compte-rendu : blocs de récit en préambule (apres_sujet nul) +
    # blocs rattachés à chaque point (affichés juste après lui). La structure
    # vient du formulaire, qui liste déjà les points dans l'ordre et les blocs :
    # chacun porte ainsi son propre champ, que le gabarit rend là où il place
    # l'élément. Sans cela, le déroulé et les champs seraient deux listes à
    # tenir d'accord.
    compte_rendu_form = CompteRenduForm(reunion=reunion)
    sujets = []
    for sujet, champ_notes in compte_rendu_form.points():
        sujet.champ_notes = champ_notes
        sujets.append(sujet)
    blocs_par_sujet = defaultdict(list)
    blocs_intro = []
    for bloc, champ_titre, champ_texte, champ_supprimer in compte_rendu_form.blocs():
        bloc.champ_titre = champ_titre
        bloc.champ_texte = champ_texte
        bloc.champ_supprimer = champ_supprimer
        if bloc.apres_sujet_id:
            blocs_par_sujet[bloc.apres_sujet_id].append(bloc)
        else:
            blocs_intro.append(bloc)
    for sujet in sujets:
        sujet.blocs_suivants = blocs_par_sujet.get(sujet.pk, [])

    # Une réunion archivée n'OFFRE plus ses formulaires : les services les
    # refusent de toute façon, et faire remplir un écran pour le voir refuser à
    # l'envoi est la moitié du travail. L'écran et la règle lisent la même ligne.
    scelle = contenu_scelle(reunion)
    return render(
        request,
        "backoffice/gouvernance_reunion.html",
        {
            "reunion": reunion,
            "scelle": scelle,
            # Le PV que le lien sert VRAIMENT : le pointeur de la réunion peut
            # désigner une version que la GED a remplacée depuis.
            "compte_rendu": compte_rendu_courant(reunion),
            "quorum": calcul_quorum(reunion),
            "ordre_du_jour": sujets,
            "blocs_intro": blocs_intro,
            "presences": reunion.presences.select_related("membre").order_by("membre"),
            "pouvoirs": pouvoirs_de_la_reunion(reunion),
            "resolutions": resolutions,
            "mandataires_en_exces": mandataires_en_exces(reunion),
            "saisons": Saison.objects.all(),
            "compte_rendu_form": compte_rendu_form,
            "sujet_form": SujetOrdreDuJourForm(),
            "presence_form": PresenceForm(),
            "pouvoir_form": PouvoirForm(),
            "resolution_form": ResolutionForm(reunion=reunion),
            "bloc_form": BlocCompteRenduForm(reunion=reunion, auto_id="id_bloc_%s"),
        },
    )


def _vers_reunion(pk, ancre=""):
    """Redirige vers la fiche réunion, ancrée sur une section — garde le contexte
    de défilement après un POST (la fiche est longue)."""
    return redirect(reverse("backoffice:gouvernance_reunion", args=[pk]) + ancre)


@bureau_requis
def gouvernance_editer_reunion(request, pk):
    """Édite une réunion (titre, type, statut, date, lieu, texte de convocation).

    Couvre notamment les **transitions de statut** (préparation → convoquée →
    tenue → archivée) sans passer par l'admin Django."""
    reunion = get_object_or_404(Reunion, pk=pk)
    # Lu AVANT la validation : `is_valid()` recopie les données envoyées dans
    # l'instance, statut compris.
    etait_scellee = contenu_scelle(reunion)
    form = ReunionForm(request.POST or None, instance=reunion)
    if request.method == "POST" and form.is_valid():
        form.save()
        # Archiver, c'est clore : les règles du jour sont figées ici. Sans ce
        # geste, un seuil relevé plus tard réécrirait le résultat de la séance.
        if figer_les_regles(reunion):
            messages.info(
                request, "Réunion close : le quorum et les majorités de ce jour sont figés."
            )
        if etait_scellee and not contenu_scelle(reunion):
            # Rouvrir est permis — une clôture par erreur doit se défaire — mais
            # ce n'est pas un geste anodin, et il ne se fait pas en silence.
            messages.warning(
                request,
                "Réunion rouverte : son contenu redevient modifiable. "
                "Les règles figées à sa clôture, elles, restent celles de ce jour-là.",
            )
        messages.success(request, "Réunion mise à jour.")
        return redirect("backoffice:gouvernance_reunion", pk=reunion.pk)
    return render(
        request,
        "backoffice/gouvernance_reunion_form.html",
        {"form": form, "reunion": reunion},
    )


@bureau_requis
@require_POST
def gouvernance_ajouter_sujet(request, pk):
    reunion = get_object_or_404(Reunion, pk=pk)
    form = SujetOrdreDuJourForm(request.POST)
    if form.is_valid():
        try:
            ajouter_sujet_a_l_ordre_du_jour(reunion, form.save(commit=False))
        except ReunionClose as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Sujet ajouté à l'ordre du jour.")
    else:
        messages.error(request, "Sujet invalide.")
    return _vers_reunion(reunion.pk, "#t-odj")


@bureau_requis
@require_POST
def gouvernance_saisir_presence(request, pk):
    reunion = get_object_or_404(Reunion, pk=pk)
    form = PresenceForm(request.POST)
    if form.is_valid():
        try:
            # Ré-enregistrer un membre met à jour sa présence : le service pose
            # l'unicité (réunion, membre) — et le sceau de clôture.
            saisir_presence(
                reunion,
                form.cleaned_data["membre"],
                statut=form.cleaned_data["statut"],
                peut_voter=form.cleaned_data["peut_voter"],
            )
        except ReunionClose as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Présence enregistrée.")
    else:
        messages.error(request, "Présence invalide.")
    return _vers_reunion(reunion.pk, "#t-participants")


@bureau_requis
@require_POST
def gouvernance_preremplir_votes(request, pk):
    reunion = get_object_or_404(Reunion, pk=pk)
    saison = Saison.objects.filter(pk=cle_entiere(request.POST.get("saison"))).first()
    try:
        nb = preremplir_droit_de_vote(reunion, saison=saison)
        messages.success(
            request,
            f"Registre électoral à jour : {nb} présence(s) créée(s) ou modifiée(s). "
            "Les électeurs absents y figurent aussi — c'est l'électorat qui fait le quorum.",
        )
    except (ReunionClose, ValueError) as exc:
        # `ReunionClose` pour une séance close, `ValueError` pour une saison
        # manquante quand le vote est réservé aux membres à jour.
        messages.error(request, str(exc))
    return _vers_reunion(reunion.pk, "#t-participants")


@bureau_requis
@require_POST
def gouvernance_ajouter_pouvoir(request, pk):
    reunion = get_object_or_404(Reunion, pk=pk)
    form = PouvoirForm(request.POST)
    if form.is_valid():
        # Le service porte le plafond statutaire, le même que pour un membre :
        # écrire ici en direct le contournait purement et simplement.
        try:
            donner_pouvoir(
                reunion,
                form.cleaned_data["mandant"],
                form.cleaned_data["mandataire"],
                par_le_bureau=True,
            )
        except (ReunionClose, ReponseConvocationImpossible) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Pouvoir enregistré.")
    else:
        messages.error(request, "; ".join(form.non_field_errors()) or "Pouvoir invalide.")
    return _vers_reunion(reunion.pk, "#t-participants")


@bureau_requis
@require_POST
def gouvernance_retirer_pouvoir(request, pk, mandant_pk):
    """Retire un pouvoir saisi par erreur.

    Ce geste n'existait que dans l'admin, par la suppression d'une ligne
    d'inline — qui laissait le mandant « représenté » sans personne pour porter
    sa voix, donc comptant dans le quorum. L'inline est passé en lecture seule
    (le plafond statutaire ne s'y appliquait pas) : sans cet écran, un pouvoir
    saisi par erreur n'aurait plus eu de sortie.

    On résout le MANDANT, pas son pouvoir : chercher le pouvoir répondrait 404 au
    second clic d'un double clic, alors que le geste a simplement déjà eu lieu.
    C'est le service qui dit s'il a retiré quelque chose, et le message suit."""
    reunion = get_object_or_404(Reunion, pk=pk)
    mandant = get_object_or_404(Membre, pk=mandant_pk)
    try:
        retire = retirer_pouvoir(reunion, mandant)
    except ReunionClose as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Pouvoir retiré ; le mandant est de nouveau noté absent."
            if retire
            else "Ce pouvoir avait déjà été retiré.",
        )
    return _vers_reunion(reunion.pk, "#t-participants")


@bureau_requis
@require_POST
def gouvernance_ajouter_resolution(request, pk):
    reunion = get_object_or_404(Reunion, pk=pk)
    form = ResolutionForm(request.POST, reunion=reunion)
    if form.is_valid():
        try:
            resolution = enregistrer_resolution(reunion, form.save(commit=False))
        except ReunionClose as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Résolution enregistrée.")
            surplus = voix_en_trop(resolution)
            if surplus:
                messages.warning(
                    request,
                    f"{surplus} voix de plus que de votants présents ou représentés : "
                    "vérifiez le décompte ou la liste des participants.",
                )
    else:
        messages.error(request, "Résolution invalide.")
    return _vers_reunion(reunion.pk, "#t-resolutions")


def _messages_d_erreur(form) -> str:
    """Les messages d'un formulaire en une phrase, pour un écran qui redirige.

    Ces formulaires vivent dans la fiche de la réunion, qui se reconstruit
    entièrement : on ne peut pas la réafficher avec ses erreurs en place, comme
    le fait un écran dédié. On les dit donc dans le bandeau."""
    return " ".join(message for messages_ in form.errors.values() for message in messages_)


@bureau_requis
@require_POST
def gouvernance_notes(request, pk):
    """Enregistre le compte-rendu en une seule sauvegarde : synthèse, notes par
    point de l'ordre du jour, et le texte (+ suppression) des blocs de récit."""
    reunion = get_object_or_404(Reunion, pk=pk)
    form = CompteRenduForm(request.POST, reunion=reunion)
    if form.is_valid():
        try:
            enregistrer_compte_rendu(reunion, **form.donnees_du_compte_rendu())
        except ReunionClose as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Compte-rendu enregistré.")
    else:
        messages.error(request, f"Compte-rendu non enregistré. {_messages_d_erreur(form)}")
    return _vers_reunion(reunion.pk, "#t-odj")


@bureau_requis
@require_POST
def gouvernance_ajouter_bloc(request, pk):
    """Ajoute un bloc de texte libre au déroulé (préambule ou après un point)."""
    reunion = get_object_or_404(Reunion, pk=pk)
    form = BlocCompteRenduForm(request.POST, reunion=reunion, auto_id="id_bloc_%s")
    if form.is_valid():
        try:
            ajouter_bloc_de_recit(
                reunion,
                titre=form.cleaned_data["titre"],
                texte=form.cleaned_data["texte"],
                apres_sujet=form.cleaned_data["apres_sujet"],
            )
        except ReunionClose as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Bloc de texte ajouté au compte-rendu.")
    else:
        messages.error(request, f"Bloc non ajouté. {_messages_d_erreur(form)}")
    return _vers_reunion(reunion.pk, "#t-odj")


@bureau_requis
@require_POST
def gouvernance_generer_pv(request, pk):
    """Génère (ou régénère) le PV PDF et le dépose dans la GED (visible des membres).

    `VersionPerimee` n'est pas théorique depuis que régénérer VERSIONNE : rendre
    le PDF prend plusieurs secondes, donc on reclique, et la seconde demande
    repart d'une version que la première vient de remplacer. La GED refuse — ce
    qui est juste, une version n'a qu'un successeur — et l'écran le dit au lieu
    de tomber."""
    reunion = get_object_or_404(Reunion, pk=pk)
    try:
        generer_compte_rendu(reunion, par=request.user)
    except (RenduPDFIndisponible, VersionPerimee) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Compte-rendu (PV) généré et déposé.")
    return _vers_reunion(reunion.pk, "#t-pv")


@bureau_requis
def gouvernance_telecharger_pv(request, pk):
    """Télécharge le PV d'une réunion, dans sa version courante (fichier privé)."""
    reunion = get_object_or_404(Reunion, pk=pk)
    document = compte_rendu_courant(reunion)
    if document is None:
        raise Http404("Aucun compte-rendu généré pour cette réunion.")
    return reponse_fichier_prive(document.fichier, nom_telechargement=f"pv-{reunion.pk}.pdf")


@bureau_requis
def inscriptions_evenement(request, pk):
    """Feuille des inscrits à un événement — qui vient, et pour combien.

    Sans cet écran, la feuille d'inscription publique collecterait des noms que
    personne ne lit : c'est ici qu'elle sert. Les annulations restent affichées,
    séparément, parce qu'un désistement de dernière minute se lit aussi."""
    evenement = get_object_or_404(Evenement, pk=pk)
    inscriptions = evenement.inscriptions.order_by("annulee", "-date_creation")
    return render(
        request,
        "backoffice/evenement_inscriptions.html",
        {
            "evenement": evenement,
            "inscriptions": inscriptions,
            "places_prises": agenda_services.places_prises(evenement),
            "places_restantes": agenda_services.places_restantes(evenement),
        },
    )
