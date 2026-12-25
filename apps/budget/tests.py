"""Tests du domaine budget : émission des reçus fiscaux.

Le rendu PDF (WeasyPrint) est systématiquement remplacé par un faux moteur :
les tests valident la numérotation, le snapshot et la mise en cache, pas la
mise en page PDF.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from apps.budget import graphiques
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
    donnees_depuis_adhesion,
    emettre_recu,
    pdf_de_recu,
    resume_cotisations,
    supprimer_adhesion,
    tresorerie,
)
from apps.coeur.models import Membre, Signataire, Utilisateur


def _membre(username="alice"):
    user = Utilisateur.objects.create_user(username=username, password="x")
    return Membre.objects.create(user=user)


def _emettre(**extra):
    donnees = {
        "type_versement": RecuFiscal.TypeVersement.DON,
        "montant": Decimal("50.00"),
        "date_versement": date(2026, 3, 1),
        "donateur_nom": "Jean Dupont",
    }
    donnees.update(extra)
    return emettre_recu(**donnees)


def test_emettre_recu_numerote_sans_trou(db):
    r1 = _emettre(date_emission=date(2026, 5, 1))
    r2 = _emettre(date_emission=date(2026, 6, 1))
    assert r1.numero == "R2026-0001"
    assert r2.numero == "R2026-0002"


def test_numerotation_repart_a_chaque_annee(db):
    r2026 = _emettre(date_emission=date(2026, 12, 31))
    r2027 = _emettre(date_emission=date(2027, 1, 1))
    assert r2026.numero == "R2026-0001"
    assert r2027.numero == "R2027-0001"


def test_emettre_recu_fige_le_snapshot(db):
    recu = _emettre(montant=Decimal("120.00"), donateur_nom="Marie Martin")
    assert recu.montant == Decimal("120.00")
    assert recu.donateur_nom == "Marie Martin"
    assert recu.type_versement == RecuFiscal.TypeVersement.DON


# --- Suppression d'une adhésion (point 6 de l'inventaire ARCH-01) -----------
#
# Décision de l'association, 13 septembre 2026 : une adhésion qui porte un reçu
# fiscal émis ne se supprime pas. Le reçu survivait à la suppression — les liens
# sont en SET_NULL — mais il cessait de dire quelle cotisation il couvre, et rien
# ne le signalait : le seul garde-fou était un `confirm()` de navigateur qui ne
# parlait pas des reçus.


def _adhesion_payee(montant="30.00", username="alice"):
    return Adhesion.objects.create(
        membre=_membre(username),
        saison=Saison.objects.create(nom=f"saison-{username}"),
        statut=Adhesion.Statut.PAYEE,
        montant_verse=Decimal(montant),
    )


def test_une_adhesion_dont_un_recu_est_issu_ne_se_supprime_pas(db):
    """`RecuFiscalAdmin` refuse déjà qu'on touche aux rattachements d'un reçu ;
    la suppression de l'adhésion le faisait par l'autre bout."""
    adhesion = _adhesion_payee()
    recu = _emettre(adhesion=adhesion, membre=adhesion.membre, montant=Decimal("30.00"))

    with pytest.raises(AdhesionAvecRecu) as refus:
        supprimer_adhesion(adhesion)

    assert recu.numero in str(refus.value)  # le message nomme la pièce
    assert Adhesion.objects.filter(pk=adhesion.pk).exists()


def test_une_adhesion_sans_recu_se_supprime(db):
    adhesion = _adhesion_payee()

    supprimer_adhesion(adhesion)

    assert not Adhesion.objects.filter(pk=adhesion.pk).exists()


def test_une_transaction_liee_n_empeche_pas_la_suppression(db):
    """Décision assumée : une écriture budgétaire est interne à l'association,
    elle n'est partie chez personne. Elle est détachée, comme avant."""
    adhesion = _adhesion_payee()
    categorie = Categorie.objects.create(nom="Cotisations")
    ecriture = Transaction.objects.create(
        libelle="Cotisation Alice",
        type_flux=Transaction.TypeFlux.RECETTE,
        montant=Decimal("30.00"),
        date=date(2026, 3, 1),
        categorie=categorie,
        adhesion=adhesion,
    )

    supprimer_adhesion(adhesion)

    ecriture.refresh_from_db()
    assert ecriture.adhesion_id is None


def test_admin_une_adhesion_avec_recu_ne_se_supprime_pas(db, rf):
    from django.contrib import admin as django_admin

    adhesion = _adhesion_payee()
    modele = django_admin.site.get_model_admin(Adhesion)
    requete = rf.get("/admin/")
    requete.user = Utilisateur.objects.create_superuser(username="root", password="x")

    assert modele.has_delete_permission(requete, adhesion) is True

    _emettre(adhesion=adhesion, membre=adhesion.membre, montant=Decimal("30.00"))

    assert modele.has_delete_permission(requete, adhesion) is False


