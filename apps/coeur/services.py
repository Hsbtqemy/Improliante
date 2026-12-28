"""Services métier du domaine « Cœur associatif ».

Création de compte membre par le bureau : on crée l'`Utilisateur` (identifiant =
e-mail, mot de passe INUTILISABLE) et le `Membre` rattaché, en une transaction.
Le nouveau membre définit lui-même son mot de passe via un **lien d'activation**
(token signé, à durée de vie limitée) — le bureau ne manipule jamais de mot de
passe en clair. Tant que le SMTP n'est pas activé, le lien est affiché à l'écran
et transmis hors-outil ; il pourra être envoyé par e-mail sans autre changement.

Page artiste (VIT-4) : `Membre` porte la version **publiée** — celle que le site
sert —, `BrouillonPageArtiste` le travail en cours. `publier_page_artiste`
recopie le second sur le premier, d'un seul coup et sous verrou.
"""

from __future__ import annotations

import logging
import re
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.text import slugify

from .models import (
    CHAMPS_PUBLICS_ARTISTE,
    BrouillonPageArtiste,
    Membre,
    Utilisateur,
    champs_images_artiste,
)

logger = logging.getLogger(__name__)

# Taille de la vedette (accordéon) sur la page association. L'accordéon ne scale
# pas au-delà de ~6-8 panneaux : on borne volontairement.
NB_VEDETTE = 6

# Le slug tient dans le champ (160) avec de la place pour un suffixe d'homonyme.
LONGUEUR_MAX_SLUG = 150


def slug_membre_unique(membre: Membre) -> str:
    """Slug libre pour l'adresse publique d'un membre : `/@prenom-nom`.

    Deux Jeanne Dupont donnent `jeanne-dupont` puis `jeanne-dupont-2` : le
    second arrivé est suffixé, jamais le premier — son adresse est peut-être
    déjà partagée. Un membre sans prénom ni nom (fiche créée à la volée) part
    de « membre » plutôt que d'une chaîne vide.

    L'unicité est aussi garantie en base par le champ ; deux créations vraiment
    simultanées lèveraient une `IntegrityError` plutôt que de se marcher dessus.
    """
    base = (slugify(membre.nom_complet) or "membre")[:LONGUEUR_MAX_SLUG]
    autres = Membre.objects.exclude(pk=membre.pk) if membre.pk else Membre.objects.all()
    candidat = base
    rang = 1
    while autres.filter(slug=candidat).exists():
        rang += 1
        candidat = f"{base}-{rang}"
    return candidat


def membres_en_vedette(nombre: int = NB_VEDETTE) -> list[Membre]:
    """Membres à afficher en vedette (accordéon) sur la page association.

    Les membres « à la une » visibles d'abord, complétés au hasard par d'autres
    membres visibles jusqu'à `nombre`, pour garder la vedette pleine et
    changeante même si peu de membres sont explicitement mis en avant. Bornée à
    `nombre` (l'accordéon ne scale pas au-delà de ~6-8)."""
    # La vedette affiche les liens de réseaux de chaque membre : sans le
    # préchargement, l'accordéon en demandait un par personne.
    visibles = (
        Membre.objects.filter(visible_sur_site=True)
        .select_related("user", "photo")
        .prefetch_related("liens_reseaux")
    )
    vedette = list(visibles.filter(mis_en_avant=True).order_by("?")[:nombre])
    manque = nombre - len(vedette)
    if manque > 0:
        deja = [m.pk for m in vedette]
        vedette += list(
            visibles.filter(mis_en_avant=False).exclude(pk__in=deja).order_by("?")[:manque]
        )
    return vedette


class OuvertureCompteImpossible(Exception):
    """Ouverture d'un accès en ligne impossible : le membre a déjà un compte,
    n'a pas d'e-mail, ou l'e-mail est déjà pris comme identifiant de connexion."""


@transaction.atomic
def creer_membre(
    *,
    prenom: str,
    nom: str,
    email: str = "",
    role_public: str = "",
    telephone: str = "",
) -> Membre:
    """Crée une fiche `Membre` (personne) SANS compte de connexion.

    L'identité (prénom, nom, e-mail) vit sur la fiche. Le compte — l'accès en
    ligne — est facultatif et s'ajoute ensuite via `ouvrir_compte`."""
    return Membre.objects.create(
        prenom=prenom,
        nom=nom,
        email=email,
        role_public=role_public,
        telephone=telephone,
    )


