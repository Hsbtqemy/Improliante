"""Modèles du domaine « Cœur associatif » : identité et socle partagé.

- `Utilisateur` : modèle utilisateur du projet (AUTH_USER_MODEL). Identique au
  `User` de Django en v1, mais défini dès le départ pour rester extensible
  (login par e-mail, champs d'authentification, 2FA) sans migration lourde.
- `Membre` : profil associatif rattaché à un `Utilisateur` (OneToOne). Porte
  les informations propres à l'association et à la présentation publique.
- `BrouillonPageArtiste` : le travail en cours d'un artiste sur sa page
  publique. Le public lit `Membre` ; publier recopie le brouillon dessus.
- `Lieu` : lieu réutilisable (salles, théâtres) référencé par l'agenda.
"""

from __future__ import annotations

import base64
import functools
import mimetypes

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.urls import reverse

from apps.common.models import Horodatage
from apps.common.stockage import StockagePrive


class Utilisateur(AbstractUser):
    """Utilisateur du projet — modèle d'authentification (AUTH_USER_MODEL).

    En v1, aucun champ n'est ajouté : on hérite tel quel d'`AbstractUser`. Le
    seul fait de le déclarer dès maintenant permet d'étendre l'authentification
    plus tard (e-mail comme identifiant, etc.) sans la migration délicate d'un
    changement de modèle utilisateur en cours de projet.
    """

    class Meta(AbstractUser.Meta):
        verbose_name = "utilisateur"
        verbose_name_plural = "utilisateurs"

    @property
    def nom_lisible(self) -> str:
        """Le nom de la personne s'il est connu, sinon l'identifiant du compte."""
        membre = getattr(self, "membre", None)
        return str(membre) if membre else self.get_full_name() or self.username


class ContenuPublicArtiste(models.Model):
    """Les champs éditoriaux qu'un artiste donne à voir sur sa page publique.

    Ils existent en DEUX exemplaires : sur `Membre`, qui porte la version
    **publiée** — celle que le site sert —, et sur `BrouillonPageArtiste`, qui
    porte le travail en cours. Publier, c'est recopier le second dans le
    premier, d'un seul coup.

    Le jeu est abstrait pour que les deux ne puissent pas diverger : ajouter un
    champ éditorial ici l'ajoute des deux côtés, et le service de publication le
    recopie sans qu'on ait à y penser — la liste des champs recopiés se DÉDUIT
    de cette classe, elle ne se tient pas à la main. Une liste tenue à la main
    aurait été une consigne, et une consigne s'oublie : le champ oublié serait
    alors un champ que « Publier » ne recopierait pas, sans que rien ne le dise.
    """

    role_public = models.CharField(
        "rôle public",
        max_length=200,
        blank=True,
        help_text="Ex. « Comédienne, mise en scène » — affiché sur la fiche publique.",
    )
    bio = models.TextField("biographie", blank=True)
    site_web = models.URLField("site web", blank=True)
    # Distincts de `Membre.email` (identifiant de connexion) et de
    # `Membre.telephone` (connu du seul bureau) : ces deux-là ne sortent jamais.
    # Le choix de la personne EST la saisie : vide, rien ne s'affiche.
    email_public = models.EmailField(
        "e-mail public",
        blank=True,
        help_text="Affiché sur votre page et sur celle des spectacles que vous portez. "
        "Vide, rien ne s'affiche.",
    )
    telephone_public = models.CharField(
        "téléphone public",
        max_length=32,
        blank=True,
        help_text="Affiché aux mêmes endroits. Vide, rien ne s'affiche.",
    )
    photo = models.ForeignKey(
        "medias.Media",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="photo",
        help_text="Portrait affiché sur la fiche publique (si le membre est visible).",
    )
    # On garde l'IDENTIFIANT, pas l'adresse saisie. Une URL stockée telle quelle
    # devrait être re-validée à CHAQUE rendu, et il suffirait d'un gabarit qui
    # oublie de le faire pour qu'une adresse quelconque parte dans un `src`.
    # L'identifiant, lui, ne peut rien désigner d'autre qu'une vidéo YouTube :
    # le gabarit reconstruit l'adresse à partir d'un fournisseur qu'il choisit.
    # Onze caractères : c'est la longueur d'un identifiant YouTube.
    video_youtube = models.CharField(
        "vidéo YouTube",
        max_length=11,
        blank=True,
        help_text="Identifiant de la vidéo, déduit de l'adresse que vous collez.",
    )
    video_titre = models.CharField(
        "titre de la vidéo",
        max_length=150,
        blank=True,
        help_text="Sert de nom au bouton de lecture — « Lire la vidéo » seul ne dit rien.",
    )
    video_texte = models.TextField(
        "à propos de la vidéo",
        blank=True,
        help_text="Quelques lignes pour situer l'extrait (facultatif).",
    )
    video_couverture = models.ForeignKey(
        "medias.Media",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="couverture de la vidéo",
        help_text="Image affichée avant le clic. À défaut, le bloc reste typographique.",
    )

    class Meta:
        abstract = True

    @property
    def contenu_public(self) -> dict:
        """Les champs éditoriaux et leurs valeurs, pour comparer ou recopier."""
        return {nom: getattr(self, nom) for nom in CHAMPS_PUBLICS_ARTISTE}