def test_donnees_depuis_adhesion(db):
    membre = _membre()
    saison = Saison.objects.create(nom="2025-2026")
    adhesion = Adhesion.objects.create(
        membre=membre,
        saison=saison,
        statut=Adhesion.Statut.PAYEE,
        montant_verse=Decimal("30.00"),
        date=date(2025, 9, 15),
    )
    donnees = donnees_depuis_adhesion(adhesion)
    assert donnees["montant"] == Decimal("30.00")
    assert donnees["type_versement"] == RecuFiscal.TypeVersement.COTISATION
    assert donnees["date_versement"] == date(2025, 9, 15)
    assert str(membre) in donnees["donateur_nom"]


def test_donnees_depuis_adhesion_adherent_sans_compte(db):
    """Un adhérent sans compte de connexion peut recevoir un reçu : le nom du
    donateur vient de la fiche (identité propre, pas d'un compte)."""
    membre = Membre.objects.create(prenom="Nina", nom="Roche")  # aucun user
    saison = Saison.objects.create(nom="2025-2026")
    adhesion = Adhesion.objects.create(
        membre=membre, saison=saison, statut=Adhesion.Statut.PAYEE, montant_verse=Decimal("20")
    )
    donnees = donnees_depuis_adhesion(adhesion)
    assert donnees["donateur_nom"] == "Nina Roche"


def test_assurer_pdf_rend_une_seule_fois(db, monkeypatch):
    appels = []

    def faux_rendu(html, *, base_url=None):
        appels.append(html)
        return b"%PDF-1.4 faux"

    monkeypatch.setattr("apps.common.pdf.html_vers_pdf", faux_rendu)

    recu = _emettre()
    assurer_pdf_recu(recu)
    assert recu.fichier  # le PDF a été créé et mis en cache
    assurer_pdf_recu(recu)  # 2e appel : le fichier existe déjà, pas de re-rendu
    assert len(appels) == 1
    assert recu.fichier.open("rb").read().startswith(b"%PDF")


# --- Le reçu émis est une pièce figée ---------------------------------------
#
# Le donateur et le montant sont déjà recopiés dans le reçu à l'émission. Le
# BÉNÉFICIAIRE, lui, est lu au moment du rendu : tant que le PDF n'était produit
# qu'au premier téléchargement, renommer l'association changeait une pièce déjà
# émise. Même traitement que la facture.


def test_le_pdf_du_recu_est_fige_des_l_emission(
    db, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.coeur.models import ParametresAssociation

    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    params = ParametresAssociation.load()
    # Un nom sans apostrophe : le gabarit l'échapperait (`&#x27;`) et la
    # recherche dans le HTML rendu échouerait pour une raison sans rapport.
    params.nom = "Association Improliante"
    params.save()

    with django_capture_on_commit_callbacks(execute=True):
        recu = _emettre()

    params.nom = "Troupe renommée"
    params.save()
    recu.refresh_from_db()
    assurer_pdf_recu(recu)  # ne rend rien : le fichier existe déjà

    contenu = recu.fichier.open("rb").read().decode()
    assert "Association Improliante" in contenu
    assert "Troupe renommée" not in contenu


def test_sans_moteur_pdf_l_emission_du_recu_tient(
    db, monkeypatch, django_capture_on_commit_callbacks
):
    """Le numéro est légalement attribué même si le rendu échoue ; le PDF
    retombe alors sur le premier téléchargement, comme avant."""
    from apps.common.pdf import RenduPDFIndisponible

    def moteur_absent(html, *, base_url=None):
        raise RenduPDFIndisponible("pas de moteur")

    monkeypatch.setattr("apps.common.pdf.html_vers_pdf", moteur_absent)

    with django_capture_on_commit_callbacks(execute=True):
        recu = _emettre()

    recu.refresh_from_db()
    assert recu.numero == "R2026-0001"
    assert not recu.fichier


def test_deux_premiers_telechargements_du_recu_ne_rendent_qu_une_fois(db, monkeypatch):
    """Deux requêtes parties d'un reçu encore sans PDF : la seconde ne remplace
    pas le fichier archivé par la première."""
    rendus = []
    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf",
        lambda html, *, base_url=None: rendus.append(html) or b"%PDF-1.4",
    )
    recu = _emettre()  # sans commit : pas encore de PDF
    requete_a = RecuFiscal.objects.get(pk=recu.pk)
    requete_b = RecuFiscal.objects.get(pk=recu.pk)

    assurer_pdf_recu(requete_a)
    assurer_pdf_recu(requete_b)

    assert len(rendus) == 1
    assert requete_b.fichier.name == requete_a.fichier.name