@transaction.atomic
def ouvrir_compte(membre: Membre) -> tuple[str, str]:
    """Ouvre un accès en ligne pour un membre existant.

    Crée l'`Utilisateur` (identifiant = e-mail, mot de passe INUTILISABLE),
    recopie l'identité de la fiche vers le compte, le rattache au membre, et
    renvoie `(uidb64, token)` pour le lien d'activation (le membre définit son
    mot de passe lui-même). Lève `OuvertureCompteImpossible` si le membre a déjà
    un compte, n'a pas d'e-mail, ou si l'e-mail est déjà pris comme identifiant."""
    if membre.a_un_compte:
        raise OuvertureCompteImpossible("Ce membre a déjà un compte de connexion.")
    email = (membre.email or "").strip()
    if not email:
        raise OuvertureCompteImpossible(
            "Un e-mail est nécessaire pour ouvrir un accès (il sert d'identifiant)."
        )
    if Utilisateur.objects.filter(username=email).exists():
        raise OuvertureCompteImpossible(
            "Cet e-mail est déjà utilisé comme identifiant de connexion."
        )
    user = Utilisateur(
        username=email,
        email=email,
        first_name=membre.prenom,
        last_name=membre.nom,
    )
    user.set_unusable_password()
    user.save()
    membre.user = user
    membre.save(update_fields=["user", "date_modification"])
    return jeton_activation(user)


class LiaisonCompteImpossible(Exception):
    """La fiche a déjà un compte, ou le compte n'est pas (ou plus) à relier."""


class NouveauLienImpossible(Exception):
    """Pas de lien d'activation à refaire pour cette fiche."""


def compte_reserve(user: Utilisateur, par) -> bool:
    """Vrai si `par` ne peut ni relier ce compte ni en refaire le lien d'activation.

    Un compte technique (superutilisateur ou `is_staff`) ouvre l'admin, que le
    bureau n'a pas : seul un superutilisateur y touche, sans quoi ces deux gestes
    seraient un moyen d'en prendre un (cf. `email_reserve`)."""
    return (user.is_superuser or user.is_staff) and not par.is_superuser


def comptes_a_relier(par):
    """Les comptes actifs sans fiche que `par` peut relier à une fiche."""
    comptes = Utilisateur.objects.filter(is_active=True, membre__isnull=True)
    if not par.is_superuser:
        comptes = comptes.filter(is_superuser=False, is_staff=False)
    return comptes.order_by("username")


def relier_compte(membre: Membre, user: Utilisateur, *, par) -> None:
    """Relie une fiche sans compte à un compte existant sans fiche.

    La fiche fait foi, comme à chaque enregistrement : son identité est recopiée
    vers le compte. Ce qu'elle a de vide est d'abord repris du compte, sinon la
    recopie l'effacerait. Identifiant et mot de passe ne changent pas."""
    with transaction.atomic():
        # Relus sous verrou : la page a pu vieillir depuis son affichage.
        courant = Membre.objects.select_for_update().get(pk=membre.pk)
        if courant.user_id is not None:
            raise LiaisonCompteImpossible("Ce membre a déjà un compte de connexion.")
        compte = Utilisateur.objects.select_for_update().get(pk=user.pk)
        if not comptes_a_relier(par).filter(pk=compte.pk).exists():
            raise LiaisonCompteImpossible("Ce compte ne peut pas être relié à une fiche.")
        courant.user = compte
        courant.prenom = courant.prenom or compte.first_name
        courant.nom = courant.nom or compte.last_name
        courant.email = courant.email or compte.email
        courant.save(update_fields=["user", "prenom", "nom", "email", "date_modification"])
    membre.refresh_from_db()
    # Hors de la transaction : la recopie peut envoyer un courriel.
    synchroniser_compte(membre, par=par)


def peut_refaire_lien(membre: Membre, par) -> bool:
    """Vrai si `par` peut produire un nouveau lien d'activation pour cette fiche.

    Seulement tant que le compte n'a JAMAIS été activé. Au-delà, le lien
    remplacerait le mot de passe de quelqu'un, et le bureau pourrait entrer dans
    son compte, donc dans ses documents personnels qu'il n'a pas à voir."""
    return (
        membre.a_un_compte
        and membre.user.is_active
        and not membre.user.has_usable_password()
        and not compte_reserve(membre.user, par)
    )


