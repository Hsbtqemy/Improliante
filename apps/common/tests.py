"""Tests du service de modération partagé (`apps.common.moderation`).

On teste sur un modèle concret héritant du mixin `Moderation` — ici
`Spectacle` — puisque le service opère sur n'importe quelle fiche modérée.
"""

from __future__ import annotations

import pathlib

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.coeur.models import Utilisateur
from apps.common.fichiers import reponse_fichier_prive
from apps.common.models import Moderation
from apps.common.moderation import (
    TransitionModerationInvalide,
    depublier_par_auteur,
    marquer_revu,
    peut_etre_publie_par_auteur,
    publier_par_auteur,
    refuser,
    signaler_modification_apres_publication,
    valider,
)
from apps.documents.models import Document
from apps.spectacles.models import Spectacle

Statut = Moderation.StatutModeration


# --- Flux Instagram de l'asso (rendu serveur, dégradation) -----------------


def test_instagram_vide_sans_jeton():
    from django.core.cache import cache
    from django.test import override_settings

    from apps.common.instagram import derniers_posts_instagram

    cache.clear()
    with override_settings(INSTAGRAM_TOKEN=""):
        assert derniers_posts_instagram() == []


def test_instagram_renvoie_les_posts_en_cache():
    from unittest.mock import patch

    from django.core.cache import cache
    from django.test import override_settings

    from apps.common.instagram import derniers_posts_instagram

    cache.clear()
    faux = [{"id": "1", "image": "https://cdn/x.jpg", "permalink": "https://insta/p/1"}]
    with override_settings(INSTAGRAM_TOKEN="jeton-factice"):
        with patch("apps.common.instagram._recuperer", return_value=faux) as mock:
            assert derniers_posts_instagram(8) == faux
            derniers_posts_instagram(8)  # 2e appel : servi par le cache
    assert mock.call_count == 1  # une seule requête réseau


def test_instagram_sert_le_dernier_flux_connu_quand_l_api_tombe():
    """Le flux est récupéré dans le fil de la requête : quand Meta ne répond
    plus, la section d'accueil se vidait pour tout le monde jusqu'au retour de
    l'API. Une copie de la dernière réponse valide, gardée bien plus longtemps
    que le cache courant, fait qu'on montre le flux d'hier plutôt qu'un trou."""
    from unittest.mock import patch

    from django.core.cache import cache
    from django.test import override_settings

    from apps.common.instagram import CLE_CACHE, derniers_posts_instagram

    cache.clear()
    faux = [{"id": "1", "image": "https://cdn/x.jpg", "permalink": "https://insta/p/1"}]
    with override_settings(INSTAGRAM_TOKEN="jeton-factice"):
        with patch("apps.common.instagram._recuperer", return_value=faux):
            assert derniers_posts_instagram(8) == faux

        cache.delete(CLE_CACHE)  # le cache courant expire ; l'API, elle, est tombée
        with patch("apps.common.instagram._recuperer", return_value=[]) as panne:
            assert derniers_posts_instagram(8) == faux

        # Et la panne ne se redemande pas à chaque visiteur : elle est en cache.
        with patch("apps.common.instagram._recuperer", return_value=[]) as encore:
            assert derniers_posts_instagram(8) == faux

    assert panne.call_count == 1
    assert encore.call_count == 0


def test_instagram_normalise_video_utilise_thumbnail():
    from apps.common.instagram import _normaliser

    n = _normaliser(
        {
            "id": "2",
            "media_type": "VIDEO",
            "media_url": "video.mp4",
            "thumbnail_url": "miniature.jpg",
            "permalink": "https://insta/p/2",
            "caption": "Vidéo de répétition",
        }
    )
    assert n["image"] == "miniature.jpg"
    assert n["permalink"] == "https://insta/p/2"
    assert n["legende"] == "Vidéo de répétition"


@pytest.mark.parametrize("depart", [Statut.BROUILLON, Statut.REFUSE, Statut.PROPOSE])
def test_l_auteur_met_en_ligne_et_le_bureau_est_prevenu(db, depart):
    projet = Spectacle.objects.create(titre="N", statut_moderation=depart, motif_refus="Vague.")
    publier_par_auteur(projet)
    projet.refresh_from_db()
    assert projet.statut_moderation == Statut.PUBLIE
    assert projet.motif_refus == ""
    assert projet.date_publication is not None
    assert projet.modifie_apres_publication is True  # à regarder après coup
    assert projet.valide_par is None


def test_l_auteur_retire_sa_fiche_du_site(db):
    projet = Spectacle.objects.create(
        titre="N", statut_moderation=Statut.PUBLIE, modifie_apres_publication=True
    )
    depublier_par_auteur(projet)
    projet.refresh_from_db()
    assert projet.statut_moderation == Statut.BROUILLON
    assert projet.modifie_apres_publication is False
    with pytest.raises(TransitionModerationInvalide):
        depublier_par_auteur(projet)


def test_le_bureau_retire_une_fiche_en_ligne(db):
    bureau = Utilisateur.objects.create_user(username="bureau", password="x")
    projet = Spectacle.objects.create(
        titre="N", statut_moderation=Statut.PUBLIE, modifie_apres_publication=True
    )
    refuser(projet, par=bureau, motif="Date fausse.")
    projet.refresh_from_db()
    assert projet.statut_moderation == Statut.REFUSE
    assert projet.motif_refus == "Date fausse."
    assert projet.modifie_apres_publication is False


def test_publier_une_fiche_deja_en_ligne_est_refuse(db):
    projet = Spectacle.objects.create(titre="En ligne", statut_moderation=Statut.PUBLIE)
    assert not peut_etre_publie_par_auteur(projet)
    with pytest.raises(TransitionModerationInvalide):
        publier_par_auteur(projet)


def test_valider_publie_et_trace_le_valideur(db):
    bureau = Utilisateur.objects.create_user(username="bureau", password="x")
    projet = Spectacle.objects.create(titre="À publier", statut_moderation=Statut.PROPOSE)
    valider(projet, par=bureau)
    projet.refresh_from_db()
    assert projet.statut_moderation == Statut.PUBLIE
    assert projet.valide_par == bureau
    assert projet.date_publication is not None


def test_valider_une_fiche_non_proposee_est_refuse(db):
    projet = Spectacle.objects.create(titre="Brouillon", statut_moderation=Statut.BROUILLON)
    with pytest.raises(TransitionModerationInvalide):
        valider(projet, par=None)


def test_refuser_enregistre_le_motif_et_le_valideur(db):
    bureau = Utilisateur.objects.create_user(username="bureau", password="x")
    projet = Spectacle.objects.create(titre="Incomplet", statut_moderation=Statut.PROPOSE)
    refuser(projet, par=bureau, motif="Synopsis manquant.")
    projet.refresh_from_db()
    assert projet.statut_moderation == Statut.REFUSE
    assert projet.motif_refus == "Synopsis manquant."
    assert projet.valide_par == bureau


def test_refuser_sans_motif_leve_une_erreur(db):
    projet = Spectacle.objects.create(titre="Incomplet", statut_moderation=Statut.PROPOSE)
    with pytest.raises(ValueError):
        refuser(projet, par=None, motif="   ")