def test_le_cerfa_fige_et_le_cerfa_vivant_coincident_a_l_emission(db, monkeypatch):
    """Même garde-fou que pour la facture : à l'émission, l'instantané doit dire
    exactement ce que disent les données vivantes. Ce que le Cerfa affiche et que
    l'instantané ignore serait perdu à la reconstruction."""
    from django.template.loader import render_to_string

    from apps.coeur.models import ParametresAssociation

    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    params = ParametresAssociation.load()
    for champ, valeur in {
        "nom": "Association Improliante",
        "objet": "théâtre d'improvisation",
        "adresse": "3 rue des Arts",
        "code_postal": "75011",
        "ville": "Paris",
        "numero_rna": "W123456789",
        "numero_siret": "12345678900011",
        "article_cgi": "200",
    }.items():
        setattr(params, champ, valeur)
    params.save()
    signataire = Signataire.objects.create(nom="Alice Martin", qualite="Présidente")
    recu = _emettre(
        signataire=signataire,
        donateur_adresse="1 place du Théâtre",
        donateur_code_postal="69001",
        donateur_ville="Lyon",
    )
    recu.refresh_from_db()

    fige = pdf_de_recu(recu).decode()
    vivant = render_to_string(
        "recu/cerfa.html",
        {"recu": recu, "asso": ParametresAssociation.load(), "apercu": False},
    )

    assert fige == vivant


def test_l_emission_fige_le_beneficiaire_du_recu(db):
    """Le donateur est déjà recopié dans les colonnes ; le bénéficiaire, lui,
    vivait dans les paramètres de l'association."""
    from apps.coeur.models import ParametresAssociation

    params = ParametresAssociation.load()
    params.nom = "Association Improliante"
    params.save()

    recu = _emettre()

    recu.refresh_from_db()
    assert recu.instantane["emetteur"]["nom"] == "Association Improliante"


