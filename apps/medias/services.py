"""Traitement des images téléversées : réduction et vignette.

Une photo de téléphone fait 4 000 px et quelques mégaoctets, et habillait telle
quelle une carte de 300 px. Chaque image est donc ramenée à une largeur de
travail (`LARGEUR_MAX`) et flanquée d'une **vignette** (`LARGEUR_VIGNETTE`) que
les gabarits proposent en `srcset` — le téléphone télécharge la petite. Les
dimensions sont conservées pour que chaque `<img>` réserve sa place.

Le format d'entrée est **conservé** (JPEG reste JPEG, PNG reste PNG) :
réencoder ailleurs obligerait à renommer le fichier, donc à changer son URL,
pour un gain marginal — et une image à fond transparent perdrait sa
transparence en JPEG.

Le fichier publié ne porte **aucune métadonnée** : un téléphone y écrit la
position GPS de la prise de vue, l'heure et le modèle de l'appareil. Un portrait
pris chez soi donnait l'adresse de la personne à qui téléchargeait l'image.
"""

from __future__ import annotations

import io
from pathlib import PurePosixPath

from django.core.files.base import ContentFile
from PIL import Image, ImageOps

from .models import Media

LARGEUR_MAX = 2000
LARGEUR_VIGNETTE = 600
QUALITE_JPEG = 82
# Formats que Pillow réécrit sans surprise. Un GIF (souvent animé) et tout le
# reste sont laissés INTACTS : réencoder un GIF animé le figerait.
FORMATS_TRAITES = {"JPEG", "PNG", "WEBP", "AVIF"}
# Beaucoup de téléphones enregistrent un `.jpg` à plusieurs images (relief, HDR),
# que Pillow nomme « MPO ». C'est un JPEG : on n'en garde que la photo.
ALIAS_FORMATS = {"MPO": "JPEG"}
# Ce que `Image.info` peut contenir sans rien dire de la prise de vue. Liste
# BLANCHE : une clé inconnue compte comme une métadonnée à retirer.
INFOS_TECHNIQUES = {
    *("jfif", "jfif_version", "jfif_unit", "jfif_density", "dpi", "adobe", "adobe_transform"),
    *("progressive", "progression", "interlace", "gamma", "srgb", "chromaticity", "aspect"),
    *("icc_profile", "transparency", "background", "loop", "duration", "timestamp"),
    *("default_image", "disposal", "blend", "bbox"),
}
# Segments JPEG ordinaires : en-tête JFIF, profil de couleurs, marqueur Adobe.
SEGMENTS_JPEG_TECHNIQUES = {"APP0", "APP2", "APP14"}


def preparer_media(media: Media) -> bool:
    """Réduit l'image du média et produit sa vignette.

    Retourne True si quelque chose a changé (donc s'il faut ré-enregistrer).
    Silencieux quand le fichier est absent, illisible ou d'un format qu'on ne
    réécrit pas : ce traitement est un confort, il ne doit jamais faire échouer
    un téléversement. La validation du formulaire, elle, refuse déjà ce qui
    n'est pas une image.
    """
    if media.type_media != Media.TypeMedia.IMAGE or not media.image:
        return False
    if media.largeur and (media.vignette or media.largeur <= LARGEUR_VIGNETTE):
        return False  # déjà traité : on ne rouvre pas le fichier à chaque save
    if media.est_prive and media.largeur:
        return False  # un brouillon n'a pas de vignette à attendre (voir plus bas)
    image = _ouvrir(media)
    if image is None:
        return False
    with image:
        format_source = ALIAS_FORMATS.get(image.format, image.format)
        if format_source not in FORMATS_TRAITES:
            return False
        a_nettoyer = _porte_des_metadonnees(image)
        animee = getattr(image, "n_frames", 1) > 1 and image.format != "MPO"
        if a_nettoyer and animee:
            # La seule réécriture qui garde le mouvement : toutes les images, telles quelles.
            _reecrire_en_place(media.image, _encoder_animation(image, format_source))
            a_nettoyer = False
            image.seek(0)
        # Redresse selon l'orientation EXIF : sans quoi une photo prise à la
        # verticale se retrouve couchée une fois réencodée.
        image = ImageOps.exif_transpose(image)

        if image.width > LARGEUR_MAX:
            image = _reduire(image, LARGEUR_MAX)
            a_nettoyer = True
        if a_nettoyer:
            _reecrire_en_place(media.image, _encoder(image, format_source))
        media.largeur, media.hauteur = image.size

        # Pas de vignette pour un brouillon : elle irait dans le stockage
        # PUBLIC, et une miniature d'une image qu'on protège est une fuite de
        # cette image. Elle sera produite à la publication, quand le fichier
        # rejoindra la racine web.
        if media.est_prive:
            return True

        if image.width > LARGEUR_VIGNETTE:
            vignette = _reduire(image, LARGEUR_VIGNETTE)
            if media.vignette:  # reprise du stock : l'ancienne ne resterait que perdue
                media.vignette.delete(save=False)
            media.vignette.save(
                _nom_vignette(media.fichier.name),
                ContentFile(_encoder(vignette, format_source)),
                save=False,
            )
            media.vignette_largeur, media.vignette_hauteur = vignette.size
    return True