def test_signaler_modification_apres_publication_leve_le_drapeau(db):
    projet = Spectacle.objects.create(titre="En ligne", statut_moderation=Statut.PUBLIE)
    signaler_modification_apres_publication(projet)
    projet.refresh_from_db()
    assert projet.modifie_apres_publication is True
    assert projet.statut_moderation == Statut.PUBLIE  # reste publié


def test_signaler_sans_effet_si_non_publie(db):
    projet = Spectacle.objects.create(titre="Brouillon", statut_moderation=Statut.BROUILLON)
    signaler_modification_apres_publication(projet)
    projet.refresh_from_db()
    assert projet.modifie_apres_publication is False


def test_marquer_revu_efface_le_drapeau(db):
    bureau = Utilisateur.objects.create(username="bureau")
    projet = Spectacle.objects.create(
        titre="Revu", statut_moderation=Statut.PUBLIE, modifie_apres_publication=True
    )
    marquer_revu(projet, par=bureau)
    projet.refresh_from_db()
    assert projet.modifie_apres_publication is False
    assert projet.valide_par == bureau


# --- Service de fichier privé ----------------------------------------------


def _document_pdf():
    return Document.objects.create(
        titre="Reçu",
        confidentialite=Document.Confidentialite.PRIVE,
        fichier=SimpleUploadedFile("recu.pdf", b"%PDF-1.4 data", content_type="application/pdf"),
    )


# --- Limitation de débit (PUB-01) -------------------------------------------


def _requete(adresse="203.0.113.7", transmis=None):
    from django.test import RequestFactory

    meta = {"REMOTE_ADDR": adresse}
    if transmis is not None:
        meta["HTTP_X_FORWARDED_FOR"] = transmis
    return RequestFactory().get("/", **meta)


def test_sans_relais_l_en_tete_transmis_est_ignore():
    """Le défaut, et le seul sûr tant que rien n'est devant l'application.

    `X-Forwarded-For` est écrit par le CLIENT. Le lire sans savoir combien de
    relais de confiance se tiennent devant revient à laisser l'attaquant
    choisir son identité à chaque envoi — donc à n'avoir aucune limite, tout
    en croyant en avoir une.
    """
    from apps.common.debit import origine

    assert origine(_requete(transmis="198.51.100.1")) == "203.0.113.7"
    assert origine(_requete()) == "203.0.113.7"


def test_avec_un_relais_on_lit_la_derniere_entree_et_pas_la_premiere(settings):
    """Nginx AJOUTE l'adresse qu'il voit à la fin de ce que le client a envoyé.

    La première entrée est donc celle que le client a écrite lui-même, et la
    dernière celle que notre propre relais a constatée. Lire la première —
    l'erreur habituelle — rendrait la limite contournable par un en-tête.
    """
    from apps.common.debit import origine

    settings.PROXIES_DE_CONFIANCE = 1
    forge = "10.0.0.1, 10.0.0.2"
    assert origine(_requete(transmis=f"{forge}, 198.51.100.9")) == "198.51.100.9"
    # Deux relais (un CDN devant Nginx) : on remonte d'un cran, pas plus.
    settings.PROXIES_DE_CONFIANCE = 2
    assert origine(_requete(transmis=f"{forge}, 198.51.100.9")) == "10.0.0.2"


def test_un_en_tete_trop_court_retombe_sur_l_adresse_du_relais(settings):
    """Une requête directe alors qu'on attend un relais : on ne devine pas.

    Sans ce repli, `maillons[-2]` sur une liste d'un seul élément lèverait, ou
    pire, rendrait la mauvaise entrée.
    """
    from apps.common.debit import origine

    settings.PROXIES_DE_CONFIANCE = 2
    assert origine(_requete(transmis="198.51.100.9")) == "203.0.113.7"


def test_le_compteur_laisse_passer_la_limite_puis_refuse(db):
    from apps.common.debit import oublier, tentative_de_trop

    oublier("essai")
    passages = [tentative_de_trop("essai", limite=3, fenetre=60) for _ in range(5)]
    assert passages == [False, False, False, True, True]


def test_deux_cles_ne_se_partagent_pas_leur_compteur(db):
    from apps.common.debit import tentative_de_trop

    assert tentative_de_trop("a", limite=1, fenetre=60) is False
    assert tentative_de_trop("a", limite=1, fenetre=60) is True
    assert tentative_de_trop("b", limite=1, fenetre=60) is False


def test_le_compteur_ne_stocke_pas_la_cle_en_clair(db):
    """La clé porte une adresse électronique, et le compteur est une ligne en base.

    La conserver en clair serait la conserver quand même, sous un autre nom —
    alors qu'on n'a jamais demandé à la garder.
    """
    from apps.common.debit import tentative_de_trop
    from apps.common.models import CompteurDebit

    tentative_de_trop("motdepasse-adresse:camille@example.org", limite=9, fenetre=60)
    cles = " ".join(CompteurDebit.objects.values_list("empreinte", flat=True))
    assert "camille@example.org" not in cles
    assert cles, "aucune entrée écrite : le contrôle ne regarde rien"


def test_un_afflux_de_cles_distinctes_n_efface_pas_les_compteurs(db):
    """Un cache de base EXPULSE au-delà de `MAX_ENTRIES`, par ORDRE DE CLÉ.

    Les compteurs y ont vécu : au défaut de Django (300), un afflux de 500 clés
    distinctes en remettait 25 sur 40 à zéro, sans bruit. Leur table à eux
    n'efface que des compteurs périmés. Or l'une des clés porte l'adresse visée par « mot de
    passe oublié », que le demandeur choisit librement : inonder devenait un
    moyen d'effacer les limites des autres.

    Ce contrôle mesure la conséquence — des compteurs qui tiennent — et non le
    réglage, qu'on pourrait changer en croyant ne rien casser.
    """
    from apps.common.debit import tentative_de_trop

    temoins = [f"temoin-{i}" for i in range(12)]
    for temoin in temoins:
        assert tentative_de_trop(temoin, limite=1, fenetre=3600) is False

    for n in range(500):
        tentative_de_trop(f"afflux-{n}", limite=99, fenetre=3600)

    survivants = [t for t in temoins if tentative_de_trop(t, limite=1, fenetre=3600)]
    assert len(survivants) == len(temoins), (
        f"{len(temoins) - len(survivants)} compteur(s) effacé(s) par l'afflux : "
        "la limite se contourne en inondant la table"
    )