@transaction.atomic
def refaire_lien_activation(membre: Membre, *, par) -> tuple[str, str]:
    """Produit un nouveau lien d'activation ; le précédent cesse de fonctionner.

    Le jeton dérive du mot de passe stocké : reposer un mot de passe inutilisable
    (donc un nouvel aléa) périme l'ancien lien, peut-être égaré n'importe où."""
    # Relu sous verrou : la personne s'active peut-être en ce moment même, et on
    # n'efface pas le mot de passe qu'elle vient de choisir.
    if membre.user_id is not None:
        membre.user = Utilisateur.objects.select_for_update().get(pk=membre.user_id)
    if not peut_refaire_lien(membre, par):
        raise NouveauLienImpossible(
            "Pas de nouveau lien possible : ce compte est déjà activé, désactivé ou réservé."
        )
    membre.user.set_unusable_password()
    membre.user.save(update_fields=["password"])
    return jeton_activation(membre.user)


def email_reserve(membre: Membre, par) -> bool:
    """Vrai si `par` ne peut pas changer l'e-mail de cette fiche.

    L'e-mail du compte reçoit le lien « mot de passe oublié » : le changer, c'est
    pouvoir prendre le compte. Le bureau est indivisible, mais un superutilisateur
    a plus de droits que lui — seul un autre superutilisateur y touche."""
    return membre.a_un_compte and membre.user.is_superuser and not par.is_superuser


def synchroniser_compte(membre: Membre, *, par) -> None:
    """Recopie l'identité de la fiche vers le compte lié, s'il existe.

    `par` est la personne qui enregistre la fiche (cf. `email_reserve`). Quand
    l'e-mail du compte change, l'ANCIENNE adresse est prévenue : c'est la seule
    que lise encore son titulaire si le changement n'est pas de lui.

    L'identifiant de connexion (`username`) n'est **pas** modifié : il reste
    stable même si l'e-mail de la fiche change (on ne casse pas la connexion)."""
    if not membre.a_un_compte:
        return
    user = membre.user
    user.first_name = membre.prenom
    user.last_name = membre.nom
    ancien_email = user.email
    if not email_reserve(membre, par):
        user.email = membre.email
    user.save(update_fields=["first_name", "last_name", "email"])
    if ancien_email and ancien_email.lower() != user.email.lower():
        _prevenir_ancienne_adresse(user, ancien_email)


def _prevenir_ancienne_adresse(user: Utilisateur, ancien_email: str) -> None:
    """Annonce à l'ancienne adresse que l'e-mail du compte a changé.

    Un envoi raté ne défait pas la saisie du bureau : il se lit dans le journal."""
    corps = render_to_string(
        "espace_membre/courriel/email_change.txt",
        {"prenom": user.first_name, "contact": settings.CONTACT_EMAIL},
    )
    try:
        send_mail(
            "L'e-mail de votre compte a changé — L'Improliante",
            corps,
            settings.DEFAULT_FROM_EMAIL,
            [ancien_email],
        )
    except OSError:  # SMTPException en hérite, comme les pannes de réseau
        logger.exception("Ancienne adresse du compte #%s non prévenue", user.pk)


@transaction.atomic
def creer_compte_membre(
    *,
    first_name: str,
    last_name: str,
    email: str,
    role_public: str = "",
    telephone: str = "",
) -> Membre:
    """Raccourci : crée la fiche ET ouvre l'accès en ligne dans la foulée.

    Conservé pour les appels historiques ; équivaut à `creer_membre` suivi de
    `ouvrir_compte`. Le lien d'activation se récupère via `jeton_activation`.
    L'unicité de l'e-mail doit être vérifiée en amont (formulaire)."""
    membre = creer_membre(
        prenom=first_name,
        nom=last_name,
        email=email,
        role_public=role_public,
        telephone=telephone,
    )
    ouvrir_compte(membre)
    return membre


def jeton_activation(user: Utilisateur) -> tuple[str, str]:
    """Renvoie (uidb64, token) pour construire le lien d'activation d'un compte.

    Réutilise le générateur de token de Django (celui du « mot de passe
    oublié ») : le token devient caduc dès que le mot de passe est défini
    (usage unique) et expire selon `PASSWORD_RESET_TIMEOUT`."""
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    return uidb64, default_token_generator.make_token(user)