def test_un_cerfa_perdu_se_regenere_a_l_identique(
    db, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.coeur.models import ParametresAssociation

    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    params = ParametresAssociation.load()
    params.nom = "Association Improliante"
    params.save()
    with django_capture_on_commit_callbacks(execute=True):
        recu = _emettre()

    recu.refresh_from_db()
    recu.fichier.delete(save=True)  # sinistre : le Cerfa archivé a disparu
    params.nom = "Troupe renommée"
    params.save()

    assurer_pdf_recu(recu)

    contenu = recu.fichier.open("rb").read().decode()
    assert "Association Improliante" in contenu
    assert "Troupe renommée" not in contenu


def test_un_second_recu_pour_la_meme_adhesion_est_refuse_par_le_service(db):
    """Le garde-fou « un versement = un reçu » vivait dans la vue : un double
    clic passait à côté, et l'admin comme le shell l'ignoraient."""
    from apps.budget.services import RecuDejaEmis

    membre = _membre()
    saison = Saison.objects.create(nom="2025-2026")
    adhesion = Adhesion.objects.create(
        membre=membre, saison=saison, statut=Adhesion.Statut.PAYEE, montant_verse=Decimal("40")
    )

    _emettre(adhesion=adhesion, membre=membre, montant=Decimal("30.00"))
    with pytest.raises(RecuDejaEmis):
        _emettre(adhesion=adhesion, membre=membre, montant=Decimal("30.00"))

    assert RecuFiscal.objects.filter(adhesion=adhesion).count() == 1


def test_admin_un_recu_emis_est_intouchable(db, rf):
    """Une pièce légale ne se retouche ni ne se supprime — pas même le
    rattachement comptable, qui change ce que le registre raconte."""
    from django.contrib import admin

    recu = _emettre()
    requete = rf.get("/admin/")
    requete.user = Utilisateur.objects.create_superuser(username="admin", password="x")
    modele_admin = admin.site.get_model_admin(RecuFiscal)

    figes = set(modele_admin.get_readonly_fields(requete, recu))
    attendus = {
        "type_versement",
        "forme",
        "donateur_adresse",
        "donateur_code_postal",
        "donateur_ville",
        "membre",
        "adhesion",
        "transaction",
        "signataire",
    }
    assert attendus <= figes
    assert not modele_admin.has_delete_permission(requete, recu)


def test_cerfa_utilise_le_signataire_choisi(db, monkeypatch):
    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    sig = Signataire.objects.create(nom="Alice Martin", qualite="Présidente")
    recu = _emettre(signataire=sig)
    html = pdf_de_recu(recu).decode()
    assert "Alice Martin" in html


def test_cerfa_sans_image_reserve_la_place_pour_signer_a_la_main(db, monkeypatch):
    """Signataire sans fac-similé : le Cerfa imprime nom et qualité — ce que la
    forme exige — et laisse la hauteur d'une signature entre les deux."""
    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    sig = Signataire.objects.create(nom="Alice Martin", qualite="Présidente")
    html = pdf_de_recu(_emettre(signataire=sig)).decode()
    assert "Alice Martin" in html and "Présidente" in html
    assert '<div class="signature__espace">' in html
    assert "<img" not in html


def test_cerfa_avec_image_ne_reserve_pas_d_espace_vide(db, monkeypatch):
    from django.core.files.uploadedfile import SimpleUploadedFile

    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    sig = Signataire.objects.create(
        nom="Alice Martin",
        qualite="Présidente",
        signature_image=SimpleUploadedFile("sig.png", b"\x89PNG\r\n\x1a\n", "image/png"),
    )
    html = pdf_de_recu(_emettre(signataire=sig)).decode()
    assert "data:image/png;base64," in html
    assert '<div class="signature__espace">' not in html


def test_cerfa_sans_signataire_n_imprime_aucun_bloc_signature(db, monkeypatch):
    """Un seul chemin depuis la fusion des deux mécanismes : le signataire de la
    pièce. Sans lui, pas de bloc — plutôt qu'un nom en toutes lettres venu des
    paramètres, sans qualité vérifiable ni signature."""
    monkeypatch.setattr(
        "apps.common.pdf.html_vers_pdf", lambda html, *, base_url=None: html.encode()
    )
    recu = _emettre()  # sans signataire choisi
    html = pdf_de_recu(recu).decode()
    assert "Fait à" in html  # le bloc existe...
    assert "Signature" not in html  # ...mais reste vide de signataire


# --- Bilan par catégorie ----------------------------------------------------


def _transaction(saison, categorie, type_flux, statut, montant):
    return Transaction.objects.create(
        saison=saison,
        categorie=categorie,
        type_flux=type_flux,
        statut=statut,
        libelle="x",
        montant=Decimal(montant),
        date=date(2026, 3, 1),
    )


def test_bilan_ventile_par_categorie_et_statut(db):
    saison = Saison.objects.create(nom="2025-2026")
    subventions = Categorie.objects.create(nom="Subventions")
    materiel = Categorie.objects.create(nom="Matériel")

    _transaction(
        saison, subventions, Transaction.TypeFlux.RECETTE, Transaction.Statut.PREVU, "1000"
    )
    _transaction(
        saison, subventions, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "800"
    )
    _transaction(saison, materiel, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "300")
    _transaction(saison, materiel, Transaction.TypeFlux.DEPENSE, Transaction.Statut.REALISE, "250")

    bilan = bilan_par_categorie(saison)
    lignes = {ligne["categorie"]: ligne for ligne in bilan["lignes"]}

    assert lignes["Subventions"]["recette_prevu"] == Decimal("1000")
    assert lignes["Subventions"]["recette_realise"] == Decimal("800")
    assert lignes["Matériel"]["depense_prevu"] == Decimal("300")
    assert lignes["Matériel"]["solde_realise"] == Decimal("-250")

    totaux = bilan["totaux"]
    assert totaux["recette_realise"] == Decimal("800")
    assert totaux["depense_realise"] == Decimal("250")
    assert totaux["solde_realise"] == Decimal("550")  # 800 − 250
    assert totaux["solde_prevu"] == Decimal("700")  # 1000 − 300


def test_bilan_regroupe_les_sans_categorie(db):
    saison = Saison.objects.create(nom="2025-2026")
    _transaction(saison, None, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "50")
    bilan = bilan_par_categorie(saison)
    assert bilan["lignes"][0]["categorie"] == "Sans catégorie"
    assert bilan["totaux"]["recette_realise"] == Decimal("50")


def test_bilan_ignore_les_autres_saisons(db):
    saison = Saison.objects.create(nom="2025-2026")
    autre = Saison.objects.create(nom="2024-2025")
    _transaction(autre, None, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "999")
    bilan = bilan_par_categorie(saison)
    assert bilan["lignes"] == []
    assert bilan["totaux"]["recette_realise"] == Decimal("0.00")


def test_classeur_bilan_produit_un_xlsx_avec_les_donnees(db):
    from io import BytesIO

    from openpyxl import load_workbook

    saison = Saison.objects.create(nom="2025-2026")
    subventions = Categorie.objects.create(nom="Subventions")
    _transaction(
        saison, subventions, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "800"
    )

    contenu = classeur_bilan(saison)
    assert contenu[:2] == b"PK"  # un .xlsx est une archive ZIP

    feuille = load_workbook(BytesIO(contenu)).active
    lignes = list(feuille.iter_rows(values_only=True))
    assert lignes[0][0] == "Catégorie"  # en-tête
    assert lignes[1][0] == "Subventions"
    assert lignes[1][2] == 800.0  # recettes réalisées
    assert lignes[-1][0] == "Total"  # ligne de totaux en dernier


def test_tresorerie_ajoute_le_reste_a_realiser_au_solde(db):
    saison = Saison.objects.create(nom="2025-2026")
    cat = Categorie.objects.create(nom="Général")
    solde = SoldeTresorerie.charger()
    solde.montant = Decimal("1000.00")
    solde.save()
    _transaction(saison, cat, Transaction.TypeFlux.RECETTE, Transaction.Statut.PREVU, "300")
    _transaction(saison, cat, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "100")
    _transaction(saison, cat, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "120")

    t = tresorerie(saison)
    assert t["solde_pointe"] == Decimal("1000.00")
    assert t["reste_a_encaisser"] == Decimal("200.00")  # 300 prévu − 100 réalisé
    assert t["reste_a_decaisser"] == Decimal("120.00")  # 120 prévu − 0 réalisé
    assert t["previsionnelle"] == Decimal("1080.00")  # 1000 + 200 − 120


def test_tresorerie_reste_a_realiser_jamais_negatif(db):
    """Si le réalisé dépasse le prévu, le « reste à réaliser » est nul (pas
    négatif) : la prévisionnelle ne descend pas sous le solde pointé de ce fait."""
    saison = Saison.objects.create(nom="2025-2026")
    cat = Categorie.objects.create(nom="Général")
    solde = SoldeTresorerie.charger()
    solde.montant = Decimal("2000.00")
    solde.save()
    # Recettes réalisées (800) > prévues (500) ; dépenses réalisées (400) > prévues (300).
    _transaction(saison, cat, Transaction.TypeFlux.RECETTE, Transaction.Statut.PREVU, "500")
    _transaction(saison, cat, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "800")
    _transaction(saison, cat, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "300")
    _transaction(saison, cat, Transaction.TypeFlux.DEPENSE, Transaction.Statut.REALISE, "400")

    t = tresorerie(saison)
    assert t["reste_a_encaisser"] == Decimal("0.00")
    assert t["reste_a_decaisser"] == Decimal("0.00")
    assert t["previsionnelle"] == Decimal("2000.00")  # rien à réaliser → = solde pointé


def test_tresorerie_un_depassement_ne_masque_pas_les_depenses_a_venir(db):
    """Salle dépassée de 500 €, son prévu à 500 € et pas encore payé : calculé sur
    les totaux, le reste à décaisser tombait à zéro."""
    saison = Saison.objects.create(nom="2026-2027")
    salle = Categorie.objects.create(nom="Salle")
    son = Categorie.objects.create(nom="Son")
    _transaction(saison, salle, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "1000")
    _transaction(saison, salle, Transaction.TypeFlux.DEPENSE, Transaction.Statut.REALISE, "1500")
    _transaction(saison, son, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "500")

    assert tresorerie(saison)["reste_a_decaisser"] == Decimal("500.00")


def test_tresorerie_sans_saison_ne_projette_pas(db):
    solde = SoldeTresorerie.charger()
    solde.montant = Decimal("500.00")
    solde.save()
    t = tresorerie(None)
    assert t["previsionnelle"] == Decimal("500.00")
    assert t["reste_a_encaisser"] == Decimal("0.00")


def test_solde_tresorerie_est_un_singleton(db):
    a = SoldeTresorerie.charger()
    a.montant = Decimal("100.00")
    a.save()
    b = SoldeTresorerie(montant=Decimal("999.00"))
    b.save()
    assert SoldeTresorerie.objects.count() == 1
    assert SoldeTresorerie.charger().montant == Decimal("999.00")


# --- Tableau de bord budgétaire (BUD-1) -------------------------------------
#
# `graphiques` ne calcule aucun montant : il met en forme la sortie de
# `bilan_par_categorie`. La plupart de ces tests lui passent donc un bilan
# construit à la main, sans base. Le dernier branche la VRAIE sortie du service
# pour que les deux formats ne puissent pas diverger en silence.


def _ligne_bilan(nom, *, rp="0", rr="0", dp="0", dr="0"):
    """Une ligne au format exact de `bilan_par_categorie`."""
    ligne = {
        "categorie": nom,
        "recette_prevu": Decimal(rp),
        "recette_realise": Decimal(rr),
        "depense_prevu": Decimal(dp),
        "depense_realise": Decimal(dr),
    }
    ligne["solde_prevu"] = ligne["recette_prevu"] - ligne["depense_prevu"]
    ligne["solde_realise"] = ligne["recette_realise"] - ligne["depense_realise"]
    return ligne


def _bilan(*lignes):
    totaux = _ligne_bilan("Total")
    for ligne in lignes:
        for cle in ("recette_prevu", "recette_realise", "depense_prevu", "depense_realise"):
            totaux[cle] += ligne[cle]
    totaux["solde_prevu"] = totaux["recette_prevu"] - totaux["depense_prevu"]
    totaux["solde_realise"] = totaux["recette_realise"] - totaux["depense_realise"]
    return {"lignes": list(lignes), "totaux": totaux}


_TRESO_VIDE = {"previsionnelle": Decimal("0.00"), "solde_pointe": Decimal("0.00")}


def test_tuiles_nomment_le_signe_du_solde_en_toutes_lettres():
    """La couleur seule ne doit jamais dire si l'exercice est excédentaire."""
    excedent = graphiques.tuiles(_bilan(_ligne_bilan("A", rr="900", dr="400")), _TRESO_VIDE)
    deficit = graphiques.tuiles(_bilan(_ligne_bilan("A", rr="100", dr="400")), _TRESO_VIDE)
    equilibre = graphiques.tuiles(_bilan(_ligne_bilan("A", rr="400", dr="400")), _TRESO_VIDE)

    solde_excedent, solde_deficit, solde_equilibre = (t[2] for t in (excedent, deficit, equilibre))
    assert solde_excedent["sens"] == "positif"
    assert "excédent" in solde_excedent["detail"]
    assert solde_deficit["sens"] == "negatif"
    assert "déficit" in solde_deficit["detail"]
    assert solde_equilibre["sens"] == "nul"
    assert "équilibre" in solde_equilibre["detail"]


def test_tuiles_laissent_les_montants_en_decimal():
    """La mise en forme (virgule française) appartient au gabarit, pas ici."""
    tuiles = graphiques.tuiles(_bilan(_ligne_bilan("A", rr="900", rp="1000")), _TRESO_VIDE)
    assert tuiles[0]["valeur"] == Decimal("900")
    assert tuiles[0]["detail_montant"] == Decimal("1000")


def test_comparaison_partage_une_seule_echelle_entre_les_deux_flux():
    """Une dépense de 500 € ne doit pas paraître aussi longue qu'une recette
    de 1 000 € : les deux graphiques se lisent l'un sous l'autre."""
    bilan = _bilan(_ligne_bilan("Général", rr="1000", dr="500"))
    comparaison = graphiques.comparaison_au_budget(bilan)

    assert comparaison["echelle"] == Decimal("1000")
    par_titre = {f["titre"]: f for f in comparaison["flux"]}
    assert par_titre["Recettes"]["lignes"][0]["part_realise"] == "100"
    assert par_titre["Dépenses"]["lignes"][0]["part_realise"] == "50.0"


def test_comparaison_ecarte_les_categories_sans_montant_sur_le_flux():
    """Une catégorie sans recette n'occupe pas une ligne vide du graphique
    des recettes — elle reste dans celui des dépenses."""
    bilan = _bilan(
        _ligne_bilan("Subventions", rr="800"),
        _ligne_bilan("Matériel", dr="300"),
    )
    par_titre = {f["titre"]: f for f in graphiques.comparaison_au_budget(bilan)["flux"]}

    assert [ligne["categorie"] for ligne in par_titre["Recettes"]["lignes"]] == ["Subventions"]
    assert [ligne["categorie"] for ligne in par_titre["Dépenses"]["lignes"]] == ["Matériel"]


def test_comparaison_classe_les_plus_gros_montants_en_premier():
    bilan = _bilan(
        _ligne_bilan("Petite", dr="100"),
        _ligne_bilan("Grosse", dr="900"),
        _ligne_bilan("Moyenne", dr="400"),
    )
    lignes = graphiques.comparaison_au_budget(bilan)["flux"][0]["lignes"]
    assert [ligne["categorie"] for ligne in lignes] == ["Grosse", "Moyenne", "Petite"]


def test_comparaison_qualifie_l_ecart_au_budget_par_un_mot():
    bilan = _bilan(
        _ligne_bilan("Dépassée", dp="100", dr="250"),
        _ligne_bilan("Économe", dp="500", dr="200"),
        _ligne_bilan("Juste", dp="300", dr="300"),
    )
    lignes = {
        ligne["categorie"]: ligne
        for ligne in graphiques.comparaison_au_budget(bilan)["flux"][0]["lignes"]
    }

    assert lignes["Dépassée"]["sens"] == "au-dessus"
    assert lignes["Dépassée"]["ecart_absolu"] == Decimal("150")
    assert lignes["Économe"]["sens"] == "en dessous"
    assert lignes["Économe"]["ecart_absolu"] == Decimal("300")  # valeur absolue, pas −300
    assert lignes["Juste"]["sens"] == "conforme"


def test_comparaison_sur_un_budget_vide_ne_divise_pas_par_zero():
    assert graphiques.comparaison_au_budget(_bilan())["flux"] == []


def test_repartition_regroupe_la_traine_au_dela_du_maximum():
    """Au-delà de sept parts, les teintes cessent d'être distinguables."""
    bilan = _bilan(*[_ligne_bilan(f"Cat {i}", dr=str(100 - i)) for i in range(10)])
    repartition = graphiques.repartition_depenses(bilan)

    assert len(repartition["segments"]) == graphiques.MAX_SEGMENTS
    dernier = repartition["segments"][-1]
    assert dernier["categorie"] == graphiques.ETIQUETTE_AUTRES
    assert repartition["regroupees"] == 4  # 10 catégories − 6 nommées
    # Rien n'est perdu en route : la traîne est additionnée, pas coupée.
    assert sum(s["montant"] for s in repartition["segments"]) == repartition["total"]


def test_repartition_ne_regroupe_rien_quand_le_compte_tient():
    bilan = _bilan(*[_ligne_bilan(f"Cat {i}", dr="100") for i in range(graphiques.MAX_SEGMENTS)])
    repartition = graphiques.repartition_depenses(bilan)

    assert repartition["regroupees"] == 0
    assert graphiques.ETIQUETTE_AUTRES not in [s["categorie"] for s in repartition["segments"]]


def test_repartition_ecrit_la_part_avec_un_point_pour_la_feuille_de_style():
    """Le projet tourne en fr-fr : une part rendue « 12,5 » casserait la
    largeur CSS dans laquelle elle est injectée. Les deux formes coexistent."""
    bilan = _bilan(_ligne_bilan("A", dr="125"), _ligne_bilan("B", dr="875"))
    segments = {s["categorie"]: s for s in graphiques.repartition_depenses(bilan)["segments"]}

    assert segments["A"]["part"] == "12.5"
    assert segments["A"]["part_lisible"] == "12,5"


def test_repartition_ignore_les_depenses_nulles_et_le_total_vide():
    vide = graphiques.repartition_depenses(_bilan(_ligne_bilan("A", rr="500")))
    assert vide["segments"] == []
    assert vide["total"] == Decimal("0.00")


def test_le_tableau_de_bord_consomme_la_vraie_sortie_du_bilan(db):
    """Garde-fou anti-dérive : si `bilan_par_categorie` change de format, ce
    test tombe avant l'écran."""
    saison = Saison.objects.create(nom="2025-2026")
    subventions = Categorie.objects.create(nom="Subventions")
    materiel = Categorie.objects.create(nom="Matériel")
    _transaction(
        saison, subventions, Transaction.TypeFlux.RECETTE, Transaction.Statut.REALISE, "800"
    )
    _transaction(saison, materiel, Transaction.TypeFlux.DEPENSE, Transaction.Statut.PREVU, "300")
    _transaction(saison, materiel, Transaction.TypeFlux.DEPENSE, Transaction.Statut.REALISE, "250")

    bilan = bilan_par_categorie(saison)
    tuiles = graphiques.tuiles(bilan, tresorerie(saison))
    comparaison = graphiques.comparaison_au_budget(bilan)
    repartition = graphiques.repartition_depenses(bilan)

    assert tuiles[0]["valeur"] == Decimal("800")  # recettes réalisées
    assert comparaison["echelle"] == Decimal("800")
    assert {f["titre"] for f in comparaison["flux"]} == {"Recettes", "Dépenses"}
    assert repartition["segments"][0]["categorie"] == "Matériel"
    assert repartition["segments"][0]["part"] == "100"


def test_repartition_borne_la_part_des_montants_negatifs():
    """Le formulaire du back-office refuse les montants négatifs, mais l'admin
    Django ne passe pas par lui. Une part négative produirait `width: -6.3%` —
    ignorée en silence par le navigateur."""
    bilan = _bilan(_ligne_bilan("Remboursement", dr="-500"), _ligne_bilan("Salaires", dr="8000"))
    lignes = {
        ligne["categorie"]: ligne
        for ligne in graphiques.comparaison_au_budget(bilan)["flux"][0]["lignes"]
    }

    assert lignes["Remboursement"]["part_realise"] == "0"
    # Le montant réel n'est pas escamoté : il reste écrit à côté de la barre.
    assert lignes["Remboursement"]["realise"] == Decimal("-500")


def test_repartition_ne_depasse_jamais_le_nombre_de_teintes_disponibles():
    """`maximum` ne peut que réduire le plafond : au-delà, les rangs n'ont plus
    de teinte en face côté feuille de style."""
    bilan = _bilan(*[_ligne_bilan(f"Cat {i}", dr="100") for i in range(20)])
    segments = graphiques.repartition_depenses(bilan, maximum=15)["segments"]

    assert len(segments) == graphiques.MAX_SEGMENTS
    assert max(s["rang"] for s in segments) == graphiques.MAX_SEGMENTS


def test_le_regroupement_met_toujours_au_moins_deux_categories_de_cote():
    """Invariant qui dispense le gabarit d'un cas singulier : regrouper la
    traîne suppose d'avoir dépassé le plafond, donc d'en mettre deux de côté."""
    for total in range(1, 14):
        for maximum in range(2, graphiques.MAX_SEGMENTS + 1):
            bilan = _bilan(*[_ligne_bilan(f"Cat {i}", dr="100") for i in range(total)])
            regroupees = graphiques.repartition_depenses(bilan, maximum=maximum)["regroupees"]
            assert regroupees == 0 or regroupees >= 2, (total, maximum, regroupees)


# --- Concurrence réelle (PostgreSQL uniquement) ------------------------------
#
# Le numéro de reçu fiscal porte la même contrainte légale que celui des
# factures : séquentiel, continu, sans trou. Le verrou qui la garantit ne fait
# RIEN sous SQLite, donc rien de ce qui précède ne l'éprouve.
#
#   TEST_POSTGRES=1 pytest apps/budget/tests.py -q

NB_EMISSIONS_SIMULTANEES = 8


@pytest.mark.django_db(transaction=True)
def test_la_numerotation_des_recus_tient_sous_emissions_simultanees():
    """Huit reçus émis au même instant portent huit numéros distincts et
    contigus. Sans `select_for_update`, deux émissions lisent le même compteur
    et réclament le même numéro — sur un document fiscal remis au donateur."""
    import threading

    from django.db import connection, connections

    if connection.vendor != "postgresql":
        pytest.skip(
            "select_for_update est un no-op sur SQLite : le test passerait "
            "sans rien prouver. Relancer avec TEST_POSTGRES=1."
        )

    barriere = threading.Barrier(NB_EMISSIONS_SIMULTANEES)
    erreurs = []

    def emettre(indice):
        try:
            barriere.wait(timeout=10)
            emettre_recu(
                type_versement=RecuFiscal.TypeVersement.DON,
                montant=Decimal("50.00"),
                date_versement=date(2026, 3, 1),
                donateur_nom=f"Donateur {indice}",
                date_emission=date(2026, 3, 1),
            )
        except Exception as exc:  # noqa: BLE001 — on veut TOUTE erreur de thread
            erreurs.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=emettre, args=(i,)) for i in range(NB_EMISSIONS_SIMULTANEES)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not erreurs, f"émissions en erreur : {erreurs}"

    numeros = sorted(RecuFiscal.objects.values_list("numero", flat=True))
    attendus = [f"R2026-{i:04d}" for i in range(1, NB_EMISSIONS_SIMULTANEES + 1)]
    assert numeros == attendus, "numérotation des reçus trouée ou dupliquée"