def test_la_fenetre_tient_jusqu_a_son_terme_et_pas_au_dela(db, monkeypatch):
    """L'horloge AVANCE : c'est ce que les autres contrôles ne faisaient pas.

    Le compteur vivait dans un cache dont `incr` réécrit l'échéance avec la
    durée par défaut : une limite annoncée pour une heure tombait 300 secondes
    après le dernier envoi compté."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.common.debit import tentative_de_trop

    depart = timezone.now()

    def essai(secondes):
        monkeypatch.setattr(
            "apps.common.debit.timezone.now", lambda: depart + timedelta(seconds=secondes)
        )
        return tentative_de_trop("horloge", limite=2, fenetre=3600)

    assert [essai(0), essai(10), essai(20)] == [False, False, True]
    assert essai(20 + 301) is True  # l'ancien compteur était déjà oublié
    assert essai(3599) is True  # et un refus ne prolonge pas la fenêtre…
    assert essai(3600) is False  # …qui se rouvre une heure après le PREMIER envoi


def test_les_compteurs_perimes_sont_purges(db, monkeypatch):
    from datetime import timedelta

    from django.utils import timezone

    from apps.common.debit import tentative_de_trop
    from apps.common.models import CompteurDebit

    tentative_de_trop("ancien", limite=9, fenetre=60)
    demain = timezone.now() + timedelta(days=1, minutes=2)
    monkeypatch.setattr("apps.common.debit.timezone.now", lambda: demain)
    tentative_de_trop("neuf", limite=9, fenetre=60)

    assert CompteurDebit.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_des_envois_simultanes_ne_passent_pas_la_limite():
    """Douze envois au même instant pour une limite de cinq : cinq passent."""
    import threading

    from django.db import connection

    from apps.common.debit import tentative_de_trop

    if connection.vendor != "postgresql":
        pytest.skip("select_for_update est un no-op sur SQLite. Relancer avec TEST_POSTGRES=1.")

    barriere = threading.Barrier(12)
    refus, erreurs = [], []

    def envoyer():
        try:
            barriere.wait(timeout=10)
            refus.append(tentative_de_trop("rafale", limite=5, fenetre=3600))
        except Exception as exc:  # noqa: BLE001 — rapporté par l'assertion
            erreurs.append(exc)
        finally:
            connection.close()

    fils = [threading.Thread(target=envoyer) for _ in range(12)]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join(timeout=30)

    assert erreurs == []
    assert (refus.count(False), refus.count(True)) == (5, 7)


def test_reponse_fichier_prive_sert_le_contenu_en_dev(db):
    """Mode dev (UTILISER_X_ACCEL=False) : Django sert lui-même le flux."""
    document = _document_pdf()
    reponse = reponse_fichier_prive(document.fichier)
    assert b"".join(reponse.streaming_content) == b"%PDF-1.4 data"
    assert reponse["Content-Type"] == "application/pdf"


def test_relacher_un_fichier_prive_n_emet_pas_request_finished(db):
    """Le défaut que seul PostgreSQL montrait, ramené ici.

    `HttpResponse.close()` émet `request_finished`, et Django y branche la
    fermeture des connexions de base. Sous SQLite en mémoire la connexion
    survit — la fermer perdrait la base, qui n'existe que là : la suite locale
    passait donc, et l'intégration continue tombait sur « the connection is
    closed » au POST suivant.

    Ce contrôle ne dépend d'aucun moteur parce qu'il ne regarde pas la
    conséquence — une connexion fermée — mais la CAUSE : le signal. Un défaut
    qu'on ne peut reproduire que sur la machine d'en face est un défaut qu'on
    corrige à l'aveugle.
    """
    from django.core.signals import request_finished

    from conftest import relacher_le_fichier

    document = _document_pdf()
    emissions = []

    def compter(**_):
        emissions.append(1)

    request_finished.connect(compter)
    try:
        relacher_le_fichier(reponse_fichier_prive(document.fichier))
        assert emissions == [], "relâcher le fichier a émis `request_finished`"

        # Témoin : si Django cessait d'émettre le signal en fermant une réponse,
        # l'assertion ci-dessus passerait sans plus rien prouver.
        reponse = reponse_fichier_prive(document.fichier)
        reponse.close()
        assert emissions, (
            "`close()` n'émet plus `request_finished` : ce contrôle ne prouve plus rien"
        )
    finally:
        request_finished.disconnect(compter)


def test_un_fichier_prive_ne_se_met_pas_en_cache_partage(db, settings):
    """Le contrôle des droits a lieu à CHAQUE requête ; un proxy qui garderait
    la réponse la servirait ensuite sans repasser par ce contrôle.

    Les deux chemins sont vérifiés : en production la réponse est vide et c'est
    Nginx qui sert le fichier, mais l'en-tête part quand même de Django."""
    document = _document_pdf()

    reponse = reponse_fichier_prive(document.fichier)
    assert reponse["Cache-Control"] == "private, no-store"
    from conftest import relacher_le_fichier

    relacher_le_fichier(reponse)  # et non `reponse.close()` : voir ce qu'il en dit

    settings.UTILISER_X_ACCEL = True
    settings.X_ACCEL_PREFIXE = "/media-prive/"
    assert reponse_fichier_prive(document.fichier)["Cache-Control"] == "private, no-store"


def test_reponse_fichier_prive_delegue_a_nginx_en_prod(db, settings):
    """Mode prod : réponse vide + en-tête X-Accel-Redirect, le fichier ne
    transite pas par Python (c'est Nginx qui le sert)."""
    settings.UTILISER_X_ACCEL = True
    settings.X_ACCEL_PREFIXE = "/media-prive/"
    document = _document_pdf()
    reponse = reponse_fichier_prive(document.fichier)
    assert reponse.status_code == 200
    assert reponse["X-Accel-Redirect"] == "/media-prive/" + document.fichier.name
    assert reponse.content == b""  # pas de corps : Nginx s'en charge
    assert "attachment" in reponse["Content-Disposition"]


# --- Garde-fou sur les commentaires de gabarit ------------------------------


def test_aucun_gabarit_n_utilise_un_commentaire_court_multiligne():
    """`{# … #}` est MONO-LIGNE. Étalé sur plusieurs lignes, il cesse d'être un
    commentaire : son texte s'affiche en clair, et Django exécute les tags qu'il
    contient. C'est ce qui rendait `500.html` impossible à afficher — la page
    d'erreur elle-même levait une TemplateSyntaxError, en production, au pire
    moment. Le commentaire multi-ligne s'écrit `{% comment %} … {% endcomment %}`.
    """
    import pathlib

    from django.conf import settings

    fautifs = []
    for dossier in settings.TEMPLATES[0]["DIRS"]:
        for gabarit in sorted(pathlib.Path(dossier).rglob("*.html")):
            for numero, ligne in enumerate(gabarit.read_text(encoding="utf-8").splitlines(), 1):
                depart = ligne.find("{#")
                if depart != -1 and "#}" not in ligne[depart:]:
                    fautifs.append(f"{gabarit}:{numero}")

    assert not fautifs, "commentaires courts non fermés sur leur ligne : " + ", ".join(fautifs)


def test_la_page_d_erreur_500_se_rend_sans_contexte():
    """Un 500 survient quand une brique a lâché : la page doit s'afficher avec
    un contexte vide, sans context processor, sans variable. La rendre ici est
    le seul moyen de s'en assurer — aucune vue ne l'appelle en temps normal."""
    from django.template.loader import render_to_string

    html = render_to_string("500.html", {})

    assert "{#" not in html and "{%" not in html  # rien de non interprété
    assert "<html" in html