def _porte_des_metadonnees(image: Image.Image) -> bool:
    """Vrai si le fichier porte autre chose que l'image : EXIF, XMP, IPTC, textes…

    Un fichier déjà propre n'est pas réécrit : chaque passage en JPEG coûte un
    peu de qualité, et la commande de reprise repasse sur tout le stock."""
    if image.format == "MPO" or set(image.info) - INFOS_TECHNIQUES:
        return True
    segments = {nom for nom, _ in getattr(image, "applist", [])}
    return bool(segments - SEGMENTS_JPEG_TECHNIQUES)


def _ouvrir(media: Media) -> Image.Image | None:
    """Ouvre l'image du média, ou None si le fichier est absent/illisible."""
    try:
        with media.image.open("rb") as source:
            # En mémoire : une image animée relit son fichier à chaque vue, bien
            # après que celui-ci a été refermé.
            image = Image.open(io.BytesIO(source.read()))
        image.load()
        return image
    except Exception:  # noqa: BLE001 — fichier manquant, tronqué, non image…
        return None


def _reduire(image: Image.Image, largeur: int) -> Image.Image:
    """Copie réduite à `largeur`, hauteur proportionnelle (jamais agrandie)."""
    hauteur = round(image.height * largeur / image.width)
    return image.resize((largeur, hauteur), Image.LANCZOS)


def _encoder(image: Image.Image, format_source: str) -> bytes:
    """Encode l'image dans SON format d'origine, en aplatissant si besoin.

    Seuls passent les pixels, la transparence et le profil de couleurs : selon le
    format, Pillow recopierait sinon de lui-même l'EXIF ou le commentaire."""
    tampon = io.BytesIO()
    image = image.copy()
    image.info = {
        cle: valeur for cle, valeur in image.info.items() if cle in ("icc_profile", "transparency")
    }
    profil = image.info.get("icc_profile")
    if format_source == "JPEG":
        # Le JPEG ne connaît pas la transparence : une image RGBA/P lèverait.
        if image.mode not in ("RGB", "L"):
            if image.mode == "CMYK":
                profil = None  # il décrit des encres : posé sur du RVB, il fausserait tout
            image = image.convert("RGB")
        image.save(
            tampon,
            "JPEG",
            quality=QUALITE_JPEG,
            optimize=True,
            progressive=True,
            icc_profile=profil,
        )
    elif format_source == "PNG":
        image.save(tampon, "PNG", optimize=True, icc_profile=profil)
    else:
        image.save(tampon, format_source, icc_profile=profil or b"")
    return tampon.getvalue()


def _encoder_animation(image: Image.Image, format_source: str) -> bytes:
    """Réécrit une image animée sans ses métadonnées, toutes ses vues gardées."""
    tampon = io.BytesIO()
    options = {"exif": b""} if format_source == "PNG" else {"exif": b"", "xmp": b""}
    image.save(tampon, format_source, save_all=True, **options)
    return tampon.getvalue()


def _reecrire_en_place(champ, octets: bytes) -> None:
    """Réécrit le fichier sous le MÊME nom.

    Passer par `champ.save()` ferait naître un second fichier — Django suffixe
    un nom déjà pris — et changerait l'URL en laissant l'original derrière.
    L'image vient d'être téléversée : personne ne l'a encore vue."""
    nom = champ.name
    champ.storage.delete(nom)
    champ.storage.save(nom, ContentFile(octets))


def _nom_vignette(nom_fichier: str) -> str:
    chemin = PurePosixPath(nom_fichier)
    return f"{chemin.stem}-vignette{chemin.suffix}"