# --- Contrôle du versement et annulation d'un reçu (audit de décembre 2026) --


@pytest.mark.parametrize(
    ("verse", "extra"),
    [
        ("0.00", {"montant": Decimal("5000.00")}),  # le cas de l'audit
        ("30.00", {"montant": Decimal("30.01")}),
        ("30.00", {"montant": Decimal("30.00"), "date_versement": date(2099, 1, 1)}),
        ("30.00", {"montant": Decimal("0.00")}),
    ],
)
def test_un_recu_sans_versement_correspondant_est_refuse(db, verse, extra):
    adhesion = _adhesion_payee(verse)

    with pytest.raises(VersementInvalide):
        _emettre(adhesion=adhesion, **extra)

    assert not RecuFiscal.objects.exists()
    # Le refus tombe avant la numérotation : le suivant prend bien le n° 1.
    assert _emettre(date_emission=date(2026, 5, 1)).numero == "R2026-0001"


def test_le_montant_verse_se_lit_en_base_et_non_sur_l_objet_en_main(db):
    adhesion = _adhesion_payee("30.00")
    Adhesion.objects.filter(pk=adhesion.pk).update(montant_verse=0)

    with pytest.raises(VersementInvalide):
        _emettre(adhesion=adhesion, montant=Decimal("30.00"))