def test_chaque_reference_static_des_gabarits_pointe_vers_un_fichier_existant():
    """Avec `ManifestStaticFilesStorage`, un `{% static %}` visant un fichier
    absent ne produit plus un lien mort : il lève une erreur AU RENDU, donc un
    500 en production. Le défaut ne se voit qu'en prod, et sur la page qui
    porte la référence — ce test le ramène ici.

    On passe par les finders de Django plutôt que par un chemin en dur : un
    asset peut venir d'une app (admin, treebeard) et pas seulement de
    `front/static`.
    """
    import pathlib
    import re

    from django.conf import settings
    from django.contrib.staticfiles import finders

    fautifs = []
    trouvees = 0
    for dossier in settings.TEMPLATES[0]["DIRS"]:
        for gabarit in sorted(pathlib.Path(dossier).rglob("*.html")):
            texte = gabarit.read_text(encoding="utf-8")
            for reference in re.findall(r"""\{%\s*static\s+["']([^"']+)["']""", texte):
                trouvees += 1
                if finders.find(reference) is None:
                    fautifs.append(f"{gabarit.name} → {reference}")

    assert trouvees >= 8, f"{trouvees} références trouvées : le balayage ne voit plus rien"
    assert not fautifs, "fichiers statiques référencés mais absents : " + ", ".join(fautifs)


def test_le_mot_bureau_ne_designe_jamais_l_espace_d_administration():
    """Dans une association, « le bureau » est un ORGANE — les personnes élues —
    pas un lieu. L'employer comme nom de section faisait lire « Bureau ·
    Finances » comme « les élus · finances ». L'espace s'appelle « Gestion » ;
    « bureau » reste réservé aux personnes (« Équipe du bureau », « transmis au
    bureau », le groupe de permission).

    « Back-office » est écarté pour une autre raison : c'est un anglicisme, et
    la convention du projet est le métier en français. Il désignait d'ailleurs
    le MÊME espace que « Bureau », qui avait donc deux noms.
    """
    import pathlib
    import re

    from django.conf import settings

    fautifs = []
    for dossier in settings.TEMPLATES[0]["DIRS"]:
        for gabarit in sorted(pathlib.Path(dossier).rglob("*.html")):
            texte = gabarit.read_text(encoding="utf-8")
            for numero, ligne in enumerate(texte.splitlines(), 1):
                if re.search(r'page-tete__eyebrow">Bureau\b', ligne):
                    fautifs.append(f"{gabarit.name}:{numero} sur-titre « Bureau »")
                if "Back-office" in ligne:
                    fautifs.append(f"{gabarit.name}:{numero} « Back-office »")
                if re.search(r'<summary class="nav-espace__titre">Bureau<', ligne):
                    fautifs.append(f"{gabarit.name}:{numero} groupe de nav « Bureau »")

    assert not fautifs, "« bureau » employé pour l'ESPACE et non pour l'organe :\n  " + "\n  ".join(
        fautifs
    )


def test_le_sur_titre_nomme_l_espace_ou_l_on_se_trouve():
    """Le sur-titre dit dans quel groupe du rail on est : « Gestion » ou « Mon
    espace ». Les groupes se lisent dans le gabarit du rail, pas dans une liste
    recopiée : en renommer un fait tomber ce test au lieu de laisser des pages
    désigner un groupe disparu."""
    import re

    from django.conf import settings

    front = pathlib.Path(settings.TEMPLATES[0]["DIRS"][0])
    rail = (front / "_nav_espace.html").read_text(encoding="utf-8")
    groupes = re.findall(r'<summary class="nav-espace__titre">([^<]+)</summary>', rail)
    assert groupes == ["Mon espace", "Gestion", "Le site"]

    # Les réglages forment un sous-ensemble à onglets, et les dossiers disent leur espace.
    permis = {
        "backoffice": {"Gestion", "Gestion · Réglages"},
        "espace_membre": {"Mon espace", "Mon espace · Documents"},
    }
    controlees, fautifs = 0, []
    for espace, valeurs in permis.items():
        for gabarit in sorted((front / espace).glob("*.html")):
            for lu in re.findall(
                r'page-tete__eyebrow">([^<]*)</span>', gabarit.read_text(encoding="utf-8")
            ):
                controlees += 1
                if lu not in valeurs and gabarit.name != "dossier_detail.html":
                    fautifs.append(f"{espace}/{gabarit.name} : « {lu} »")
    assert controlees >= 50
    assert not fautifs, fautifs


def test_aucun_ecran_de_gestion_ne_refait_un_lien_vers_la_racine():
    """Neuf écrans de gestion portaient « ← Gestion » vers le tableau de bord.
    Onze écrans comparables n'en portaient pas : ce n'était pas une convention,
    c'était du résidu.

    Le lien est devenu faux le jour où la racine a pris le nom « Vue d'ensemble »,
    et redondant le même jour : sortie des groupes, cette entrée est la seule du
    rail qui ne se replie jamais. C'est le même raisonnement qui a vidé la grille
    « Modules » du tableau de bord et les raccourcis de celui du membre.

    Ce qui reste autorisé, et qui n'est pas la même chose : le retour d'un
    formulaire vers SA liste (« ← Membres », « ← Signataires »). Le rail marque la
    liste, jamais le formulaire — sans ce lien, il n'y a pas de chemin de retour.
    """
    import pathlib
    import re

    from django.conf import settings

    fautifs = []
    for dossier in settings.TEMPLATES[0]["DIRS"]:
        for gabarit in sorted((pathlib.Path(dossier) / "backoffice").glob("*.html")):
            for numero, ligne in enumerate(gabarit.read_text(encoding="utf-8").splitlines(), 1):
                if "←" in ligne and re.search(r"url '(backoffice:tableau_de_bord)'", ligne):
                    fautifs.append(f"{gabarit.name}:{numero} {ligne.strip()[:70]}")

    assert not fautifs, (
        "lien de retour vers la racine, que le rail porte déjà hors groupe :\n  "
        + "\n  ".join(fautifs)
    )


# --- Accessibilité : balayage de toutes les pages sans paramètre -------------
#
# La règle 9 du dépôt (RGAA/WCAG AA) n'avait jamais été mesurée ailleurs qu'à
# l'œil, écran par écran. Ces deux tests parcourent toutes les URL appelables
# sans identifiant — 46 pages pour un membre du bureau — et vérifient deux
# choses qu'un humain ne peut pas tenir à jour de tête.


def _image_temoin(nom: str):
    """Une vraie image JPEG, assez large pour qu'une vignette en soit tirée."""
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    tampon = io.BytesIO()
    Image.new("RGB", (700, 500), (120, 40, 60)).save(tampon, "JPEG")
    return SimpleUploadedFile(nom, tampon.getvalue(), content_type="image/jpeg")