def definir_image(cible, champ: str, fichier, alt: str, *, cree_par=None):
    """Crée un `Media` image et le pose sur `champ` de `cible`.

    `cible` porte le jeu de champs `ContenuPublicArtiste` : c'est soit un
    `Membre` — la page publiée, que seul le bureau écrit en direct —, soit un
    `BrouillonPageArtiste`. Une seule fonction pour les deux, sinon la version
    publiée et le brouillon finiraient par ne plus créer le même `Media`. Et une
    seule pour toutes les images du jeu — portrait, couverture de vidéo —,
    sinon la seconde n'hériterait pas des précautions de la première.

    L'image d'un brouillon est écrite dans le stockage PRIVÉ : cacher une page
    ne rend pas son portrait confidentiel, et une URL difficile à deviner n'est
    pas un contrôle d'accès. La règle se déduit de la cible plutôt que d'un
    drapeau qu'un appelant pourrait oublier — l'oubli serait une image en ligne
    avant l'heure, et personne ne le verrait.
    """
    from apps.medias.models import Media

    if champ not in champs_images_artiste():
        raise ValueError(f"{champ} n'est pas une image du jeu partagé")

    media = Media(type_media=Media.TypeMedia.IMAGE, alt=alt, cree_par=cree_par)
    if isinstance(cible, BrouillonPageArtiste):
        media.fichier_prive = fichier
    else:
        media.fichier = fichier
    media.save()
    setattr(cible, champ, media)
    cible.save(update_fields=[champ, "date_modification"])
    return media


def publier_image_de_brouillon(media) -> bool:
    """Fait passer une image de brouillon dans le stockage public.

    Publier une page, c'est aussi publier ses images : le fichier QUITTE
    `MEDIA_PRIVE_ROOT` pour la racine web. La copie publique est écrite AVANT
    que l'originale ne soit supprimée — l'inverse perdrait l'image si
    l'écriture échouait.

    C'est ici, et pas au téléversement, que l'image reçoit sa vignette :
    `Media.save()` voit un fichier public neuf et relance le traitement. Au
    brouillon elle n'en avait pas, parce qu'une vignette part dans le stockage
    public et qu'une miniature d'une image qu'on protège est une fuite de cette
    image.

    Un déplacement de fichier ne se défait pas avec une transaction : si celle
    qui l'entoure échoue après coup, la base dit « privé » et une copie publique
    reste sur le disque. C'est un fichier orphelin, pas une fuite — rien ne le
    référence.
    """
    if not media.est_prive:
        return False

    ancien = media.fichier_prive
    stockage, nom_prive = ancien.storage, ancien.name
    with ancien.open("rb") as source:
        octets = source.read()

    media.fichier.save(PurePosixPath(nom_prive).name, ContentFile(octets), save=False)
    media.fichier_prive = ""
    media.save()

    # La suppression de l'original est un NETTOYAGE, pas la publication : elle
    # peut échouer (fichier encore ouvert, droits, disque distant) et ne doit
    # alors rien empêcher. Ce qui reste est un fichier que plus rien ne
    # référence, et que la route privée refuse désormais de servir puisque le
    # média n'est plus privé.
    try:
        stockage.delete(nom_prive)
    except OSError:
        pass
    return True


def retirer_image(cible, champ: str) -> None:
    """Détache l'image `champ` de `cible` (le `Media` reste dans le socle)."""
    if champ not in champs_images_artiste():
        raise ValueError(f"{champ} n'est pas une image du jeu partagé")
    if getattr(cible, f"{champ}_id") is None:
        return
    setattr(cible, champ, None)
    cible.save(update_fields=[champ, "date_modification"])


_HOTES_YOUTUBE = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
        "youtu.be",
        "www.youtu.be",
    }
)
_ID_YOUTUBE = re.compile(r"\A[A-Za-z0-9_-]{11}\Z")


