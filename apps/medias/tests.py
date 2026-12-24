"""Tests du domaine « Médias » : préparation des images téléversées.

Le traitement (réduction + vignette) est un CONFORT posé sur le chemin de
l'enregistrement : il doit alléger ce qui est trop lourd, ne rien refaire à
chaque `save`, et ne jamais faire échouer un téléversement — pas même sur un
fichier qui n'est pas une image.
"""

from __future__ import annotations

import io

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from PIL import Image, ImageCms

from apps.medias.models import Media
from apps.medias.services import LARGEUR_MAX, LARGEUR_VIGNETTE


def _octets(largeur, hauteur, format="JPEG", mode="RGB"):
    """Une vraie image, pour que Pillow ait quelque chose à ouvrir."""
    tampon = io.BytesIO()
    couleur = (200, 30, 60) if mode == "RGB" else (200, 30, 60, 128)
    Image.new(mode, (largeur, hauteur), couleur).save(tampon, format)
    return tampon.getvalue()


def _media(nom="lot17-photo.jpg", largeur=3000, hauteur=4000, format="JPEG", mode="RGB"):
    return Media.objects.create(
        fichier=SimpleUploadedFile(nom, _octets(largeur, hauteur, format, mode)),
        alt="Une photo",
    )


def test_une_image_trop_large_est_reduite(db):
    """Une photo de téléphone fait 4 000 px : elle habillait telle quelle une
    carte de 300. Le fichier servi est réécrit SOUS LE MÊME NOM — passer par
    `save()` en laisserait deux, et changerait l'URL."""
    octets_origine = _octets(3000, 4000)
    # Nom distinctif : le dossier de médias des tests est partagé par toute la
    # suite, et Django suffixe un nom déjà pris — l'assertion sur le nom dirait
    # alors le contraire de ce qu'elle vérifie.
    media = Media.objects.create(
        fichier=SimpleUploadedFile("lot17-reduite.jpg", octets_origine), alt="Une photo"
    )

    media.refresh_from_db()
    assert media.largeur == LARGEUR_MAX
    assert media.hauteur == 2667  # ratio conservé (4000 × 2000 / 3000)
    assert media.fichier.size < len(octets_origine)
    assert media.fichier.name.endswith("lot17-reduite.jpg")


def test_une_vignette_accompagne_l_image(db):
    """C'est elle que le `srcset` propose au téléphone."""
    media = _media()
    media.refresh_from_db()

    assert media.vignette
    assert media.vignette_largeur == LARGEUR_VIGNETTE
    assert media.vignette_hauteur == 800
    assert media.vignette.size < media.fichier.size


def test_une_petite_image_garde_sa_taille_et_n_a_pas_de_vignette(db):
    """En dessous de la largeur de vignette, une variante ne servirait à rien :
    le `srcset` n'aurait que deux fois le même fichier."""
    media = _media("lot17-petite.png", largeur=400, hauteur=300, format="PNG")
    media.refresh_from_db()

    assert (media.largeur, media.hauteur) == (400, 300)
    assert not media.vignette


def test_le_traitement_ne_se_rejoue_pas_a_chaque_enregistrement(db):
    """Sans ce garde, chaque `save` rouvrait le fichier et le réencodait — une
    perte de qualité à chaque passage, et une image relue pour rien."""
    media = _media()
    media.refresh_from_db()
    taille = media.fichier.size
    vignette = media.vignette.name

    media.legende = "Vue de la salle"
    media.save()

    media.refresh_from_db()
    assert media.fichier.size == taille
    assert media.vignette.name == vignette


def test_remplacer_le_fichier_refait_dimensions_et_vignette(db):
    """Sinon le média annonce les dimensions de l'image d'AVANT, et sert une
    vignette qui ne la montre plus."""
    media = _media()
    media.refresh_from_db()
    ancienne = media.vignette.name

    media.fichier = SimpleUploadedFile("lot17-autre.jpg", _octets(1800, 1200))
    media.save()

    media.refresh_from_db()
    assert (media.largeur, media.hauteur) == (1800, 1200)
    assert media.vignette.name != ancienne
    assert media.vignette_hauteur == 400  # 1200 × 600 / 1800


