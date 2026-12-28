---
chantier: VIT-3
statut: interrompu
---

# VIT-3 — identité visuelle de la vitrine : palette, fond, titres

**Arrêté sur** — « Grandes affiches » sur toutes les pages publiques et « nuit
bleue » par défaut, choisis le 25 décembre 2026 ; commit `34676a4`, à relire en pull
request.

## Reste

### Arbitrages
- [x] Arrêter la palette parmi les dix-huit — **sans objet depuis le 12 septembre 2026** : les dix-huit restent offertes au visiteur
- [x] Arrêter le fond parmi les trois — **grain papier**, choisi le 24 décembre 2026
- [x] Arrêter la police de titre parmi les cinq — **Bricolage**, choisie le 24 décembre 2026

- [x] Arrêter la direction visuelle parmi les trois — **grandes affiches**, choisie le 25 décembre 2026
- [x] Couleurs servies à l'arrivée : la palette 5, « nuit bleue » ; les dix-huit restent offertes
- [x] Dans la palette 5, le haut des pages est rouge corail et le pied bleu nuit ; les pages d'artiste gardent un haut bleu nuit

### Grandes affiches
- [x] L'accueil ouvre sur la prochaine date publique et son affiche, sans les répéter plus bas
- [x] L'affiche d'un spectacle non publié ne paraît ni à l'accueil ni dans l'agenda : un test le tient
- [x] À 320 px, texte maximal et espacement compris, aucune des 14 pages mesurées ne déborde
- [x] L'accordéon des membres « À la une » est conservé, survol compris
- [x] Aucune page ne montre deux fois le même membre, la même date ou la même affiche ; seul l'agenda répète l'affiche d'un spectacle joué plusieurs fois
- [x] Pied de page : le nom à gauche, Contact, Confidentialité et Plan du site à droite, « Couleurs » sous un filet ; aucun débordement à 320 px, texte maximal
- [x] Menu public réduit à cinq liens : Contact et Connexion sont au pied, une icône à droite de l'en-tête ouvre la connexion (« Mon espace » une fois connecté)
- [x] Page `/plan-du-site/` : ne nomme que ce qui est public, un test le tient
- [x] Page `/mentions-legales/`, liée au pied et réglable dans Réglages → Page Contact ; une mention vide s'y lit « À compléter », un test le tient
- [ ] Avant la mise en ligne, `/mentions-legales/` n'affiche plus aucun « À compléter » : e-mail, téléphone, responsable de publication et hébergeur saisis
- [x] Les pastilles de « Couleurs » portent les teintes de leur palette : un test le tient
- [ ] Passe `qa/grandes-affiches.md` jouée sur un vrai téléphone et un ordinateur

### Affiches en largeur
- [x] Une affiche plus large que haute se voit en entier dans les cartes de spectacle et l'agenda, sur la place de deux cartes ; un test le tient
- [x] À 320 px, l'accueil, les spectacles, l'agenda et une page d'artiste ne débordent pas avec une affiche en largeur
- [ ] Avec la vraie affiche de « La femme aux larmes de graines », le titre et le texte se lisent en entier sur la page de l'artiste

### Page d'une date
- [x] Reliée à un spectacle publié, la page d'une date montre son synopsis, sa distribution et ses autres dates publiques à venir ; d'un spectacle non publié, rien ne paraît : des tests le tiennent
- [x] À 320 px, la page d'une date ne déborde pas
- [ ] La page du 27 janvier 2027 se lit bien avec le vrai synopsis et l'affiche en largeur, sur téléphone et ordinateur

### Échelle des titres
- [x] Le mois de l'agenda passait SOUS les titres d'événements qu'il groupe : remis à 1.4rem
- [x] La mesure compare, sur les 67 pages rendues, chaque h3 au h2 qui ouvre sa section, et porte son témoin nommé
- [x] Sur les écrans à rail, le plancher des `h2` passe de 1.15rem à 1.3rem : il ne rejoint plus celui des `h3`
- [x] Plus aucun texte sous 0.75rem (12 px), étiquettes du rail comprises : un test lit la feuille

### Retrait du panneau DEV
- [x] Le sélecteur de palette reste, les deux autres partent : `.theme-switch` se réduit aux couleurs, replié sous « Couleurs du site »
- [x] Fond et police figés dans `:root`, `data-fond` / `data-titre` retirés de `<html>`
- [x] CSS des deux fonds écartés purgé
- [x] Un seul `.woff2` dans `front/static/fonts/`

### Mise en production de la fonte
- [x] Fonte sous-réglée sur le latin utilisé : 26 ko, sous les 30 visés
- [x] Fonte préchargée dans `base.html`
- [ ] Vérifier au DevTools que le CLS des pages à gros titre reste à 0 : la police de repli porte `size-adjust` et `ascent-override`, calculés mais non mesurés dans un navigateur