# Déduits du jeu partagé, pas récités : ajouter un champ éditorial à
# `ContenuPublicArtiste` suffit à ce que la comparaison et la publication le
# prennent en compte. `attname` plutôt que `name` — donc `photo_id` — parce que
# comparer deux `Media` chargés séparément comparerait des objets et non des
# identités.
CHAMPS_PUBLICS_ARTISTE = tuple(f.attname for f in ContenuPublicArtiste._meta.fields)


@functools.cache
def champs_images_artiste() -> tuple[str, ...]:
    """Les champs du jeu partagé qui désignent un `Media`.

    Déduits, comme `CHAMPS_PUBLICS_ARTISTE`, et pour la même raison : trois
    endroits doivent traiter CHAQUE image d'un brouillon — la publication, qui
    la fait passer dans le stockage public ; la route qui la sert, qui décide
    des droits sur le rattachement ; et l'écran d'édition. Une liste tenue à la
    main serait une consigne, et une consigne s'oublie. Le champ oublié serait
    ici une image qui reste privée sur une page publiée — un cadre vide — ou,
    pire, une image qu'aucun rattachement ne couvre plus.

    On lit le modèle CONCRET et non la classe abstraite : sur un modèle
    abstrait, une relation déclarée par chaîne n'est jamais résolue — il n'entre
    pas dans le registre des applications, si bien que `related_model` reste
    littéralement « medias.Media ». Interrogée là, la déduction rendait un tuple
    VIDE : la publication n'aurait plus rien publié, la route n'aurait plus rien
    couvert, et rien ne l'aurait dit.

    L'intersection avec le jeu partagé garde la déduction honnête : un `Media`
    attaché plus tard au seul `Membre`, hors du jeu, n'entrerait pas ici.

    Une fonction et non une constante : la résolution demande que les
    applications soient chargées. Le résultat est mis en cache — les champs d'un
    modèle ne changent pas en cours d'exécution.
    """
    from apps.medias.models import Media

    partages = {champ.name for champ in ContenuPublicArtiste._meta.fields}
    return tuple(
        champ.name
        for champ in BrouillonPageArtiste._meta.fields
        if champ.name in partages and champ.many_to_one and champ.related_model is Media
    )