def test_un_png_transparent_reste_un_png(db):
    """Réencoder en JPEG « pour gagner des octets » aplatirait la transparence
    et obligerait à renommer le fichier, donc à changer son URL."""
    media = _media("lot17-logo.png", largeur=2400, hauteur=2400, format="PNG", mode="RGBA")
    media.refresh_from_db()

    assert media.fichier.name.endswith(".png")
    with media.fichier.open("rb") as fichier:
        image = Image.open(fichier)
        assert image.format == "PNG"
        assert image.mode in ("RGBA", "LA", "P")


def test_un_fichier_illisible_n_empeche_pas_l_enregistrement(db):
    """Le traitement est un confort : un fichier tronqué, ou un chemin qui ne
    pointe sur rien (fixtures, import), ne doit pas faire tomber le média."""
    casse = Media.objects.create(
        fichier=SimpleUploadedFile("lot17-faux.jpg", b"ceci n'est pas une image"), alt="x"
    )
    fantome = Media.objects.create(fichier="medias/2020/01/absente.jpg", alt="y")

    for media in (casse, fantome):
        media.refresh_from_db()
        assert media.largeur is None
        assert not media.vignette


def test_la_commande_traite_les_medias_deja_en_base(db):
    """Les médias téléversés avant ce traitement n'ont ni dimensions ni
    vignette : le passage ne se déclenche qu'à l'enregistrement."""
    media = _media()
    # On remet l'état d'avant, comme si le média datait du dépôt d'hier.
    Media.objects.filter(pk=media.pk).update(
        largeur=None, hauteur=None, vignette="", vignette_largeur=None, vignette_hauteur=None
    )

    call_command("preparer_medias")

    media.refresh_from_db()
    assert media.largeur == LARGEUR_MAX
    assert media.vignette


def test_une_image_de_brouillon_est_reduite_mais_sans_vignette(db):
    """Une image pas encore publiée est traitée comme les autres — l'aperçu ne
    doit pas télécharger l'original de 5 Mio — mais SANS vignette : celle-ci
    irait dans le stockage public, et une miniature d'une image qu'on protège
    est une fuite de cette image."""
    media = Media.objects.create(
        fichier_prive=SimpleUploadedFile("brouillon.jpg", _octets(3000, 4000)),
        alt="Portrait de brouillon",
    )

    assert media.est_prive is True
    assert media.largeur == LARGEUR_MAX
    assert not media.vignette


def test_la_commande_reprend_aussi_les_images_de_brouillon(db):
    """Elle écartait les médias sur le seul `fichier` : un média de brouillon
    porte bien une image, simplement pas dans la racine web. Le filtre aveugle
    les aurait laissés sans dimensions pour toujours — donc sans place réservée
    dans l'écran d'édition."""
    media = Media.objects.create(
        fichier_prive=SimpleUploadedFile("repris.jpg", _octets(1200, 900)),
        alt="Portrait de brouillon",
    )
    Media.objects.filter(pk=media.pk).update(largeur=None, hauteur=None)

    call_command("preparer_medias")

    media.refresh_from_db()
    assert media.largeur == 1200
    assert not media.vignette  # toujours pas : le média n'est pas publié


# --- Métadonnées (audit de décembre 2026) ------------------------------------

BALISE_GPS, BALISE_DESCRIPTION, BALISE_ORIENTATION = 0x8825, 0x010E, 0x0112
SECRET = b"SECRETGPS"


def _exif(orientation=None):
    exif = Image.Exif()
    exif[BALISE_DESCRIPTION] = SECRET.decode()
    exif[BALISE_GPS] = {1: "N", 2: (46.0, 35.0, 0.0), 3: "E", 4: (0.0, 20.0, 0.0)}
    if orientation:
        exif[BALISE_ORIENTATION] = orientation
    return exif


def _photo(format, taille=(1600, 1200), **options):
    tampon = io.BytesIO()
    Image.new("RGB", taille, (200, 30, 60)).save(tampon, format, exif=_exif(), **options)
    return tampon.getvalue()


def _lire(champ):
    with champ.open("rb") as fichier:
        return fichier.read()


@pytest.mark.parametrize("largeur", [500, 1600, 2600])
@pytest.mark.parametrize("format", ["JPEG", "PNG", "WEBP", "AVIF"])
def test_aucune_photo_ne_garde_sa_position_gps(db, format, largeur):
    """Seules les images de plus de 2 000 px étaient réécrites : une photo de
    1 600 px publiait l'endroit où elle avait été prise."""
    octets = _photo(format, (largeur, 400))
    assert SECRET in octets  # témoin : le fichier de départ en porte bien
    media = Media.objects.create(
        fichier=SimpleUploadedFile(f"gps-{largeur}.{format.lower()}", octets), alt="x"
    )
    for champ in filter(None, (media.fichier, media.vignette)):
        publie = _lire(champ)
        assert SECRET not in publie
        image = Image.open(io.BytesIO(publie))
        assert image.format == format
        assert not image.getexif()