def _ecrans_a_identifiant(membre):
    """Un objet de chaque sorte, et les URL de détail qu'ils ouvrent.

    Sans eux, le balayage ne voyait que les écrans appelables à l'aveugle : 67
    gabarits sur 98. Les fiches publiques — spectacle, événement, membre,
    réservation — n'étaient mesurées par aucun des deux contrôles, alors que ce
    sont les pages qu'un visiteur atteint après les listes.
    """
    from datetime import timedelta

    from django.utils import timezone

    from apps.agenda.models import Evenement, Intervention
    from apps.budget.models import Adhesion, Saison
    from apps.coeur.models import Membre
    from apps.common.models import Moderation
    from apps.documents.models import Dossier
    from apps.facturation.models import Client as ClientFacturation
    from apps.facturation.models import Devis, Facture
    from apps.gouvernance.models import BlocCompteRendu, Reunion, Sujet
    from apps.gouvernance.services import donner_pouvoir
    from apps.medias.models import Media
    from apps.spectacles.models import ImageSpectacle, Spectacle

    publie = Moderation.StatutModeration.PUBLIE
    aujourdhui = timezone.now()

    # De vraies images, et pas des chemins de fantaisie : sans elles, les pages
    # sont rendues SANS aucun `<img>`, et les invariants qui portent dessus —
    # texte alternatif, identifiants — passeraient en ne regardant rien. Assez
    # large pour qu'une vignette en soit tirée, donc pour que le `srcset` existe.
    affiche = Media.objects.create(fichier=_image_temoin("affiche.jpg"), alt="Affiche témoin")
    spectacle = Spectacle.objects.create(
        titre="Spectacle témoin", statut_moderation=publie, affiche=affiche
    )
    spectacle.porteurs.add(membre)
    ImageSpectacle.objects.create(
        spectacle=spectacle,
        media=Media.objects.create(fichier=_image_temoin("galerie.jpg"), alt="Image de galerie"),
    )
    membre.photo = Media.objects.create(fichier=_image_temoin("photo.jpg"), alt="Portrait témoin")
    # Sans vidéo, la fiche publique rend l'état SANS façade : le lien de lecture,
    # son nom accessible et l'encart entier échappaient à tous les balayages.
    # Même raison que l'intervention ci-dessous — un invariant qui ne regarde
    # rien passe toujours.
    membre.video_youtube = "dQw4w9WgXcQ"
    membre.video_titre = "Extrait témoin"
    # Et sa couverture : sans elle, la façade rend sa variante TYPOGRAPHIQUE, et
    # l'image de couverture — son `alt`, son `srcset` — n'est balayée nulle part.
    membre.video_couverture = Media.objects.create(
        fichier=_image_temoin("couverture.jpg"), alt="Couverture témoin"
    )
    membre.save(update_fields=["photo", "video_youtube", "video_titre", "video_couverture"])
    evenement = Evenement.objects.create(
        titre="Événement témoin",
        date_debut=aujourdhui + timedelta(days=5),
        statut_moderation=publie,
        cree_par=membre.user,
        places_max=20,  # sans jauge, la feuille d'inscription publique n'existe pas
        affiche=Media.objects.create(fichier=_image_temoin("evt.jpg"), alt="Affiche d'événement"),
    )
    # Sans cette intervention, la fiche publique du membre rend l'ÉTAT VIDE de
    # ses prochaines participations : la carte de date, elle, n'y paraît jamais.
    # Elle est balayée sur l'agenda, mais pas dans son second emploi — et c'est
    # exactement la façon dont un invariant passe en ne regardant rien.
    Intervention.objects.create(evenement=evenement, membre=membre, role="Comédienne")
    reunion = Reunion.objects.create(
        titre="AG témoin",
        date=aujourdhui,
        type_reunion=Reunion.TypeReunion.AG_ORDINAIRE,
        statut=Reunion.Statut.CONVOQUEE,
    )
    # La fiche d'une réunion porte un champ PAR point d'ordre du jour et trois
    # par bloc de récit : sans un point et un bloc, le balayage passerait sur
    # l'écran le plus dense du bureau sans en voir les champs. Un pouvoir, de
    # même, pour que sa ligne et son bouton de retrait existent.
    Sujet.objects.create(titre="Point témoin", reunion=reunion, statut=Sujet.Statut.ORDRE_DU_JOUR)
    BlocCompteRendu.objects.create(reunion=reunion, texte="Récit témoin")
    donner_pouvoir(
        reunion,
        Membre.objects.create(user=Utilisateur.objects.create(username="mandant-temoin")),
        membre,
        par_le_bureau=True,
    )
    client_fact = ClientFacturation.objects.create(nom="Client témoin")
    facture = Facture.objects.create(client=client_fact, date=aujourdhui.date())
    devis = Devis.objects.create(client=client_fact, date=aujourdhui.date())
    dossier = Dossier.add_root(
        nom="Dossier témoin", proprietaire=membre, espace=Dossier.Espace.PERSO
    )
    saison = Saison.objects.create(nom="2026", date_debut="2026-01-01", date_fin="2026-12-31")
    adhesion = Adhesion.objects.create(membre=membre, saison=saison, montant_verse=10)

    return [
        f"/spectacles/{spectacle.pk}/",
        f"/agenda/{evenement.pk}/",
        f"/agenda/{evenement.pk}/inscription/",
        f"/@{membre.slug}/",
        f"/espace/projets/{spectacle.pk}/",
        f"/espace/evenements/{evenement.pk}/",
        f"/espace/convocations/{reunion.pk}/",
        f"/bureau/gouvernance/reunion/{reunion.pk}/",
        f"/espace/fichiers/{dossier.pk}/",
        f"/bureau/factures/{facture.pk}/",
        f"/bureau/devis/{devis.pk}/",
        f"/bureau/membres/{membre.pk}/",
        f"/bureau/membres/{membre.pk}/apercu/",
        f"/bureau/adhesions/{adhesion.pk}/",
        f"/bureau/evenements/{evenement.pk}/inscriptions/",
        # La page d'erreur est vue par de vrais visiteurs et n'était mesurée par
        # rien. Elle répond 404 : la boucle ne retient que les 200, on la traite
        # donc à part, ci-dessous.
    ]


def _pages_sans_parametre(client):
    """Rend chaque page du site et renvoie (url, html) pour celles qui répondent
    200 en HTML : les URL appelables sans identifiant, PLUS les écrans de détail
    ouverts par `_ecrans_a_identifiant`."""
    from django.contrib.auth.models import Group
    from django.urls import get_resolver

    from apps.coeur.models import Membre, ParametresAssociation, Utilisateur

    ParametresAssociation.objects.get_or_create(pk=1, defaults={"nom": "L'Improliante"})
    utilisateur = Utilisateur.objects.create_user(username="a11y", password="x", is_staff=True)
    membre = Membre.objects.create(
        user=utilisateur, nom="Test", prenom="A11y", visible_sur_site=True
    )
    groupe, _ = Group.objects.get_or_create(name="Bureau")
    utilisateur.groups.add(groupe)
    client.force_login(utilisateur)

    urls = set()
    for motif in get_resolver().url_patterns:
        for sous_motif in getattr(motif, "url_patterns", [motif]):
            chemin = str(getattr(sous_motif, "pattern", ""))
            if "<" in chemin:
                continue
            # Le chemin VIDE est la page d'accueil. Le test l'écartait avec un
            # `if chemin` : la page la plus vue du site n'était mesurée par
            # aucun des deux contrôles, et rien ne le disait.
            urls.add("/" + chemin.lstrip("/"))
    urls |= set(_ecrans_a_identifiant(membre))

    pages = []
    for url in sorted(urls):
        reponse = client.get(url)
        if reponse.status_code == 200 and "html" in reponse.headers.get("Content-Type", ""):
            pages.append((url, reponse.content.decode(errors="replace")))
    erreur = client.get("/url-qui-n-existe-pas/")
    if erreur.status_code == 404 and "html" in erreur.headers.get("Content-Type", ""):
        pages.append(("404", erreur.content.decode(errors="replace")))

    assert len(pages) >= 55, f"{len(pages)} pages rendues : le balayage ne voit plus le site"
    # Un compte global ne dit pas QUOI manque : perdre une page sur quarante-sept
    # passe sous le seuil sans rien déclencher. On nomme donc la page dont
    # l'absence était justement passée inaperçue.
    assert "/" in {url for url, _ in pages}, "la page d'accueil n'est pas dans le balayage"
    return pages