class Membre(ContenuPublicArtiste):
    """Fiche d'une personne connue de l'association (adhérent, comédien…).

    `Membre` porte l'identité (prénom, nom, e-mail) ; le compte de connexion
    (`user`) est **optionnel** : un adhérent peut exister sans accès en ligne.
    À l'inverse, tout `Utilisateur` n'est pas forcément un `Membre` (compte
    technique). L'espace membre s'appuie sur `request.user.membre` (règle
    anti-IDOR : toujours filtrer par le membre connecté).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="membre",
        verbose_name="compte utilisateur",
        null=True,
        blank=True,
        help_text="Compte de connexion, si la personne a un accès en ligne (facultatif).",
    )
    prenom = models.CharField("prénom", max_length=150, blank=True)
    nom = models.CharField("nom", max_length=150, blank=True)
    slug = models.SlugField(
        "adresse de la page",
        max_length=160,
        unique=True,
        blank=True,
        help_text=(
            "Fin de l'adresse publique : /@prenom-nom. Rempli tout seul à la création "
            "et volontairement figé ensuite — le modifier casse les liens déjà partagés."
        ),
    )
    email = models.EmailField(
        "e-mail",
        blank=True,
        help_text="Sert d'identifiant de connexion si un accès en ligne est ouvert.",
    )
    telephone = models.CharField("téléphone", max_length=32, blank=True)
    visible_sur_site = models.BooleanField(
        "visible sur le site public",
        default=False,
        help_text="La fiche n'apparaît sur le site public que si cette case est cochée.",
    )
    mis_en_avant = models.BooleanField(
        "à la une",
        default=False,
        help_text="Membre mis en avant dans la vedette (accordéon) de la page association.",
    )
    actif = models.BooleanField("membre actif", default=True)
    date_adhesion = models.DateField(
        "date d'entrée dans l'association",
        null=True,
        blank=True,
    )
    date_creation = models.DateTimeField("créé le", auto_now_add=True)
    date_modification = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        verbose_name = "membre"
        verbose_name_plural = "membres"
        ordering = ["nom", "prenom"]

    @property
    def nom_complet(self) -> str:
        """Prénom + nom saisis sur la fiche (chaîne vide si aucun des deux)."""
        return f"{self.prenom} {self.nom}".strip()

    @property
    def nom_liste(self) -> str:
        """Identité « nom prénom » (nom de famille d'abord), pour les listes triées."""
        if self.nom or self.prenom:
            return f"{self.nom} {self.prenom}".strip()
        return str(self)

    @property
    def a_un_compte(self) -> bool:
        """Vrai si la personne a un compte de connexion rattaché."""
        return self.user_id is not None

    def save(self, *args, **kwargs):
        """Attribue le slug à la création s'il manque.

        Volontairement seulement s'il est vide : le slug ne suit PAS un
        changement de nom. L'adresse `/@prenom-nom` circule (réseaux, affiches,
        signatures) et la régénérer à chaque correction d'orthographe casserait
        des liens sans prévenir personne. Le bureau peut la changer à la main,
        en connaissance de cause."""
        if not self.slug:
            from .services import slug_membre_unique  # tardif : services importe les modèles

            self.slug = slug_membre_unique(self)
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("vitrine:membre", args=[self.slug])

    def __str__(self) -> str:
        if self.nom_complet:
            return self.nom_complet
        if self.email:
            return self.email
        if self.user_id:
            return self.user.get_username()
        return "Nouveau membre"


class BrouillonPageArtiste(Horodatage, ContenuPublicArtiste):
    """Le travail en cours d'un artiste sur sa page publique.

    Le public lit `Membre`, jamais ce modèle : tant que rien n'est publié, une
    retouche de biographie ne change rien au site. Publier recopie ces champs
    sur le `Membre`, d'un seul coup et sous verrou.

    Pourquoi ici et pas une « révision » versionnée : à une dizaine de pages
    éditées une ou deux fois l'an, un historique de versions ne se relirait
    jamais. La décision est datée du 13 septembre 2026 (`pilotage/VIT-4.md`).

    Ce que ce modèle ne couvre PAS, et qui part donc en ligne tout de suite :
    les liens de réseaux sociaux (`LienReseau`), qui sont une liste et non une
    présentation. L'écran le dit là où le geste se fait.
    """

    membre = models.OneToOneField(
        Membre,
        on_delete=models.CASCADE,
        related_name="brouillon_page",
        verbose_name="membre",
    )
    modifie_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="dernière modification par",
    )
    # « Dernier enregistrement… » et « Version publique… » : l'écran d'édition
    # doit pouvoir dire les deux, sinon l'artiste ne sait pas ce que le public
    # voit. `date_modification` porte le premier, ces deux champs le second.
    publie_le = models.DateTimeField("publié le", null=True, blank=True)
    publie_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="publié par",
    )

    class Meta:
        verbose_name = "brouillon de page artiste"
        verbose_name_plural = "brouillons de pages artistes"

    def __str__(self) -> str:
        return f"Brouillon de {self.membre}"