def test_le_brouillon_est_nettoye_lui_aussi(db):
    media = Media.objects.create(
        fichier_prive=SimpleUploadedFile("gps.jpg", _photo("JPEG")), alt="x"
    )
    assert SECRET not in _lire(media.fichier_prive)


def test_un_jpeg_de_telephone_a_plusieurs_images_est_nettoye(db):
    """Relief, HDR : Pillow le nomme « MPO », et il échappait à tout traitement."""
    tampon = io.BytesIO()
    Image.new("RGB", (1600, 1200)).save(
        tampon,
        "MPO",
        save_all=True,
        append_images=[Image.new("RGB", (400, 300))],
        exif=_exif(),
    )
    assert Image.open(io.BytesIO(tampon.getvalue())).format == "MPO"
    media = Media.objects.create(fichier=SimpleUploadedFile("hdr.jpg", tampon.getvalue()), alt="x")
    publie = _lire(media.fichier)
    assert SECRET not in publie
    assert Image.open(io.BytesIO(publie)).format == "JPEG"
    assert media.vignette


def test_commentaire_et_xmp_sont_retires_mais_pas_le_profil_de_couleurs(db):
    """Sans son profil, une photo d'iPhone change de couleurs."""
    profil = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    octets = _photo("JPEG", comment=SECRET, xmp=b"<x>" + SECRET + b"</x>", icc_profile=profil)
    media = Media.objects.create(fichier=SimpleUploadedFile("xmp.jpg", octets), alt="x")
    for champ in (media.fichier, media.vignette):
        publie = _lire(champ)
        assert SECRET not in publie
        assert Image.open(io.BytesIO(publie)).info["icc_profile"] == profil


def test_une_photo_couchee_reste_droite_une_fois_nettoyee(db):
    """L'orientation est une métadonnée : elle s'applique avant de disparaître."""
    tampon = io.BytesIO()
    Image.new("RGB", (1600, 1200)).save(tampon, "JPEG", exif=_exif(orientation=6))
    media = Media.objects.create(
        fichier=SimpleUploadedFile("couchee.jpg", tampon.getvalue()), alt="x"
    )
    assert (media.largeur, media.hauteur) == (1200, 1600)
    assert Image.open(io.BytesIO(_lire(media.fichier))).size == (1200, 1600)


@pytest.mark.parametrize("format", ["PNG", "WEBP", "AVIF"])
def test_une_animation_est_nettoyee_sans_se_figer(db, format):
    tampon = io.BytesIO()
    vues = [Image.new("RGB", (300, 200), c) for c in ("red", "green", "blue")]
    vues[0].save(tampon, format, save_all=True, append_images=vues[1:], exif=_exif())
    assert SECRET in tampon.getvalue()
    media = Media.objects.create(
        fichier=SimpleUploadedFile(f"anim.{format.lower()}", tampon.getvalue()), alt="x"
    )
    publie = _lire(media.fichier)
    assert SECRET not in publie
    assert Image.open(io.BytesIO(publie)).n_frames == 3


def test_une_image_deja_propre_n_est_pas_reecrite(db):
    """Chaque réécriture d'un JPEG coûte de la qualité ; la reprise du stock
    repasse partout."""
    octets = _octets(1600, 1200)
    media = _media("propre.jpg", largeur=1600, hauteur=1200)
    assert _lire(media.fichier) == octets


def test_la_reprise_nettoie_le_stock_sans_laisser_de_vignette_perdue(db):
    media = _media("stock.jpg", largeur=1600, hauteur=1200)
    ancienne = media.vignette.name
    media.fichier.storage.delete(media.fichier.name)
    media.fichier.storage.save(media.fichier.name, ContentFile(_photo("JPEG")))

    call_command("preparer_medias", "--tout")

    media.refresh_from_db()
    assert SECRET not in _lire(media.fichier)
    assert media.vignette
    if media.vignette.name != ancienne:
        assert not media.vignette.storage.exists(ancienne)
