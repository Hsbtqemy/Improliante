"""Vues du front public (« vitrine »).

Ne présentent que les fiches PUBLIÉES : une fiche non publiée (brouillon, proposée,
refusée) n'est jamais accessible publiquement (renvoie 404). Lecture seule.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from itertools import groupby

from django.conf import settings
from django.contrib import messages
from django.db.models import Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apps.agenda import services as agenda_services
from apps.agenda.models import Evenement, ImageEvenement, Inscription
from apps.coeur.models import LienReseau, Membre, ParametresAssociation
from apps.coeur.services import membres_en_vedette
from apps.common import debit
from apps.common.instagram import derniers_posts_instagram
from apps.common.pagination import paginer
from apps.medias.models import Media
from apps.spectacles.models import ImageSpectacle, Spectacle

from . import seo
from .calendrier import bornes_grille, construire_calendrier
from .forms import ContactForm, InscriptionEvenementForm
from .ical import generer_ical
from .models import MessageContact

_PUBLIE = Spectacle.StatutModeration.PUBLIE
_EVT_PUBLIE = Evenement.StatutModeration.PUBLIE
_EVT_PUBLIC = Evenement.Visibilite.PUBLIC


def accueil(request):
    """Page d'accueil : la prochaine date en tête, puis les spectacles et les suivantes."""
    # `select_related` : les cartes montrent l'affiche, donc sans lui chaque
    # spectacle allait chercher son média — six requêtes pour six cartes, à
    # chaque visite de la page la plus vue du site.
    publies = Spectacle.objects.filter(statut_moderation=_PUBLIE).select_related("affiche")
    a_l_affiche = list(publies.filter(statut_projet=Spectacle.StatutProjet.A_L_AFFICHE)[:6])
    en_creation = list(
        publies.filter(
            statut_projet__in=[
                Spectacle.StatutProjet.EN_CREATION,
                Spectacle.StatutProjet.EN_REPETITION,
            ]
        )[:6]
    )
    dates = list(_evenements_a_venir()[:4])
    prochaine = dates[0] if dates else None

    # La grande affiche est celle de la prochaine date. Sans date annoncée, la
    # page s'ouvre sur le premier spectacle à l'affiche qui a une image.
    if prochaine:
        en_tete, affiche = prochaine.spectacle_public, prochaine.affiche_publique
    else:
        en_tete = next((s for s in a_l_affiche if s.affiche and s.affiche.fichier), None)
        affiche = en_tete.affiche if en_tete else None

    contexte = {
        "association": ParametresAssociation.load(),
        "prochaine": prochaine,
        "dates_suivantes": dates[1:],
        "affiche": affiche,
        "spectacle_en_tete": en_tete,
        # Le spectacle déjà montré en grand n'est pas répété juste dessous.
        "a_l_affiche": [s for s in a_l_affiche if s != en_tete],
        "en_creation": [s for s in en_creation if s != en_tete],
        "instagram": derniers_posts_instagram(8),
    }
    return render(request, "vitrine/accueil.html", contexte)


def liste_spectacles(request):
    """Liste filtrable des spectacles publiés (par statut de projet et portage).

    Le nombre de requêtes ne dépend PAS du nombre de spectacles affichés : sans
    `select_related`, la liste en produisait une par affiche — le N+1 que
    l'audit avait mesuré (huit spectacles, neuf requêtes)."""
    spectacles = Spectacle.objects.filter(statut_moderation=_PUBLIE).select_related("affiche")

    statut = request.GET.get("statut", "")
    portage = request.GET.get("portage", "")
    if statut in Spectacle.StatutProjet.values:
        spectacles = spectacles.filter(statut_projet=statut)
    if portage in Spectacle.TypePortage.values:
        spectacles = spectacles.filter(type_portage=portage)

    contexte = {
        "spectacles": spectacles,
        "statuts": Spectacle.StatutProjet.choices,
        "portages": Spectacle.TypePortage.choices,
        "statut_actif": statut,
        "portage_actif": portage,
    }
    return render(request, "vitrine/spectacles_liste.html", contexte)


def _prochaines_dates(spectacle):
    """Représentations publiques et à venir d'un spectacle, la plus proche d'abord."""
    return (
        spectacle.representations.filter(
            statut_moderation=_EVT_PUBLIE,
            visibilite=_EVT_PUBLIC,
            date_debut__gte=timezone.now(),
        )
        .select_related("lieu")
        .order_by("date_debut")
    )