def identifiant_youtube(saisie: str) -> str:
    """L'identifiant de la vidéo désignée par `saisie`, ou `""` si ce n'en est pas une.

    Le fournisseur se vérifie ICI, au serveur, et pas au gabarit : c'est la
    seule place où l'on soit sûr que personne ne l'oubliera. On compare l'hôte
    à une liste FERMÉE, sur `hostname` — pas sur « l'adresse contient
    youtube.com », qui accepterait `youtube.com.ailleurs.test` aussi bien que
    `ailleurs.test/?u=youtube.com`.

    Le schéma doit être `http` ou `https` : sans ce contrôle, `javascript:` et
    `data:` passeraient — leur hôte est vide, mais une adresse sans hôte ne doit
    pas non plus être acceptée « par défaut ».

    Un identifiant collé seul est accepté : onze caractères de l'alphabet des
    identifiants ne peuvent désigner que cela, et c'est ce qu'on récupère en
    copiant depuis certains écrans.
    """
    saisie = (saisie or "").strip()
    if not saisie:
        return ""
    if _ID_YOUTUBE.match(saisie):
        return saisie

    adresse = urlparse(saisie)
    if adresse.scheme not in ("http", "https") or adresse.hostname not in _HOTES_YOUTUBE:
        return ""

    chemin = adresse.path.strip("/").split("/")
    if adresse.hostname in ("youtu.be", "www.youtu.be"):
        candidat = chemin[0] if chemin else ""
    elif chemin and chemin[0] in ("embed", "shorts", "v", "live"):
        candidat = chemin[1] if len(chemin) > 1 else ""
    else:
        candidat = (parse_qs(adresse.query).get("v") or [""])[0]

    return candidat if _ID_YOUTUBE.match(candidat) else ""


def brouillon_de(membre: Membre, *, creer: bool = True) -> BrouillonPageArtiste:
    """Le brouillon de page de ce membre.

    Un premier brouillon **vide** effacerait la page en le publiant : il part
    donc de ce que le public voit déjà, et l'artiste retouche. C'est la seule
    définition de ce contenu de départ, et elle sert aux deux chemins ci-dessous.

    `creer=False` rend une instance NON enregistrée quand il n'y a rien en base :
    afficher un écran ou un aperçu ne doit pas écrire une ligne. Un GET qui écrit
    se paie plus tard, le jour où l'on compte « qui a commencé à éditer » et où
    l'on compte en fait « qui a ouvert la page ».

    Sur le chemin qui crée, `get_or_create` plutôt qu'un `filter` suivi d'un
    `create` : deux onglets ouverts sur le même écran passent tous les deux ici.
    """
    if creer:
        brouillon, _ = BrouillonPageArtiste.objects.get_or_create(
            membre=membre, defaults=dict(membre.contenu_public)
        )
        return brouillon
    existant = BrouillonPageArtiste.objects.filter(membre=membre).first()
    return existant or BrouillonPageArtiste(membre=membre, **membre.contenu_public)


def brouillon_en_attente(membre: Membre) -> bool:
    """Vrai si le brouillon dit autre chose que la page publiée.

    Sans brouillon, il n'y a rien en attente : ne pas confondre « pas encore
    ouvert l'écran » et « des modifications non publiées ».
    """
    brouillon = BrouillonPageArtiste.objects.filter(membre=membre).first()
    if brouillon is None:
        return False
    return brouillon.contenu_public != membre.contenu_public


def abandonner_brouillon(membre: Membre) -> bool:
    """Ramène le brouillon à ce qui est en ligne, et jette le travail en cours.

    Le geste qui manque en face d'« Enregistrer le brouillon ». Sans lui, une
    retouche malheureuse ne se défait pas : il n'y a pas d'historique — c'est la
    décision du chantier — et l'artiste devrait recopier à la main, depuis sa
    propre page publique, le texte qu'il vient de remplacer.

    Recopie la fiche sur le brouillon plutôt que de supprimer la ligne : la
    trace de la dernière publication (`publie_le`) décrit la PAGE, pas le
    brouillon, et la perdre ferait dire à l'écran que rien n'a jamais été
    publié.

    `date_modification` reste hors de la liste : elle porte « votre dernier
    enregistrement » à l'écran, et abandonner n'est pas enregistrer.

    Retourne `False` s'il n'y avait rien à jeter — un double-clic n'est pas une
    erreur.
    """
    brouillon = BrouillonPageArtiste.objects.filter(membre=membre).first()
    if brouillon is None or brouillon.contenu_public == membre.contenu_public:
        return False

    for nom, valeur in membre.contenu_public.items():
        setattr(brouillon, nom, valeur)
    brouillon.save(update_fields=list(CHAMPS_PUBLICS_ARTISTE))
    return True