class LienReseau(models.Model):
    """Lien vers un réseau social (ou autre) rattaché à un `Membre`.

    Liste flexible (0..n) plutôt que des champs fixes : on peut ajouter
    n'importe quel réseau, dans l'ordre voulu. Le `libelle` sert à nommer un
    lien « Autre » (sinon on affiche le libellé du réseau)."""

    class Reseau(models.TextChoices):
        INSTAGRAM = "instagram", "Instagram"
        FACEBOOK = "facebook", "Facebook"
        YOUTUBE = "youtube", "YouTube"
        TIKTOK = "tiktok", "TikTok"
        LINKEDIN = "linkedin", "LinkedIn"
        BLUESKY = "bluesky", "Bluesky"
        MASTODON = "mastodon", "Mastodon"
        AUTRE = "autre", "Autre"

    membre = models.ForeignKey(
        "coeur.Membre",
        on_delete=models.CASCADE,
        related_name="liens_reseaux",
        verbose_name="membre",
    )
    reseau = models.CharField("réseau", max_length=20, choices=Reseau.choices)
    url = models.URLField(
        "adresse du profil",
        help_text=(
            "Le lien complet vers votre page sur ce réseau, "
            "par exemple https://www.instagram.com/mon-compte/ — pas un pseudonyme."
        ),
    )
    libelle = models.CharField(
        "libellé",
        max_length=80,
        blank=True,
        help_text="Nom affiché si « Autre » (sinon le nom du réseau est utilisé).",
    )
    ordre = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "lien réseau social"
        verbose_name_plural = "liens réseaux sociaux"
        ordering = ["ordre", "id"]

    def __str__(self) -> str:
        return f"{self.libelle or self.get_reseau_display()} — {self.url}"

    @property
    def nom_affiche(self) -> str:
        """Libellé à afficher : le libellé libre s'il existe, sinon le réseau."""
        return self.libelle or self.get_reseau_display()