def test_aucune_page_ne_saute_un_niveau_de_titre(client, db):
    """Un lecteur d'écran navigue de titre en titre : un h1 suivi d'un h3 lui
    présente un plan troué.

    Quatre formulaires de fiche étaient dans ce cas. Leurs sections « Affiche »
    et « Galerie » étaient des h3, et le seul h2 de la page était le panneau
    d'accessibilité du châssis — hors <main>, donc au-dessus du formulaire dans
    le plan. Le `<legend>Images</legend>` qui les groupe ne compense pas : un
    legend nomme un groupe de champs, il n'entre pas dans le plan du document.
    """
    import re

    fautives = []
    for url, html in _pages_sans_parametre(client):
        niveaux = [int(n) for n in re.findall(r"<h([1-6])\b", html)]
        for avant, apres in zip(niveaux, niveaux[1:], strict=False):
            if apres > avant + 1:
                fautives.append(f"{url} → h{avant} suivi de h{apres}")
                break

    assert not fautives, "plan de titres troué :\n  " + "\n  ".join(fautives)


def _tailles_de_classe_declarees():
    """`font-size` en rem de chaque classe qui en déclare une, règles de base.

    On ne lit QUE le premier niveau du fichier : ce qui vit sous `@media` ou
    sous `html[data-theme=N]` dépend d'un contexte que cette lecture ne porte
    pas, et le comparer reviendrait à mesurer deux règles qui ne s'appliquent
    jamais ensemble. `clamp()`, `em` et `%` sont ignorés de même — non
    comparables sans le parent ni la largeur de la fenêtre.
    """
    import re

    from django.contrib.staticfiles import finders

    css = pathlib.Path(finders.find("css/site.css")).read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    tailles = {}
    i = 0
    while (ouvre := css.find("{", i)) != -1:
        selecteur = css[i:ouvre].strip()
        profondeur, j = 1, ouvre + 1
        while j < len(css) and profondeur:
            profondeur += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        corps, i = css[ouvre + 1 : j - 1], j
        if selecteur.startswith("@"):
            continue
        declaree = re.search(r"font-size:\s*([\d.]+)rem\s*;", corps)
        if not declaree:
            continue
        for sel in selecteur.split(","):
            if re.fullmatch(r"\.[A-Za-z0-9_-]+", sel.strip()):
                tailles[sel.strip()[1:]] = float(declaree.group(1))
    return tailles


def _plancher_du_h2_global():
    """Le plancher du `clamp()` que porte la règle `h2` nue du CSS.

    Un h2 sans classe dimensionnée n'est pas une inconnue : il vaut au moins ce
    plancher, à toute largeur de fenêtre. Le lire ici plutôt que l'écrire en dur
    fait suivre la mesure si l'échelle des titres bouge.
    """
    import re

    from django.contrib.staticfiles import finders

    css = pathlib.Path(finders.find("css/site.css")).read_text(encoding="utf-8")
    regle = re.search(r"^h2\s*\{[^}]*?font-size:\s*clamp\(\s*([\d.]+)rem", css, re.M)
    assert regle, "la règle `h2 { font-size: clamp(...) }` ne se lit plus dans le CSS"
    return float(regle.group(1))


def test_aucun_titre_de_section_n_est_plus_petit_que_ce_qu_il_groupe(client, db):
    """Le mois de l'agenda était en 1.05rem, les titres d'événements qu'il
    groupe en 1.15rem : le contenu pesait plus lourd que son intitulé.

    Le contrôle du plan des titres ne pouvait pas le voir — la suite h2, h3 est
    régulière, c'est la TAILLE qui contredit le niveau. Un lecteur d'écran s'y
    retrouve ; un lecteur à l'œil balaie la page par corps de texte et lit
    d'abord le titre le plus gros, donc l'événement avant son mois.

    Le h2 et le h3 vivaient dans deux fichiers différents — `agenda_liste.html`
    et l'inclusion `_carte_agenda.html` —, ce qu'aucune lecture de gabarit pris
    isolément ne rapproche. On mesure donc sur les pages rendues.
    """
    import re

    tailles = _tailles_de_classe_declarees()
    assert len(tailles) >= 40, f"{len(tailles)} classes dimensionnées : le CSS se lit mal"
    plancher = _plancher_du_h2_global()

    def mesure(attributs):
        """(libellé, taille) d'un titre — `None` quand on ne peut pas trancher."""
        classes = re.search(r'class="([^"]*)"', attributs)
        noms = classes.group(1).split() if classes else []
        dimensionnees = [nom for nom in noms if nom in tailles]
        # Deux classes dimensionnées sur le même titre : la cascade départage
        # par spécificité puis par ordre DANS LA FEUILLE, que cette lecture ne
        # porte pas. Prendre la dernière de l'attribut serait deviner — et une
        # mesure qui devine juste par hasard ne prouve rien. Aucun titre du site
        # n'est dans ce cas aujourd'hui ; le jour où ça arrive, on veut l'entendre.
        assert len(dimensionnees) <= 1, (
            f"titre portant deux classes dimensionnées ({' '.join(dimensionnees)}) : "
            "la mesure ne peut pas départager, il faut lui apprendre la cascade"
        )
        if not dimensionnees:
            return None, None
        return f".{dimensionnees[0]}", tailles[dimensionnees[0]]

    fautives, compares, comparaisons = [], set(), 0
    for url, html in _pages_sans_parametre(client):
        corps = html.split('<main id="contenu"', 1)[-1].split("</main>", 1)[0]
        ouvert = (None, None)
        for balise, attributs in re.findall(r"<h([23])\b([^>]*)>", corps):
            libelle, taille = mesure(attributs)
            if balise == "2":
                # Un h2 sans classe dimensionnée n'est pas une inconnue : la
                # règle globale lui donne au moins le plancher de son `clamp()`,
                # à toute largeur. Sans ce repli, soixante sections sur soixante
                # et une n'étaient pas mesurées — et la mesure ne comparait
                # qu'une seule paire sur tout le site, celle qu'elle venait de
                # faire corriger.
                #
                # Angle mort assumé : deux règles contextuelles rapetissent des
                # h2 sans classe — `.bloc-form > h2` (1.05rem) et
                # `.espace-grille--avec-nav h2` (plancher 1.15rem). Les lire
                # demanderait de résoudre le DOM, pas des expressions
                # régulières. L'erreur va donc toujours dans le même sens : on
                # surestime ces h2-là, donc on peut MANQUER une inversion,
                # jamais en inventer une.
                ouvert = (libelle or "h2", taille if taille is not None else plancher)
                continue
            if taille is None or ouvert[1] is None:
                # `ouvert[1]` est None tant qu'aucun h2 n'a ouvert de section :
                # un h3 placé avant le premier h2 ne se compare à rien. Le plan
                # des titres l'interdit déjà, mais l'interdit d'un autre test
                # n'est pas une garantie ici — sans ce garde, on planterait.
                continue
            comparaisons += 1
            compares.add(ouvert[0])
            if taille > ouvert[1]:
                fautives.append(
                    f"{url} → h3 {libelle} ({taille}rem) > h2 {ouvert[0]} ({ouvert[1]}rem)"
                )

    # Deux témoins, parce qu'ils ne disent pas la même chose : le nom garde le
    # cas qui a motivé la mesure, le nombre garde le reste du site. Le nom
    # d'abord : quand les deux tombent, c'est lui qui nomme ce qui a bougé.
    assert ".agenda-mois__titre" in compares, (
        "la paire mois / carte de l'agenda n'est plus comparée — le contrôle "
        f"passerait à côté du cas qui l'a motivé (comparé : {sorted(compares)})"
    )
    assert comparaisons >= 8, (
        f"{comparaisons} paire(s) comparée(s) : la mesure ne regarde presque plus "
        "rien du reste du site"
    )
    assert not fautives, "titre de section plus petit que son contenu :\n  " + "\n  ".join(
        sorted(set(fautives))
    )


