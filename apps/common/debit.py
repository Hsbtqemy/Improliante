"""Limitation de débit des formulaires publics — constat PUB-01 de l'audit.

Trois formulaires écrivent en base, ou envoient un courriel, sans compte ni
session : contact, réservation d'un événement, et « mot de passe oublié ». Un
champ piège arrête un robot naïf ; il n'arrête pas quelqu'un qui renvoie le
formulaire en boucle.

Le compteur vit dans une table à lui (`CompteurDebit`), et non dans un cache. Il
a vécu dans `DatabaseCache`, où il ne tenait pas : `incr` y réécrit l'entrée avec
la durée PAR DÉFAUT du cache — la fenêtre d'une heure en durait cinq minutes — et
lit puis écrit sans verrou, si bien que douze envois simultanés passaient une
limite de cinq.

Ce module ne porte QUE la question « trop de fois, depuis la même origine ».
Les deux autres bornes que l'audit demande vivent là où elles ont du sens :
le plafond de places par personne est une règle métier (`agenda/services.py`),
et la longueur d'un message est une borne de formulaire.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import CompteurDebit


def origine(requete) -> str:
    """L'adresse à laquelle imputer une tentative.

    Derrière Nginx, `REMOTE_ADDR` est celle de Nginx : toutes les tentatives du
    monde s'imputeraient à une seule origine, et la limite fermerait le site à
    tout le monde au premier abus. `X-Forwarded-For` porte la vraie adresse —
    mais le CLIENT l'écrit lui-même, et un attaquant qui en change à chaque
    envoi ne rencontrerait jamais la limite.

    On ne lit donc pas l'en-tête, on COMPTE. `PROXIES_DE_CONFIANCE` dit combien
    de relais sont devant l'application ; on prend l'entrée à cette distance de
    la DROITE, la seule que le client ne puisse pas avoir écrite puisque c'est
    notre propre relais qui l'a ajoutée. Tout ce qui est à sa gauche peut être
    inventé, et n'est jamais lu.

    À zéro — développement, tests, et tant que le VPS n'existe pas — l'en-tête
    est ignoré entièrement. C'est le bon défaut : se tromper vers `REMOTE_ADDR`
    imputait trop large, se tromper vers l'en-tête n'impute plus rien.
    """
    relais = getattr(settings, "PROXIES_DE_CONFIANCE", 0)
    if relais > 0:
        chaine = requete.META.get("HTTP_X_FORWARDED_FOR", "")
        maillons = [m.strip() for m in chaine.split(",") if m.strip()]
        if len(maillons) >= relais:
            return maillons[-relais]
    return requete.META.get("REMOTE_ADDR", "") or "origine-inconnue"


def _empreinte(cle: str) -> str:
    return hashlib.sha256(cle.encode("utf-8")).hexdigest()


def tentative_de_trop(cle: str, *, limite: int, fenetre: int) -> bool:
    """Compte une tentative et dit si elle DÉPASSE la limite.

    La clé est hachée avant d'entrer en base : elle porte souvent une adresse
    électronique. Stocker en clair une adresse qu'on n'a pas demandé à conserver
    serait la conserver quand même, sous un autre nom.

    La fenêtre est FIXE et non glissante : sa fin est écrite à la PREMIÈRE
    tentative et aucune des suivantes ne la déplace. Une fenêtre glissante
    demanderait de garder chaque horodatage ; à cette échelle, elle achèterait de
    la précision contre de la complexité, et ce qu'on veut arrêter, c'est la
    rafale.

    Le compteur est relu SOUS VERROU : des envois simultanés se comptent l'un
    l'autre au lieu de lire tous le même total.
    """
    maintenant = timezone.now()
    fin = maintenant + timedelta(seconds=fenetre)
    with transaction.atomic():
        compteur, _ = CompteurDebit.objects.select_for_update().get_or_create(
            empreinte=_empreinte(cle), defaults={"expire_le": fin}
        )
        if compteur.expire_le <= maintenant:
            compteur.nombre = 0
            compteur.expire_le = fin
        compteur.nombre += 1
        compteur.save(update_fields=["nombre", "expire_le"])
    _purger(maintenant)
    return compteur.nombre > limite


def _purger(maintenant) -> None:
    """Efface les compteurs périmés depuis plus d'un jour.

    La marge d'un jour évite d'effacer une ligne au moment où une tentative la
    rouvre, et `skip_locked` évite que deux purges simultanées s'attendent. Un
    compteur encore ouvert n'est jamais effacé : inonder la table de clés neuves
    ne remet donc aucune limite à zéro."""
    with transaction.atomic():
        perimes = list(
            CompteurDebit.objects.select_for_update(skip_locked=True)
            .filter(expire_le__lt=maintenant - timedelta(days=1))
            .values_list("pk", flat=True)[:500]
        )
        if perimes:
            CompteurDebit.objects.filter(pk__in=perimes).delete()


def oublier(cle: str) -> None:
    """Efface le compteur d'une clé.

    Écrite pour les tests. Il n'existe pas d'écran de déblocage : le jour où
    quelqu'un se retrouvera enfermé par une limite, c'est ici qu'on viendra.
    """
    CompteurDebit.objects.filter(empreinte=_empreinte(cle)).delete()