class ParametresAssociation(models.Model):
    """Identité légale de l'association (instance unique, éditable en admin).

    Sert d'en-tête aux documents officiels — d'abord les reçus fiscaux (Cerfa
    n° 11580), plus tard factures et courriers. Jamais codée en dur (règle 8).
    """

    # Le nom est déjà affirmé en dur cinq fois dans `base.html` (titre, logo,
    # pied, Open Graph). Un défaut vide y contredisait le reste du site et
    # vidait le titre de la page d'accueil, qui en dépend depuis qu'elle
    # porte sur l'association.
    nom = models.CharField(max_length=200, default="L'Improliante")
    objet = models.TextField(
        "objet de l'association",
        blank=True,
        help_text="Tel que déclaré (figure sur le reçu fiscal). À ne pas confondre "
        "avec la présentation publique : celui-ci est l'objet statutaire, en langue "
        "juridique, et il est imprimé sur les documents officiels.",
    )

    # Présentation publique — distincte de `objet`, qui est statutaire. C'est ce
    # texte qui porte la page d'accueil et la page « L'association » : il vivait
    # en dur dans deux gabarits, donc hors de portée du bureau.
    accroche = models.CharField(
        "accroche",
        max_length=120,
        blank=True,
        default="le spectacle vivant, en pleine lumière.",
        help_text="Une ligne, sous le nom, en grand sur la page d'accueil.",
    )
    presentation = models.TextField(
        "présentation publique",
        blank=True,
        default=(
            "L'Improliante est une association de spectacle vivant. Elle porte ses "
            "propres créations et accompagne les projets de ses membres."
        ),
        help_text="Deux ou trois phrases. Affichées sur la page d'accueil et en "
        "tête de la page « L'association ».",
    )
    adresse = models.CharField(max_length=255, blank=True)
    code_postal = models.CharField("code postal", max_length=16, blank=True)
    ville = models.CharField(max_length=120, blank=True)

    # Coordonnées PUBLIQUES, affichées sur la page de contact. L'adresse
    # ci-dessus est l'adresse DÉCLARÉE : très souvent le domicile d'un membre.
    # Elle ne sort donc jamais toute seule — d'où l'opt-in explicite.
    email_public = models.EmailField(
        "e-mail public",
        blank=True,
        help_text="Affiché sur la page Contact. À distinguer de CONTACT_EMAIL "
        "(variable d'environnement), qui est la destination technique des "
        "messages du formulaire et n'est jamais montrée.",
    )
    telephone_public = models.CharField("téléphone public", max_length=40, blank=True)
    afficher_adresse_postale = models.BooleanField(
        "afficher l'adresse postale sur le site",
        default=False,
        help_text="L'adresse déclarée plus haut est souvent le domicile d'un "
        "membre : elle reste privée tant que cette case n'est pas cochée.",
    )

    # Mentions légales du site. Le siège y est saisi à part de l'adresse déclarée
    # ci-dessus : l'écrire ici, c'est le publier, sans passer par la case.
    siege_public = models.CharField(
        "siège affiché",
        max_length=255,
        blank=True,
        default="Chez Poitiers jeunes, 49 rue de la Cathédrale, 86000 Poitiers",
        help_text="Tel qu'écrit dans les statuts. Publié sur la page Mentions légales.",
    )
    responsable_publication = models.CharField(
        "responsable de publication",
        max_length=200,
        blank=True,
        help_text="Prénom, nom et fonction. Dans une association, c'est la présidence.",
    )
    hebergeur = models.TextField(
        "hébergeur du site",
        blank=True,
        help_text="Nom, adresse et téléphone de l'entreprise qui héberge le site.",
    )

    numero_rna = models.CharField("n° RNA", max_length=20, blank=True)
    numero_siret = models.CharField("SIRET", max_length=20, blank=True)

    # Fondement de la déduction fiscale (art. 200 / 238 bis du CGI selon le cas).
    article_cgi = models.CharField("article du CGI", max_length=20, default="200")

    # Un seul mécanisme de signature : le modèle `Signataire`, qui porte la
    # qualité, la mention de délégation et l'image. Ce défaut est PRÉSÉLECTIONNÉ
    # à la création d'un devis, d'une facture ou d'un reçu — jamais appliqué au
    # rendu : ce qu'on voit à l'écran est ce qui s'imprime, et changer le défaut
    # ne réécrit pas ce que porte une pièce déjà saisie.
    signataire_par_defaut = models.ForeignKey(
        "coeur.Signataire",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="signataire par défaut",
        help_text="Proposé d'office sur chaque nouveau document ; modifiable pièce par pièce.",
    )

    # Coordonnées de règlement, imprimées sur devis et factures (facultatif).
    iban = models.CharField("IBAN", max_length=34, blank=True)
    bic = models.CharField("BIC", max_length=11, blank=True)
    mention_tva = models.CharField(
        "mention de TVA",
        max_length=200,
        blank=True,
        help_text="Ex. « TVA non applicable, art. 293 B du CGI » (association non assujettie).",
    )

    # Fonctions que l'association peut mettre en veille. Une fonction masquée
    # quitte les menus et les rappels ; ses données et ses adresses demeurent, et
    # la recocher suffit à la retrouver telle quelle (décision du 24 déc. 2026).
    module_budget = models.BooleanField(
        "budget",
        default=False,
        help_text="Recettes, dépenses, bilan de saison et aperçu des finances.",
    )
    module_assemblees = models.BooleanField(
        "assemblées générales",
        default=False,
        help_text="Convocations, présences, pouvoirs, votes et comptes-rendus en ligne.",
    )
    module_recus = models.BooleanField(
        "reçus fiscaux",
        default=False,
        help_text="Émission des reçus pour les dons et les cotisations.",
    )

    class Meta:
        verbose_name = "paramètres de l'association"
        verbose_name_plural = "paramètres de l'association"

    def __str__(self) -> str:
        return self.nom or "Paramètres de l'association"

    def save(self, *args, **kwargs):
        """Force une instance unique (singleton, pk=1)."""
        self.pk = 1
        super().save(*args, **kwargs)

    def adresse_affichable(self) -> str:
        """L'adresse postale, et seulement si sa publication a été demandée.

        Passer par une méthode plutôt que par trois conditions de gabarit : la
        décision « publier ou non le domicile d'un membre » se prend à UN seul
        endroit, et se teste."""
        if not self.afficher_adresse_postale:
            return ""
        commune = " ".join(x for x in (self.code_postal, self.ville) if x)
        return ", ".join(x for x in (self.adresse, commune) if x)

    @classmethod
    def load(cls) -> ParametresAssociation:
        """Retourne l'unique instance, en la créant au besoin."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class ContactPublic(models.Model):
    """Interlocuteur affiché sur la page de contact.

    Distinct de `Membre` : un contact public est d'abord une FONCTION
    (« Réservations », « Contact presse ») qui peut n'être portée par personne
    de nommé, ou l'être par quelqu'un d'extérieur à l'association. Rattaché aux
    paramètres — qui sont un singleton — pour être édité sur le même écran."""

    parametres = models.ForeignKey(
        "coeur.ParametresAssociation",
        on_delete=models.CASCADE,
        related_name="contacts_publics",
    )
    role = models.CharField(
        "rôle",
        max_length=120,
        help_text="Ex. « Réservations », « Contact presse », « Présidence ».",
    )
    nom = models.CharField(
        max_length=200,
        blank=True,
        help_text="Facultatif : une fonction peut être publiée sans nommer personne.",
    )
    email = models.EmailField(blank=True)
    telephone = models.CharField("téléphone", max_length=40, blank=True)
    ordre = models.PositiveSmallIntegerField("ordre d'affichage", default=0)

    class Meta:
        ordering = ["ordre", "role"]
        verbose_name = "contact public"
        verbose_name_plural = "contacts publics"

    def __str__(self) -> str:
        return f"{self.role} — {self.nom}" if self.nom else self.role


class Signataire(models.Model):
    """Personne habilitée à signer des documents (facture, devis, reçu).

    Peut être un membre du bureau (représentation de droit) ou un·e délégataire
    (délégation de signature actée par le bureau/CA — d'où `mention_delegation`).
    La signature est optionnelle sur les documents : un signataire n'est apposé
    que si on le choisit. L'image de signature est stockée en privé et embarquée
    dans le PDF au rendu (jamais exposée par une URL publique)."""

    nom = models.CharField(max_length=200)
    qualite = models.CharField(
        "qualité", max_length=120, help_text="Ex. président·e, trésorier·e, délégué·e."
    )
    mention_delegation = models.CharField(
        "mention de délégation",
        max_length=255,
        blank=True,
        help_text="Ex. « en vertu de la délégation du bureau du 12/03/2026 ».",
    )
    signature_image = models.ImageField(
        "image de signature",
        upload_to="signatures/",
        storage=StockagePrive,
        blank=True,
        help_text="Signature scannée (PNG/JPG). Optionnelle : à défaut, seuls le nom et la qualité s'affichent.",
    )
    membre = models.ForeignKey(
        "coeur.Membre",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signatures",
        verbose_name="membre associé",
    )
    actif = models.BooleanField("actif", default=True)

    class Meta:
        verbose_name = "signataire"
        verbose_name_plural = "signataires"
        ordering = ["nom"]

    def __str__(self) -> str:
        return f"{self.nom} ({self.qualite})"

    def image_base64(self) -> str:
        """Renvoie l'image de signature en data URI base64 (ou "" si absente).

        Permet d'embarquer la signature directement dans le HTML rendu en PDF,
        sans exposer le fichier privé ni dépendre d'un accès disque au rendu."""
        if not self.signature_image:
            return ""
        with self.signature_image.open("rb") as fichier:
            donnees = base64.b64encode(fichier.read()).decode("ascii")
        mime = mimetypes.guess_type(self.signature_image.name)[0] or "image/png"
        return f"data:{mime};base64,{donnees}"


class Lieu(models.Model):
    """Lieu physique réutilisable (salle, théâtre) référencé par l'agenda."""

    nom = models.CharField(max_length=200)
    adresse = models.CharField(max_length=255, blank=True)
    code_postal = models.CharField("code postal", max_length=16, blank=True)
    ville = models.CharField(max_length=120, blank=True)
    description = models.TextField(blank=True)

    class Meta:
        verbose_name = "lieu"
        verbose_name_plural = "lieux"
        ordering = ["nom"]

    def __str__(self) -> str:
        return self.nom