def test_chaque_champ_de_formulaire_a_un_nom_accessible(client, db):
    """Un champ sans label s'annonce « zone de saisie, vide ».

    Les quatre champs d'une ligne de facture étaient dans ce cas : l'en-tête de
    colonne renseigne l'œil, jamais le lecteur d'écran. C'était sur l'écran qui
    porte la contrainte légale de numérotation.

    Trois formes de nom sont acceptées, et la deuxième avait d'abord manqué à ce
    contrôle — un `<label>` qui ENVELOPPE son champ est valide et n'a pas de
    `for` : sans elle, la mesure inventait des fautes là où il n'y en avait pas.
    """
    import re

    fautives = []
    for url, html in _pages_sans_parametre(client):
        corps = html.split('<main id="contenu"', 1)[-1].split("</main>", 1)[0]
        explicites = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', html))
        enveloppants = set()
        for bloc in re.findall(r"<label\b(?![^>]*\bfor=)[^>]*>(.*?)</label>", html, re.S):
            enveloppants |= set(re.findall(r'\bid="([^"]+)"', bloc))

        nus = []
        for champ in re.findall(r"<(?:input|select|textarea)\b[^>]*>", corps):
            if re.search(r'type="(hidden|submit|button|image)"', champ):
                continue
            if re.search(r"aria-label", champ):
                continue
            identifiant = re.search(r'\bid="([^"]+)"', champ)
            if identifiant and (
                identifiant.group(1) in explicites or identifiant.group(1) in enveloppants
            ):
                continue
            nus.append(identifiant.group(1) if identifiant else champ[:50])
        if nus:
            fautives.append(f"{url} → {', '.join(nus[:4])}")

    assert not fautives, "champ sans nom accessible :\n  " + "\n  ".join(fautives)


def test_aucune_reference_aria_ne_pointe_dans_le_vide(client, db):
    """Un `aria-describedby` vers un id absent est ignoré SANS BRUIT : l'aide
    s'affiche à l'écran et ne s'annonce jamais. Rien ne casse, rien ne prévient.

    Le dépôt portait deux conventions concurrentes. Django ≥ 5 pose lui-même
    l'attribut vers `<id>_helptext`, et vers `<id>_error` dès qu'un champ est en
    erreur ; un mixin maison le posait vers `<id>_aide`. Les formulaires qui
    passaient par le mixin étaient corrects, les autres pointaient dans le vide —
    dont l'inscription à un événement, publique, et la création d'une adhésion.
    Et personne ne rendait d'id sur les messages d'erreur, donc l'association
    manquait précisément là où elle sert : après un refus de validation.
    """
    import re

    pendantes = []
    for url, html in _pages_sans_parametre(client):
        presents = set(re.findall(r'\bid="([^"]+)"', html))
        for attribut in ("aria-describedby", "aria-labelledby", "aria-controls"):
            for valeur in re.findall(rf'{attribut}="([^"]+)"', html):
                for cible in valeur.split():
                    if cible not in presents:
                        pendantes.append(f"{url} → {attribut}={cible}")

    assert not pendantes, "référence aria dans le vide :\n  " + "\n  ".join(
        sorted(set(pendantes))[:15]
    )


def test_aucune_page_ne_porte_deux_fois_le_meme_identifiant(client, db):
    """Un id dupliqué casse `label for` — le clic met le focus dans le premier
    champ portant l'id, pas celui qu'on visait — et rend toute référence aria
    ambiguë.

    La page « Fichiers » était dans ce cas : elle inclut le même formulaire de
    création de dossier une fois par branche, et chaque copie rendait les mêmes
    `id_nom` et `id_description`.
    """
    import re
    from collections import Counter

    fautives = []
    for url, html in _pages_sans_parametre(client):
        # Aucune exception, y compris pour les gabarits `__prefix__` des
        # formsets : j'en avais posé une par précaution, et le test passe sans
        # elle. Elle écartait du calcul toute balise contenant `__prefix__`,
        # donc une vraie duplication qui s'y trouverait serait passée
        # inaperçue — pour couvrir un cas que le dépôt ne produit pas.
        doubles = [i for i, n in Counter(re.findall(r'\bid="([^"]+)"', html)).items() if n > 1]
        if doubles:
            fautives.append(f"{url} → {', '.join(sorted(doubles)[:4])}")

    assert not fautives, "identifiant rendu deux fois :\n  " + "\n  ".join(fautives)


def test_chaque_bouton_et_lien_a_un_nom_accessible(client, db):
    """Un contrôle réduit à une icône s'annonce « bouton » : un lecteur d'écran
    ne lit pas un pictogramme. Le nom peut venir du texte, d'un `aria-label` ou
    d'un `title` — l'`<svg aria-hidden>` du dépôt, lui, est muet par construction.
    """
    import re

    muets = []
    for url, html in _pages_sans_parametre(client):
        corps = html.split('<main id="contenu"', 1)[-1].split("</main>", 1)[0]
        for balise, contenu in re.findall(
            r"<(?:button|a)\b([^>]*)>(.*?)</(?:button|a)>", corps, re.S
        ):
            texte = re.sub(r"<[^>]+>", "", contenu).strip()
            if texte or re.search(r'aria-label(?:ledby)?="[^"]+"|title="[^"]+"', balise):
                continue
            muets.append(f"{url} → {balise.strip()[:60]}")

    assert not muets, "contrôle sans nom accessible :\n  " + "\n  ".join(sorted(set(muets))[:10])