def _distribution(spectacle):
    """L'équipe d'un spectacle, avec ce que `_distribution.html` affiche."""
    return spectacle.distribution.select_related("membre__photo", "membre__user")


def detail_spectacle(request, pk: int):
    """Fiche d'un spectacle publié (404 sinon), avec ses représentations à venir.

    « Prochaines » borne aussi le temps : la liste montrait toutes les dates
    publiques, passées comprises, sous ce titre-là — une tournée finie en
    février s'annonçait encore. Même convention que l'agenda et que les
    participations d'un artiste : une date est passée dès son début franchi.
    L'historique des représentations est une autre page, avec son propre titre,
    et il n'existe pas encore (FRONT-04)."""
    spectacle = get_object_or_404(Spectacle.objects.filter(statut_moderation=_PUBLIE), pk=pk)
    contexte = {
        "spectacle": spectacle,
        "prochaines_dates": _prochaines_dates(spectacle),
        "distribution": _distribution(spectacle),
        # Qui joindre pour ce spectacle : les porteurs dont la page est en ligne
        # ET qui ont publié un contact. Retirer sa page retire aussi son contact.
        "contacts": spectacle.porteurs.filter(visible_sur_site=True)
        .exclude(email_public="", telephone_public="")
        .select_related("user"),
        "og_image": seo.image_partage(request, spectacle.affiche),
        "jsonld": seo.spectacle_json_ld(request, spectacle),
    }
    return render(request, "vitrine/spectacle_detail.html", contexte)


def detail_evenement(request, pk: int):
    """Fiche d'un événement public (404 sinon) — la date partageable de l'agenda.

    Reliée à un spectacle publié, elle en reprend le synopsis, l'équipe et les
    autres dates : on y arrive souvent par un lien partagé, sans avoir vu la
    fiche du spectacle."""
    evenement = get_object_or_404(
        Evenement.objects.select_related("lieu", "spectacle__affiche", "affiche"),
        pk=pk,
        statut_moderation=_EVT_PUBLIE,
        visibilite=_EVT_PUBLIC,
    )
    # Le spectacle rattaché n'est montré que s'il est publié lui-même : le
    # gabarit et le JSON-LD lisent `spectacle`, pas `evenement.spectacle`.
    spectacle = evenement.spectacle_public
    contexte = {
        "evenement": evenement,
        "spectacle": spectacle,
        "og_image": seo.image_partage(
            request, evenement.affiche, spectacle.affiche if spectacle else None
        ),
        "jsonld": seo.evenement_json_ld(request, evenement),
        # None quand l'événement n'ouvre pas d'inscription — le gabarit
        # distingue « pas de jauge » de « plus de place ».
        "restantes": agenda_services.places_restantes(evenement),
    }
    if spectacle:
        # Avant cette reprise, le synopsis se recopiait dans la description de
        # la date : le même texte ne paraît pas deux fois.
        synopsis = spectacle.synopsis.strip()
        contexte |= {
            "synopsis": synopsis if synopsis != evenement.description.strip() else "",
            "distribution": _distribution(spectacle),
            "autres_dates": _prochaines_dates(spectacle).exclude(pk=evenement.pk),
        }
    return render(request, "vitrine/evenement_detail.html", contexte)


def _evenements_publics():
    return Evenement.objects.filter(statut_moderation=_EVT_PUBLIE, visibilite=_EVT_PUBLIC)


def _evenements_a_venir():
    """Dates publiques à venir, avec tout ce que leur carte affiche."""
    return (
        _evenements_publics()
        .filter(date_debut__gte=timezone.now())
        .select_related("affiche", "spectacle__affiche", "lieu")
        .order_by("date_debut")
    )