def aligner_brouillon_apres_saisie(membre: Membre, contenu_avant: dict) -> bool:
    """Fait suivre le brouillon après une saisie du bureau sur la fiche.

    Écrire la fiche, c'est publier : elle PORTE la version publique. Mais le
    brouillon, lui, ne bouge pas — et il garde alors l'ancien texte. Deux
    conséquences, toutes deux mauvaises et silencieuses : l'écran du bureau
    annonce pour toujours « des modifications non publiées » que l'artiste n'a
    jamais faites, et la prochaine publication de l'artiste rend la fiche à sa
    valeur d'avant.

    La règle : si le brouillon disait exactement ce que la fiche disait AVANT la
    saisie, il ne portait aucun travail en cours, et il suit. S'il en portait, on
    n'y touche pas — et l'avertissement du bureau devient vrai, puisque cette
    publication-là recouvrira bien la saisie.

    `contenu_avant` ne peut venir que de l'appelant : lui seul a vu la fiche
    avant de l'écrire. Retourne `True` si le brouillon a suivi.

    Ne couvre PAS l'admin Django, qui écrit `Membre` sans passer par ici : c'est
    la porte de service, et elle rouvre le décalage.
    """
    brouillon = BrouillonPageArtiste.objects.filter(membre=membre).first()
    if brouillon is None or brouillon.contenu_public != contenu_avant:
        return False

    for nom, valeur in membre.contenu_public.items():
        setattr(brouillon, nom, valeur)
    # `date_modification` volontairement hors de la liste : elle porte « votre
    # dernier enregistrement » sur l'écran du membre, et ce n'est pas lui qui
    # vient d'écrire.
    brouillon.save(update_fields=list(CHAMPS_PUBLICS_ARTISTE))
    return True


@transaction.atomic
def publier_page_artiste(membre: Membre, *, par=None) -> bool:
    """Recopie le brouillon sur la fiche publique, d'un seul coup.

    Une publication change **tous** les champs éditoriaux ou aucun : la copie et
    l'horodatage tiennent dans une transaction, et la fiche est relue sous
    verrou avant de décider — jamais l'instance qu'on a en main, qui peut avoir
    vieilli depuis l'affichage de l'écran.

    Recopie, et ne fusionne pas : une biographie effacée au brouillon s'efface
    en ligne. Un service qui ignorerait les valeurs vides rendrait un effacement
    impossible à publier, sans jamais le dire.

    Retourne `False` quand il n'y avait rien à publier — pas de brouillon, ou un
    brouillon qui ne dit rien de neuf. Publier deux fois (double-clic, retour
    arrière du navigateur) n'est pas une erreur : c'est un non-événement, et
    l'écran le dit plutôt que de lever.
    """
    courant = Membre.objects.select_for_update().get(pk=membre.pk)
    brouillon = BrouillonPageArtiste.objects.filter(membre=courant).first()
    if brouillon is None or brouillon.contenu_public == courant.contenu_public:
        return False

    # Les images quittent le stockage privé AVANT que la fiche ne les désigne :
    # publier la page sans publier ses images montrerait des cadres vides. On
    # parcourt le jeu déduit plutôt que de nommer le portrait — la couverture de
    # vidéo est arrivée sans qu'on ait eu à revenir ici, et la prochaine non plus.
    for champ in champs_images_artiste():
        media = getattr(brouillon, champ)
        if media is not None and media.est_prive:
            publier_image_de_brouillon(media)

    for nom, valeur in brouillon.contenu_public.items():
        setattr(courant, nom, valeur)
    courant.save(update_fields=[*CHAMPS_PUBLICS_ARTISTE, "date_modification"])

    brouillon.publie_le = timezone.now()
    brouillon.publie_par = par
    brouillon.save(update_fields=["publie_le", "publie_par", "date_modification"])

    membre.refresh_from_db()
    return True


def regler_visibilite_page(membre: Membre, *, visible: bool) -> bool:
    """Montre ou retire la page publique d'un membre. `True` si l'état a changé."""
    if membre.visible_sur_site == visible:
        return False
    membre.visible_sur_site = visible
    membre.save(update_fields=["visible_sur_site", "date_modification"])
    return True


def utilisateur_depuis_uidb64(uidb64: str) -> Utilisateur | None:
    """Décode un uidb64 en `Utilisateur`, ou None si invalide/introuvable."""
    try:
        pk = urlsafe_base64_decode(uidb64).decode()
        return Utilisateur.objects.get(pk=pk)
    except (TypeError, ValueError, OverflowError, Utilisateur.DoesNotExist):
        return None