def test_chaque_image_rendue_porte_un_texte_alternatif(client, db):
    """Règle 2 du dépôt : « pas de média sans alt ».

    Le modèle l'impose à l'envoi, mais rien ne garantissait que le GABARIT le
    rende : un `<img>` sans attribut `alt` du tout est annoncé par son nom de
    fichier, ce qui est pire que rien. Un `alt=""` reste valide et voulu — une
    image redondante avec le texte voisin ne doit PAS être annoncée deux fois —,
    donc le contrôle porte sur la présence de l'attribut, pas sur son contenu."""
    import re

    sans_alt = []
    for url, html in _pages_sans_parametre(client):
        corps = html.split('<main id="contenu"', 1)[-1].split("</main>", 1)[0]
        for balise in re.findall(r"<img\b[^>]*>", corps):
            if not re.search(r"\balt=", balise):
                sans_alt.append(f"{url} → {balise[:70]}")

    assert not sans_alt, "image sans attribut alt :\n  " + "\n  ".join(sorted(set(sans_alt))[:10])


def test_un_champ_refuse_relie_ses_messages_sans_dupliquer_d_identifiant():
    """L'état que le balayage ne visite PAS : un formulaire refusé.

    Django référence `<id>_error` dès qu'un champ porte une erreur. Le gabarit
    doit donc rendre cet id, UNE seule fois quel que soit le nombre de messages
    — deux spans le portant chacun rendraient la référence ambiguë — et laisser
    les messages s'empiler plutôt que se lire comme une seule phrase.
    """
    import re

    from django import forms
    from django.template.loader import render_to_string

    class FormulaireEprouve(forms.Form):
        code = forms.CharField(help_text="Trois lettres.")

        def clean_code(self):
            raise forms.ValidationError(["Première raison.", "Seconde raison."])

    formulaire = FormulaireEprouve(data={"code": "x"})
    assert not formulaire.is_valid()
    html = render_to_string("_champ.html", {"field": formulaire["code"]})

    cibles = set()
    for valeur in re.findall(r'aria-describedby="([^"]+)"', html):
        cibles |= set(valeur.split())
    assert "id_code_error" in cibles, f"l'erreur n'est pas reliée au champ : {cibles}"
    assert "id_code_helptext" in cibles, "l'aide cesse d'être reliée quand le champ est refusé"

    ids = re.findall(r'\bid="([^"]+)"', html)
    assert ids.count("id_code_error") == 1, f"id d'erreur rendu {ids.count('id_code_error')} fois"
    for cible in cibles:
        assert cible in ids, f"référence dans le vide : {cible}"

    assert html.count('class="champ__erreur"') == 2, "les deux messages ne sont plus deux blocs"


# --- Confort de lecture : le panneau ne touche qu'à ses classes (VIT-4) ------


def test_le_cookie_de_confort_est_relu_contre_une_liste_fermee(client, db):
    """Le cookie `a11y` est rendu sur `<html>` par le serveur. Il se fabrique à
    la main : ce qu'il annonce est vérifié, pas recopié. Django échappe déjà
    l'attribut — ce qui est en jeu ici, c'est de poser sur `<html>` une classe
    du site que le confort n'a aucune raison de porter."""
    client.cookies["a11y"] = "sombre classe-inventee txt-grand sombre"
    corps = client.get("/").content.decode()

    assert 'class="sombre txt-grand"' in corps  # connues, dans l'ordre, sans doublon
    assert "classe-inventee" not in corps


def test_les_deux_listes_de_confort_ne_divergent_pas():
    """Le serveur rend les classes, le script les bascule : deux listes, une
    règle. Une divergence ne se verrait pas — la page continuerait de
    s'afficher, en perdant simplement un réglage au premier clic."""
    import re

    from apps.common.context_processors import CLASSES_CONFORT

    source = pathlib.Path("front/static/js/accessibilite.js").read_text(encoding="utf-8")
    bloc = re.search(r"var CLASSES_CONFORT = \[(.*?)\];", source, re.DOTALL)
    assert bloc, "la liste fermée a disparu du script"
    cote_navigateur = tuple(re.findall(r'"([^"]+)"', bloc.group(1)))

    assert cote_navigateur == CLASSES_CONFORT


def test_le_script_de_confort_ne_reecrit_jamais_l_attribut_class():
    """Le défaut que le guide de refonte signalait : `setAttribute("class", …)`
    écrase TOUT ce que `<html>` porte. Rien ne cassait tant que le thème passait
    par `data-theme` et que rien d'autre ne posait de classe — poser un thème
    artiste en classe suffisait à le faire disparaître au premier réglage.
    L'invariant tient la porte fermée pour la suite."""
    source = pathlib.Path("front/static/js/accessibilite.js").read_text(encoding="utf-8")
    assert 'setAttribute("class"' not in source
    assert "classList.toggle" in source


# --- Téléphone et clavier : ce que les gabarits et la feuille doivent tenir ----


def _gabarits():
    from pathlib import Path

    from django.conf import settings

    racine = Path(settings.BASE_DIR) / "front" / "templates"
    return [(str(f.relative_to(racine)), f.read_text()) for f in sorted(racine.rglob("*.html"))]


def test_un_tableau_lu_en_fiches_nomme_chaque_valeur():
    """Sous 48rem, l'en-tête d'un `tableau--fiches` disparaît : sans
    `data-label`, une cellule deviendrait un chiffre ou un mot sans légende."""
    import re

    vus, muettes = 0, []
    for nom, html in _gabarits():
        for tableau in re.findall(r'<table class="[^"]*tableau--fiches.*?</table>', html, re.S):
            vus += 1
            corps = re.search(r"<tbody.*?</tbody>", tableau, re.S).group()
            for ligne in re.findall(r"<tr.*?</tr>", corps, re.S):
                # La première cellule sert de titre à la fiche ; une branche
                # `{% else %}` peut l'écrire deux fois.
                cellules = [c for c in re.findall(r"<td[^>]*>", ligne) if "colspan" not in c]
                sans = [c for c in cellules if "data-label" not in c]
                attendu = 2 if nom.endswith("facturation.html") else 1
                if len(sans) > attendu:
                    muettes.append(f"{nom} → {sans}")
    assert vus >= 15
    assert not muettes, "\n".join(muettes)


def test_un_tableau_sans_lien_ni_champ_se_fait_defiler_au_clavier():
    """Une zone qui défile sans rien de focalisable dedans est hors d'atteinte
    au clavier : le conteneur doit alors prendre le focus, et se nommer."""
    import re

    fautifs = []
    for nom, html in _gabarits():
        for ouverture, contenu in re.findall(
            r'(<div class="tableau-wrap"[^>]*>)(.*?)</table>', html, re.S
        ):
            if re.search(r"<(a|button|input|select)\b|\{% include", contenu):
                continue
            if 'tabindex="0"' not in ouverture or "aria-label=" not in ouverture:
                fautifs.append(nom)
    assert not fautifs, fautifs


def test_aucun_texte_de_la_feuille_ne_descend_sous_12_pixels():
    import re
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "front/static/css/site.css").read_text()
    petits = [t for t in re.findall(r"font-size:\s*(0?\.\d+)rem", css) if float(t) < 0.75]
    assert not petits, petits


def test_les_ecrans_vouvoient():
    import re

    fautifs = []
    for nom, html in _gabarits():
        texte = re.sub(
            r"\{% comment %\}.*?\{% endcomment %\}|\{#.*?#\}|<!--.*?-->", "", html, flags=re.S
        )
        fautifs += [
            f"{nom} : {m}" for m in re.findall(r"(?<![\w-])(?:tu|ton|tes)(?![\w-])", texte, re.I)
        ]
    assert not fautifs, fautifs