def agenda(request):
    """Agenda public : vue liste ou calendrier au choix (préférence mémorisée)."""
    vue = request.GET.get("vue")
    choix_explicite = vue in ("liste", "calendrier")
    if not choix_explicite:
        vue = request.COOKIES.get("agenda_vue", "liste")
        if vue not in ("liste", "calendrier"):
            vue = "liste"

    if vue == "calendrier":
        contexte = _contexte_calendrier(request)
        template = "vitrine/agenda_calendrier.html"
    else:
        contexte = {"groupes": _agenda_par_mois(request)}
        template = "vitrine/agenda_liste.html"

    reponse = render(request, template, {**contexte, "vue": vue})
    if choix_explicite:
        reponse.set_cookie("agenda_vue", vue, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return reponse


def _agenda_par_mois(request) -> list[dict]:
    """Événements publics à venir, regroupés par mois (pour la vue liste).

    Chaque événement reçoit un `jour_relatif` (« Aujourd'hui » / « Demain » / "")
    pour signaler les dates imminentes."""
    aujourdhui = timezone.localdate()
    demain = aujourdhui + timedelta(days=1)
    evenements = list(_evenements_a_venir())
    for evenement in evenements:
        jour = timezone.localtime(evenement.date_debut).date()
        evenement.jour_relatif = (
            "Aujourd'hui" if jour == aujourdhui else "Demain" if jour == demain else ""
        )

    def cle_mois(evenement):
        local = timezone.localtime(evenement.date_debut)
        return local.year, local.month

    return [
        {"mois": date(annee, mois, 1), "evenements": list(evs)}
        for (annee, mois), evs in groupby(evenements, key=cle_mois)
    ]


# Années servies par le calendrier. Au-delà, une URL forgée faisait lever
# `date()` (année 0) ou le calcul du mois voisin (décembre 9999) : erreur 500.
ANNEE_MIN_CALENDRIER, ANNEE_MAX_CALENDRIER = 1900, 2100


def _contexte_calendrier(request) -> dict:
    aujourdhui = timezone.localdate()
    try:
        annee = int(request.GET.get("annee", aujourdhui.year))
        mois = int(request.GET.get("mois", aujourdhui.month))
    except (TypeError, ValueError):
        annee, mois = aujourdhui.year, aujourdhui.month
    if not (1 <= mois <= 12 and ANNEE_MIN_CALENDRIER <= annee <= ANNEE_MAX_CALENDRIER):
        annee, mois = aujourdhui.year, aujourdhui.month

    premier, dernier = bornes_grille(annee, mois)
    evenements = (
        _evenements_publics()
        .filter(date_debut__date__gte=premier, date_debut__date__lte=dernier)
        .select_related("spectacle", "affiche")
    )
    premier_du_mois = date(annee, mois, 1)
    dernier_jour = calendar.monthrange(annee, mois)[1]
    return {
        "grille": construire_calendrier(annee, mois, evenements),
        "premier_du_mois": premier_du_mois,
        "mois_precedent": premier_du_mois - timedelta(days=1),
        "mois_suivant": date(annee, mois, dernier_jour) + timedelta(days=1),
        "jours_semaine": ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"],
        "aujourdhui": aujourdhui,
    }


def agenda_ical(request):
    """Export iCalendar (.ics) des événements publics."""
    evenements = _evenements_publics().order_by("date_debut")
    return HttpResponse(
        generer_ical(evenements),
        content_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="agenda.ics"'},
    )


def association(request):
    """Présentation de l'association et de ses membres publics.

    Deux niveaux : une vedette (accordéon) de quelques membres — « à la une »
    puis complétée au hasard — et la grille des autres. Personne n'est montré
    deux fois, et à eux deux ils couvrent tous les membres visibles."""
    # Projets en cours d'un membre : spectacles qu'il porte, publiés et non
    # archivés — attachés en `projets_en_cours` pour éviter les requêtes N+1.
    projets_en_cours = (
        Spectacle.objects.filter(statut_moderation=_PUBLIE)
        .exclude(statut_projet=Spectacle.StatutProjet.ARCHIVE)
        .order_by("titre")
    )
    membres = (
        Membre.objects.filter(visible_sur_site=True)
        .select_related("user", "photo")
        .prefetch_related(
            Prefetch("spectacles_portes", queryset=projets_en_cours, to_attr="projets_en_cours")
        )
        .order_by("nom", "prenom")
    )
    visibles = {membre.pk: membre for membre in membres}
    vedette = membres_en_vedette()
    for membre in vedette:
        complet = visibles.pop(membre.pk, None)
        membre.projets_en_cours = complet.projets_en_cours if complet else []
    return render(
        request,
        "vitrine/association.html",
        {
            "association": ParametresAssociation.load(),
            "autres_membres": list(visibles.values()),
            "vedette": vedette,
        },
    )


def handle_bluesky(url: str) -> str:
    """Extrait le handle Bluesky d'une URL de profil.

    `https://bsky.app/profile/alice.bsky.social` → `alice.bsky.social`. Tolère
    une entrée déjà réduite au handle (avec ou sans « @ »). Le handle sert de
    paramètre `actor` à l'API publique Bluesky (côté navigateur, au clic)."""
    url = (url or "").strip().rstrip("/")
    if "/profile/" in url:
        return url.rsplit("/profile/", 1)[-1]
    return url.lstrip("@")


def membre_ancienne_adresse(request, pk: int):
    """Ancienne adresse `/membres/<id>/` → redirection permanente vers `/@slug`.

    Elle a circulé (programmes, réseaux, liens envoyés) : on la garde vivante
    plutôt que de transformer ces liens en 404. Le 301 dit aux moteurs que
    l'adresse canonique a changé."""
    membre = get_object_or_404(Membre, pk=pk, visible_sur_site=True)
    return redirect(membre.get_absolute_url(), permanent=True)


def detail_membre(request, slug: str):
    """Fiche publique d'un membre (404 s'il n'est pas visible sur le site).

    Deux listes distinctes de spectacles publiés : ceux que le membre **porte**
    et ses **collaborations** (mise en scène ou distribution sans être porteur).
    Si le membre a un lien Bluesky, on passe son handle : la fiche propose alors
    de charger ses derniers posts (au clic, côté navigateur — cf. RGPD)."""
    membre = get_object_or_404(
        Membre.objects.select_related("user", "photo"), slug=slug, visible_sur_site=True
    )
    return render(request, "vitrine/membre_detail.html", contexte_fiche_membre(request, membre))


def contexte_fiche_membre(request, membre) -> dict:
    """Tout ce que la fiche publique d'un artiste affiche, à partir du membre.

    Isolé de la vue pour que l'**aperçu** de l'espace membre serve la même page
    avec les mêmes données dérivées, à partir d'un membre portant les valeurs du
    brouillon. Le guide de refonte est explicite là-dessus : une maquette
    d'aperçu entretenue à part finit par ne plus dire la même chose que la
    production, et c'est justement ce qu'on demande à l'aperçu de garantir.
    """
    publies = Spectacle.objects.filter(statut_moderation=_PUBLIE)
    spectacles_portes = publies.filter(porteurs=membre).distinct().order_by("titre")
    collaborations = (
        publies.filter(distribution__membre=membre)
        .exclude(porteurs=membre)
        .distinct()
        .order_by("titre")
    )
    lien_bsky = membre.liens_reseaux.filter(reseau=LienReseau.Reseau.BLUESKY).first()
    # Une de plus que ce qu'on affiche : savoir s'il en reste sans charger la
    # saison entière, et sans poser une seconde requête qui pourrait filtrer
    # autrement que la première — le décompte doit dire la même chose que la
    # liste, sinon il annonce des dates que la page ne montre pas.
    limite = agenda_services.PARTICIPATIONS_EN_PREMIERE_LISTE
    participations = list(agenda_services.prochaines_participations(membre)[: limite + 1])
    return {
        "membre": membre,
        "participations": participations[:limite],
        "autres_participations": len(participations) > limite,
        "spectacles_portes": spectacles_portes,
        "collaborations": collaborations,
        "bluesky_handle": handle_bluesky(lien_bsky.url) if lien_bsky else "",
        "og_image": seo.image_partage(request, membre.photo),
        "jsonld": seo.membre_json_ld(request, membre),
    }


def apercu_fiche_membre(request, membre, *, retour: str, titulaire=None):
    """Rend la fiche d'un membre avec les valeurs de SON BROUILLON.

    Même gabarit et même contexte que la page publique : c'est tout ce qu'on
    demande à un aperçu, et une seconde implémentation finirait par ne plus dire
    la même chose que la production. Le membre affiché est une instance **non
    enregistrée** — un aperçu qui écrirait serait le contraire de ce que ce
    chantier construit.

    Servi sans cache partagé ni indexation. Le `noindex` ne protège pas l'accès
    — la session s'en charge — il empêche l'aperçu de devenir une seconde
    adresse pour la même page.

    Ne décide de RIEN sur les droits : c'est à l'appelant de dire qui regarde.
    Le titulaire passe par l'espace membre, sans identifiant d'URL ; le bureau
    par le back-office, avec. Les deux portes ne se ferment pas pareil, et les
    mélanger ici reviendrait à les confondre.

    `retour` est l'adresse du bouton de sortie, `titulaire` le membre concerné
    quand ce n'est pas celui qui regarde — le bandeau ne dit pas la même chose
    à l'artiste qu'au bureau.
    """
    from apps.coeur.services import brouillon_de

    brouillon = brouillon_de(membre, creer=False)
    apercu = Membre.objects.get(pk=membre.pk)
    for nom, valeur in brouillon.contenu_public.items():
        setattr(apercu, nom, valeur)

    contexte = contexte_fiche_membre(request, apercu)
    reponse = render(
        request,
        "vitrine/membre_detail.html",
        {**contexte, "apercu": True, "apercu_retour": retour, "apercu_titulaire": titulaire},
    )
    reponse["Cache-Control"] = "private, no-store"
    reponse["X-Robots-Tag"] = "noindex, nofollow"
    return reponse


def galerie(request):
    """Galerie : médias des galeries des spectacles et événements publiés.

    Paginée : elle rassemble les images de TOUS les spectacles et événements
    publiés, donc elle ne cesse de grandir — une saison de plus, et la page
    servait quelques centaines d'images d'un coup."""
    page = paginer(request, _medias_galerie(), par_page=24)
    return render(request, "vitrine/galerie.html", {"medias": page, "page": page})


def _medias_galerie():
    ids = set(
        ImageSpectacle.objects.filter(spectacle__statut_moderation=_PUBLIE).values_list(
            "media_id", flat=True
        )
    )
    ids |= set(
        ImageEvenement.objects.filter(
            evenement__statut_moderation=_EVT_PUBLIE, evenement__visibilite=_EVT_PUBLIC
        ).values_list("media_id", flat=True)
    )
    return Media.objects.filter(id__in=ids).order_by("-date_creation")


# Le message d'un refus de débit. Il ne dit pas « vous êtes bloqué » — la
# personne devant l'écran n'est le plus souvent pas celle qu'on arrête —, et il
# laisse une porte : l'association a une adresse et un téléphone sur la page.
TROP_SOUVENT = (
    "Trop d'envois depuis cette connexion ces dernières heures. "
    "Réessayez plus tard, ou joignez l'association directement."
)


def _debit_depasse(requete, quoi: str, reglage) -> bool:
    """Compte une tentative et dit s'il faut refuser.

    Appelé APRÈS la validation, donc une seule fois par envoi utile : une
    personne qui se trompe six fois de suite dans son adresse n'épuise pas sa
    part. Ce qu'on limite est l'EFFET — un message écrit, une place prise, un
    courriel envoyé —, pas la maladresse.
    """
    limite, fenetre = reglage
    return debit.tentative_de_trop(
        f"{quoi}:{debit.origine(requete)}", limite=limite, fenetre=fenetre
    )


def contact(request):
    """Formulaire de contact : persiste le message (envoi e-mail non activé)."""
    if request.method == "POST":
        form = ContactForm(request.POST)
        if form.is_valid():
            if _debit_depasse(request, "contact", settings.DEBIT_CONTACT):
                form.add_error(None, TROP_SOUVENT)
            else:
                MessageContact.objects.create(
                    nom=form.cleaned_data["nom"],
                    email=form.cleaned_data["email"],
                    sujet=form.cleaned_data["sujet"],
                    message=form.cleaned_data["message"],
                    consentement=True,
                    date_consentement=timezone.now(),
                )
                # Notification e-mail au bureau : à activer plus tard (backend console).
                return redirect("vitrine:contact_merci")
    else:
        form = ContactForm()
    association = ParametresAssociation.load()
    return render(
        request,
        "vitrine/contact.html",
        {
            "form": form,
            "association": association,
            "contacts": association.contacts_publics.all(),
        },
    )


def contact_merci(request):
    """Confirmation d'envoi du message de contact."""
    return render(request, "vitrine/contact_merci.html")


def confidentialite(request):
    """Politique de confidentialité (RGPD). Instagram n'y est cité que s'il est branché."""
    return render(
        request,
        "vitrine/confidentialite.html",
        {
            "association": ParametresAssociation.load(),
            "instagram_actif": bool(settings.INSTAGRAM_TOKEN),
        },
    )


def mentions_legales(request):
    """Mentions légales (LCEN, art. 1-1), tirées des réglages du bureau."""
    return render(
        request, "vitrine/mentions_legales.html", {"association": ParametresAssociation.load()}
    )


def plan_du_site(request):
    """Toutes les pages publiques, en clair. Les listes suivent les mêmes filtres
    que les pages qu'elles annoncent : rien de non publié ne s'y nomme."""
    return render(
        request,
        "vitrine/plan_du_site.html",
        {
            "spectacles": Spectacle.objects.filter(statut_moderation=_PUBLIE).order_by("titre"),
            "dates": _evenements_a_venir(),
            "membres": Membre.objects.filter(visible_sur_site=True)
            .select_related("user")
            .order_by("nom", "prenom"),
        },
    )


def robots_txt(request):
    """robots.txt : ouvre le public, écarte les espaces privés, pointe le sitemap."""
    lignes = [
        "User-agent: *",
        "Disallow: /admin/",
        "Disallow: /bureau/",
        "Disallow: /espace/",
        "",
        f"Sitemap: {request.build_absolute_uri('/sitemap.xml')}",
    ]
    return HttpResponse("\n".join(lignes) + "\n", content_type="text/plain")


# --- Inscription du public à un événement (VIT-2) ----------------------------


def _evenement_public_ou_404(pk: int) -> Evenement:
    """Un événement non publié, ou réservé aux membres, n'accueille personne."""
    return get_object_or_404(
        Evenement, pk=pk, statut_moderation=_EVT_PUBLIE, visibilite=_EVT_PUBLIC
    )


def inscription_evenement(request, pk: int):
    """Feuille d'inscription publique — sans compte, sans paiement."""
    evenement = _evenement_public_ou_404(pk)
    if evenement.places_max is None:
        raise Http404  # aucune jauge : l'événement n'ouvre pas d'inscription
    if evenement.a_commence:
        messages.info(request, "Les réservations sont closes : la date est passée.")
        return redirect("vitrine:evenement", pk=evenement.pk)

    form = InscriptionEvenementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if _debit_depasse(request, "reservation", settings.DEBIT_RESERVATION):
            form.add_error(None, TROP_SOUVENT)
            inscription = None
        else:
            try:
                inscription = agenda_services.inscrire(
                    evenement,
                    nom=form.cleaned_data["nom"],
                    email=form.cleaned_data["email"],
                    places=form.cleaned_data["places"],
                )
            except (
                agenda_services.PlusAssezDePlaces,
                agenda_services.InscriptionFermee,
            ) as erreur:
                # La jauge a pu se remplir entre l'affichage et l'envoi : on le
                # dit ici plutôt que de laisser une erreur 500 sur un
                # formulaire public.
                form.add_error(None, str(erreur))
            else:
                # Sans ce message, le visiteur atterrit sur sa réservation sans
                # savoir si elle a été prise : la page décrit un état, elle ne
                # confirme pas un geste.
                messages.success(
                    request,
                    f"Votre réservation est confirmée pour {inscription.places} "
                    f"place{'s' if inscription.places > 1 else ''}.",
                )
                return redirect("vitrine:reservation", jeton=inscription.jeton)

    return render(
        request,
        "vitrine/inscription_form.html",
        {
            "evenement": evenement,
            "form": form,
            "restantes": agenda_services.places_restantes(evenement),
        },
    )


def reservation(request, jeton):
    """Réservation retrouvée par son jeton — le porteur n'a pas de compte.

    L'identifiant de ligne serait devinable de proche en proche ; le jeton ne
    l'est pas. C'est la règle 5 transposée à un visiteur anonyme : la pièce est
    servie à qui détient le lien, et à personne d'autre."""
    inscription = get_object_or_404(Inscription.objects.select_related("evenement"), jeton=jeton)
    if request.method == "POST":
        agenda_services.annuler_inscription(inscription)
        messages.success(request, "Votre réservation a été annulée.")
        return redirect("vitrine:reservation", jeton=inscription.jeton)

    return render(request, "vitrine/reservation.html", {"inscription": inscription})