def test_annuler_un_recu_garde_la_piece_et_permet_un_remplacement(db):
    adhesion = _adhesion_payee("30.00")
    jour = {"date_emission": date(2026, 5, 1)}
    errone = _emettre(adhesion=adhesion, montant=Decimal("3.00"), **jour)
    auteur = Utilisateur.objects.create_user(username="tresorier", password="x")

    annuler_recu(errone, par=auteur, motif="  Montant erroné ")

    errone.refresh_from_db()
    assert (errone.numero, errone.montant) == ("R2026-0001", Decimal("3.00"))
    assert (errone.annule_par, errone.motif_annulation) == (auteur, "Montant erroné")
    assert errone.est_annule

    remplacant = _emettre(adhesion=adhesion, montant=Decimal("30.00"), **jour)
    assert remplacant.numero == "R2026-0002"  # jamais le numéro annulé
    with pytest.raises(RecuDejaEmis):
        _emettre(adhesion=adhesion, montant=Decimal("30.00"), **jour)
    # L'annulé reste rattaché : l'adhésion ne se supprime toujours pas.
    assert adhesion.recus_fiscaux.count() == 2
    # Le hub Finances ne compte que le reçu en vigueur.
    chiffres = resume_cotisations(adhesion.saison)
    assert (chiffres["recus_nb"], chiffres["recus_montant"]) == (1, Decimal("30.00"))


def test_une_annulation_exige_un_motif_et_ne_se_rejoue_pas(db):
    recu = _emettre()

    with pytest.raises(RecuNonAnnulable):
        annuler_recu(recu, par=None, motif="   ")
    annuler_recu(recu, par=None, motif="Doublon")
    with pytest.raises(RecuNonAnnulable):
        annuler_recu(recu, par=None, motif="Autre motif")

    recu.refresh_from_db()
    assert recu.motif_annulation == "Doublon"