### Audit impeccable du 24 décembre 2026 (81 pages, 13/20)
- [x] Affiches et portraits en carte étirés à 1200 px : `height: auto`, et un test pour toute classe passée à `_image.html`
- [x] Textes d'accent illisibles en mode sombre sur 58 pages : 0 écart AA remesuré sur les 81 pages, et sur huit pages avec les dix-huit palettes, en clair et en sombre
- [x] « Finaliser la facture » : le total tient à l'écran à 390 px
- [x] « Couleurs du site » ne recouvre plus la case de consentement de la page Contact à l'ouverture
- [x] Le voile des portraits « À la une » couvre toute la largeur du panneau, les noms alignés en bas
- [x] Les tableaux qui défilent (bilan, facture) s'atteignent au clavier
- [x] Sur 390 px, les tableaux de gestion se lisent en fiches : actions visibles sans défilement latéral, cibles d'au moins 44 px
- [x] À 320 px avec texte maximal et espacement, aucune des 49 adresses mesurées ne déborde ; seul le tableau du bilan défile, dans son cadre
- [x] Le bureau emploie les mots des menus : spectacle, date, cotisation

### Passe impeccable du 28 décembre 2026 (réglages, fiche membre, dates d'un spectacle)
- [x] Un message de réussite a un fond vert et un message d'erreur un fond rouge, quelle que soit la palette
- [x] Les messages d'erreur tiennent AA en mode sombre sur les dix-huit palettes : un test le mesure
- [x] Le survol d'un bouton plein fonce au lieu d'éclaircir : le libellé blanc ne tombe plus à 3,9
- [x] Sur ces écrans, l'erreur d'un champ est reliée à son champ pour les lecteurs d'écran
- [x] La fiche d'un spectacle montre d'abord la prochaine date, les passées sont repliées
- [ ] Relier de même l'erreur à son champ dans les autres formulaires qui n'emploient pas encore `_champ.html` (factures, budget, assemblées, mot de passe)

### Vérifications
- [x] De 480 à 1440 px, douze largeurs, aucune page mesurée ne déborde et seul le bilan défile ; sur tablette le menu public se replie et les fiches passent sur une colonne
- [ ] Passe `qa/audits-de-decembre.md` jouée sur un vrai téléphone
- [ ] Contrôler le rendu des titres longs sur 375 px (« Politique de confidentialité », titres de spectacles)
- [ ] Regarder à l'écran les dix-huit palettes en mode sombre : le test mesure la couleur, pas la lisibilité d'ensemble

## Contexte

**Décision du 27 décembre 2026 — le rouge revient en haut.** Seul le cumul d'un haut et
d'un pied rouges gênait : le pied reste bleu nuit, le bandeau de la palette 5 redevient
rouge corail, et les pages d'artiste s'en distinguent à nouveau. Remplace la décision du 26.

**Décision du 26 décembre 2026 — moins de rouge.** Le bandeau et le pied rouge corail
de la palette 5 passent au bleu nuit, choix fait sur captures. Écarté : ne changer que
le pied. Contrepartie acceptée : les pages d'artiste ne se distinguent plus par la
couleur.

**Décision du 25 décembre 2026.** Trois directions comparées en maquette : grandes
affiches, programme de saison, la troupe d'abord. Retenue : grandes affiches. Un
aplat de couleur, l'affiche en grand, la date sur fond d'accent, des angles droits.
« Nuit bleue en plus » a été lu ainsi : la palette 5 devient celle par défaut, au
lieu de la 1. Son aplat est rouge corail, le bleu nuit portant les pages d'artiste,
la présentation et le pied. Pour revenir en arrière, il suffit de changer le numéro
dans `base.html`.

**Décision du 24 décembre 2026.** Choix fait sur un comparateur montrant les vraies
pages publiques, ordinateur et téléphone. Bricolage : du caractère sans l'air
« littéraire » des trois serifs, et lisible en petit. Grain papier : une matière
discrète, sans l'animation du mesh ni la platitude du fond uni. Écartés : Fraunces,
Playfair, Instrument, la police système ; le fond plat et le mesh animé. Ce qui suit
est l'historique d'avant cette décision.

**Ce qu'un détecteur externe verse aux deux arbitrages restants (13 septembre
2026).** `impeccable`, installé dans le harnais (`docs/outils-agent.md`), a un avis
sur les DEUX moitiés qui restent à trancher ici :

- le **fond** : il signale `--canvas: #ece5d8` comme un crème/beige devenu générique ;
- la **police** : sur les quatre candidates, il juge **Fraunces et Instrument Serif**
  surexposées, et ne dit rien de **Playfair Display** ni de **Bricolage Grotesque**.

C'est un élément versé au dossier, pas une décision : l'outil a un avis, le cahier
des charges et CLAUDE.md ont autorité. Il se trompe par ailleurs assez souvent pour
qu'on ne le suive pas les yeux fermés — le tri de ses constats, avec les preuves de
ce qui est faux, est dans `docs/outils-agent.md`.

**Décision du 28 août 2026** : le panneau DEV reste en place tant que les trois
choix ne sont pas arrêtés. Il n'est donc **pas** conditionné à `settings.DEBUG` —
il sera retiré d'un bloc, avec les variantes écartées, quand les choix seront
faits. C'est le geste que décrit la zone « Retrait du panneau DEV » ci-dessus.

**Décision du 12 septembre 2026 — la palette ne se choisit plus.** Les dix-huit
restent offertes au visiteur : c'est une fonctionnalité de confort de lecture, au
même titre que le panneau d'accessibilité, et non un outil de mise au point
oublié en production. L'audit externe demandait de le retirer (FRONT-03) ; le
constat est écarté.

Ce que ça change ici : le premier arbitrage tombe, et la purge des dix-sept
palettes avec lui — c'est l'ordre que cette fiche donnait, et il aurait été suivi
sans se souvenir de la décision. Le contraste AA des dix-huit est déjà mesuré en
clair et en sombre par `apps/vitrine/tests.py::test_les_palettes_respectent_le_contraste_AA`,
donc l'élargissement ne coûte rien de ce côté ; reste la lisibilité d'ensemble,
qui ne se mesure pas et garde sa case en « Vérifications ».

**Les deux autres arbitrages restent entiers**, et le troisième a un coût qui
n'est pas affaire de goût : quatre `.woff2` partent au visiteur au lieu d'un, et
toute la zone « Mise en production de la fonte » — sous-réglage, préchargement,
`size-adjust` contre le CLS — attend qu'une police soit retenue.

Conséquence à ne pas perdre de vue : en l'état, le panneau est servi à **tous les
visiteurs**. Il doit donc disparaître avant DEP-1, et cette fiche est ce qui le
garantit — aucun garde technique ne le fera à notre place.

Le défaut de départ, côté typographie : `--police-titre` et la pile du corps
résolvaient vers la **même fonte** sur toutes les plateformes (macOS et Android
ignorent « Segoe UI » et tombent sur system-ui ; sur Windows, system-ui *est*
Segoe UI). Il n'y avait pas de police de titre, seulement la police d'interface
en gras 800 — ce qui explique que les titres aient paru « pas adaptés ».

Auto-hébergement des fontes décidé et non négociable : servir depuis
fonts.gstatic.com transmet l'IP des visiteurs à Google, ce que la CNIL sanctionne
pour un site français. Les quatre `.woff2` sont versionnés dans
`front/static/fonts/`.

La police de titre pilote aussi `.site-logo` : changer de fonte change le logo
« L'Improliante » en même temps que les titres. C'est voulu, mais c'est à
regarder au moment du choix.

Les palettes sont numérotées de 1 à 12 dans le sélecteur : avec douze entrées,
les noms débordaient sur deux lignes. Le nom reste en infobulle sur chaque
bouton, en commentaire dans le CSS, et ici — c'est le seul endroit durable :

| 1 bordeaux chaud | 2 sombre chaud | 3 clair | 4 prune/rose |
| 5 nuit bleue | 6 charbon/corail | 7 forêt/terracotta | 8 bleu canard/cuivre |
| 9 indigo/or | 10 olive/ambre | 11 rouille/sable | 12 encre neutre/rouge sec |
| 13 magenta/cyan | 14 violet/lime | 15 bleu électrique/jaune | 16 rouge vif/turquoise |
| 17 vert néon/jaune acide | 18 orange sanguine/ciel | | |

Les palettes 13 à 18 sont **calculées**, pas choisies : un solveur OKLCh cherche,
par teinte, la couleur la plus saturée qui franchisse encore sa contrainte AA.
Les retoucher à la main, c'est sortir de la plage — passer par le solveur
(`scratchpad`, à reconstruire au besoin) ou vérifier avec le test.

Un cookie `theme=` d'avant la renumérotation ne correspond plus à aucune règle :
la page retombe alors sur `:root`, qui est la palette 1. Dégradation propre, rien
à migrer.

Le contraste AA des palettes n'est plus une intention : `apps/vitrine/tests.py
::test_les_palettes_respectent_le_contraste_AA` mesure dix paires réellement
peintes sur chaque palette présente dans le CSS, palettes futures comprises. Il a
révélé deux défauts sur l'existant (item du rail à 4,05 et 4,29 ; survol du bouton
principal en ambre codé en dur). Il couvre les DEUX modes depuis le 28 août : n'ayant
d'abord mesuré que le clair, il laissait passer quinze palettes sur dix-huit
sous AA en sombre. `html.sombre` et `html[data-theme=N]` pèsent la même
spécificité (0,1,1), donc la palette — écrite plus bas — écrasait le mode
sombre et posait ses couleurs de papier kraft sur un fond noir. Corrigé par
`html.sombre[data-theme=N]`, en (0,2,1), une déclinaison sombre par palette.

À retenir pour la suite : **toute palette ajoutée doit désormais avoir sa
déclinaison sombre**, sans quoi le test la refuse — c'est voulu.

Les trois choix ne sont pas indépendants : le contraste des titres se juge sur la
palette retenue, et le mesh animé change la lisibilité d'un titre à serif fine.
Les arrêter dans l'ordre palette → fond → titres évite de revenir en arrière.
