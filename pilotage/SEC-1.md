---
chantier: SEC-1
statut: interrompu
audit: docs/audit-externe-2026-09-11-constats.md
---

# SEC-1 — consolidation après l'audit externe

**Arrêté sur** — lot 7 : FRONT-07, le parcours « mot de passe oublié », commit `6b86e3c`,
12 septembre. Avant lui, le lot 6 et sa relecture ont fermé l'impasse de l'avoir dupliqué,
posé la lecture seule après la fin d'adhésion et corrigé le niveau « Public ». Seize
constats sur trente sont clos.

## Reste

### Pièces émises
- [x] Le reçu fiscal suit les mêmes règles que la facture : rien d'éditable ni de supprimable dans l'admin une fois émis, PDF rendu dès l'émission
- [x] FIN-02 : une facture dont le PDF archivé a disparu se régénère à l'identique — instantané d'émission, dont le rendu part désormais
- [x] FIN-04 : un avoir dupliqué ne peut plus annuler plus que sa facture — détaché de son origine, il ne s'émet plus du tout
- [x] L'avoir dupliqué a une issue : la duplication d'un avoir disparaît, du bouton comme du service — il visait UNE facture, la copie ne pouvait pas rejouer ce lien
- [x] Télécharger ou prévisualiser une facture, un devis ou un reçu sans moteur PDF affiche un message, pas une erreur 500 — côté membre aussi

### Saisie et parcours
- [x] « Valider » ne porte plus que sur une version enregistrée : un écran de confirmation récapitule la pièce telle qu'elle est en base, et seul le POST émet
- [x] Un double clic sur « Valider » ne s'annonce plus comme une erreur : la seconde requête constate en information que la pièce est déjà émise
- [ ] Dans un navigateur : modifier un champ du brouillon révèle « Modifications non enregistrées » et le lien « Valider et numéroter… » cesse de mener au récapitulatif tant qu'on n'a pas enregistré — aucun test ne couvre ce geste, il demande un vrai navigateur
- [x] Le lien de validation neutralisé porte un style : fond neutre, curseur d'interdiction, et pas d'`opacity` qui l'effacerait à demi — un test retient la règle, la passe QA vérifie qu'elle se voit

### Concurrence éprouvée
- [x] `TEST_POSTGRES=1 pytest` passe, test de double clic simultané compris — rejoué à chaque commit par la vérification distante, et non plus seulement par un hook local contournable
- [ ] Le PDF rendu à l'émission est éprouvé avec le vrai WeasyPrint : le fichier archivé s'ouvre et porte le bon numéro. La vérification distante prouve désormais que le moteur CHARGE et rend sur Debian ; qu'une facture soit juste reste à voir à l'œil

### Livraison
- [x] OPS-01, la vérification : un workflow distant rejoue la suite sur PostgreSQL, le lint, les migrations et `check --deploy --fail-level WARNING` à chaque commit, et refuse un run où un test s'ignore — un « skipped » y signifie que la bascule n'a pas pris
- [ ] OPS-01, le branchement : le webhook écoute le succès de cette vérification et non le push — un commit non validé ne part pas en déploiement. Demande la machine, donc DEP-1

### Fin d'adhésion et audiences
- [x] SEC-05 : un membre dont l'adhésion a pris fin consulte encore ses reçus, ses documents et son historique, et ne dépose ni ne modifie plus rien — les boutons qui mèneraient à un refus ont disparu avec
- [x] FRONT-06 : le niveau de confidentialité le plus ouvert s'appelle « Tout compte connecté » — il ne met rien en ligne, et il est plus large que « Membres »

### Constats du rapport encore ouverts, à programmer
- [x] **PUB-01**, la limite : contact, réservations et « mot de passe oublié » refusent au-delà d'un nombre d'envois par origine et par fenêtre, réglable. L'origine ne se LIT pas dans `X-Forwarded-For` — le client l'écrit — mais se compte à partir de la droite, selon `PROXIES_DE_CONFIANCE`. À zéro, l'en-tête est ignoré. **Cochée à tort en septembre** : la fenêtre expirait en 5 minutes et 12 envois simultanés passaient pour une limite de 5. Refaite en décembre sur une table dédiée, avec un test qui avance l'horloge et un test de rafale sur PostgreSQL
- [x] **PUB-01**, la borne du message : le champ de contact a une longueur maximale, réglable. L'audit le relevait comme « pas de longueur métier explicite »
- [ ] **PUB-01**, la jauge : une réservation successive peut encore saturer un événement. Un plafond par adresse a été écrit puis RETIRÉ — deux tests le refusaient, et le dépôt avait tranché en toutes lettres : « bloquer par e-mail donnerait une fausse sécurité (on en change en une seconde) tout en gênant un cas légitime ». La limite de débit rend la saturation lente, pas impossible. La réponse que l'audit suggère est une confirmation de réservation qui EXPIRE si elle n'est pas confirmée — elle demande un envoi de courriel qui fonctionne, donc DEP-1, et c'est un arbitrage de produit avant d'être une tâche
- [x] Le formulaire de « mot de passe oublié » ne permet plus de noyer la boîte d'un membre : il se borne DEUX fois, par origine et par adresse visée, et l'ordre compte — l'origine sort sans toucher au compteur de l'adresse, sinon un attaquant depuis une origine bloquée épuiserait la part de sa victime. Refuser ne change rien à ce que la page affiche, donc n'ouvre pas l'énumération des comptes
- [x] PUB-02, le texte : `/confidentialite/` décrit les données, cookies et services tiers du code ; un cookie ajouté sans sa ligne fait échouer un test
- [ ] PUB-02, les durées : avant la mise en ligne, `/confidentialite/` n'affiche plus aucun « À compléter » — il reste l'hébergeur, à saisir dans Réglages → Page Contact
- [ ] PUB-02, le serveur tient ce que la page annonce : journaux effacés en cinq semaines au plus (`logrotate-asso` : 4 archives hebdomadaires et le fichier en cours), sauvegardes en une quinzaine de jours — `backup.sh` ne purge que les copies locales, une copie hors du serveur devra l'être aussi
- [x] PUB-02, durées décidées le 27 décembre 2026 : messages de contact un an, fiches de membres trois ans après la fin d'adhésion
- [ ] PUB-02, l'exécution : `purger_inscriptions --pour-de-vrai` tourne chaque jour sur le serveur (DEP-1), et une purge équivalente existe pour les messages de contact (un an) et les fiches d'anciens membres (trois ans) — sans elles, la page annonce des suppressions que personne ne fait
- [ ] FRONT-03 est **écarté** (12 septembre) : le sélecteur de 18 palettes est offert au visiteur, pas oublié. Ce qu'il coûte est reporté sur FRONT-08 ci-dessous — le contraste se vérifie sur les 18
- [x] FRONT-07 : un membre qui a oublié son mot de passe le réinitialise depuis le site, cas du lien expiré compris — y compris celui qui n'en a jamais défini, que le défaut de Django laissait sans réponse
- [ ] Le parcours est éprouvé avec un VRAI serveur d'envoi : le courriel part, arrive, et son lien s'ouvre en `https` depuis une messagerie — le backend console prouve le parcours, pas la remise (DEP-1)
- [x] FRONT-08, sans navigateur : l'aide de chaque champ s'annonce (une convention au lieu de deux), aucun identifiant n'est rendu deux fois, aucune référence `aria-*` ne pend dans le vide, et trois invariants de balayage les retiennent sur 64 pages
- [ ] FRONT-08, passe QA : `pilotage/qa/accessibilite-front-08.md` est jouée et cochée par un humain — clavier réel, zoom 200 et 400 %, 375 px, ce qu'un lecteur d'écran annonce sur un formulaire REFUSÉ (état qu'aucun balayage ne visite), et la NETTETÉ des images servies : le `srcset` du lot 17 se mesure dans le HTML, le choix qu'en fait le navigateur ne se mesure pas
- [ ] Les 25 gabarits qui rendent un champ à la main donnent un identifiant à leurs messages d'erreur, ou passent par `_champ.html` : la référence `<id>_error` de Django y pend dès qu'un formulaire est refusé — à trancher avec l'inventaire ARCH-01, dont c'est un cas d'école
- [x] GOU-01, les règles : une réunion close garde ses règles, et l'électorat n'est plus réduit aux présences enregistrées (lot 4) — le gel valant sur les TROIS chemins de clôture, création d'une séance déjà archivée comprise, où il manquait (relecture du lot 12)
- [x] GOU-01, le contenu : une réunion **archivée** refuse une résolution, un point d'ordre du jour, une présence, un pouvoir et une réécriture de compte rendu — une seule ligne (`contenu_scelle`), relue sous verrou par cinq services, lue par les écrans qui n'offrent plus les formulaires, et par l'admin (inlines en lecture seule, voix et notes figées). Le PV se régénère encore et la réunion se rouvre par son statut : exprès, et la réouverture s'annonce
- [ ] OPS-04 : les dépendances TRANSITIVES sont figées elles aussi — verrou produit sur Linux, avec la barrière d'intégration ; les directes le sont depuis le lot 5, et la documentation est à jour
- [x] ARCH-01 : l'inventaire est écrit — `docs/regles-hors-services.md`, sept points, chacun avec ce qu'un accès admin ou shell peut faire malgré la règle et une recommandation
- [x] Un devis déjà facturé ne se refacture pas : le garde-fou porte sur l'existence d'une facture liée — une seule lecture (`devis_deja_facture`), partagée par le service, l'écran d'édition du bureau, son changement de statut et l'admin, qui fige en plus le statut. Un devis dont la facture a été supprimée redevient pilotable À L'ÉCRAN au lieu de rester dans une impasse — les deux directions sont testées
- [x] Régénérer un compte rendu passe par `remplacer_document` : l'ancien PV garde sa version au lieu d'être supprimé du disque, comme une facture ne se réécrit pas en place — point 1. Et la réunion sert la version COURANTE de son PV : un PV corrigé depuis la GED laissait sa fiche et la convocation du membre sur celui d'avant
- [x] `PouvoirInline` de l'admin ne crée plus de pouvoir sans passer par `donner_pouvoir` : le plafond statutaire vaut quel que soit le chemin, ce que le lot 4 avait annoncé à tort — point 4, et GOU-01 se clôt avec lui. L'inline est en lecture seule ; le retrait d'un pouvoir, qui n'existait que là, est rendu à la fiche de la réunion et remet le mandant « absent »
- [x] Décidé, pour une adhésion portant un reçu émis : **refus** (association, 13 septembre). Le service refuse, l'écran n'offre plus le bouton et la colonne voisine dit pourquoi, l'admin applique la même règle ; les transactions restent détachées — point 6, et l'inventaire ARCH-01 se clôt avec lui
- [ ] SEC-04 et ARCH-02 sont **écartés** (12 septembre) : le bureau reste indivisible, `is_staff` compris ; l'écrasement concurrent des fiches part en v2 avec GED-02 et GED-03
- [x] PERF-01, les requêtes : le nombre de requêtes d'une page publique ne suit plus le nombre d'objets affichés — liste des spectacles (le N+1 mesuré par l'audit), accueil, liens de la page association. Trois tests portent sur la croissance, pas sur un total. Galerie paginée, et le flux Instagram sert sa dernière réponse valide quand l'API tombe
- [x] PERF-01, les images : réduites à 2 000 px au téléversement, flanquées d'une vignette de 600 px proposée en `srcset` (avec `sizes`, sans quoi le navigateur reprend la grande), et dimensions stockées pour que la place soit réservée. Le stock déjà en base se reprend par `manage.py preparer_medias` — case portée par DEP-1
- [ ] **SEC-03**, **OPS-01**, **OPS-02** et **OPS-03** sont portés par DEP-1, où le report a été décidé, et ses cases les citent désormais nommément — une zone « Protections différées au déploiement » dit lesquelles des cinq protections restent à activer. La case reste OUVERTE parce que les constats le sont : elle tombe avec les cases de DEP-1 qui les portent, pas avec leur simple mention
- [ ] **FRONT-04** est porté par VIT-4, qui le cite dans son `Reste` sous « Constats d'audit portés » : sa moitié données est faite, sa moitié identité attend VIT-3. **FRONT-05** y est ouvert aussi : il porte sur la fiche de PROJET, que le circuit construit pour la page artiste n'a pas touchée. GED-02 et GED-03 restent en v2 assumée, sans case ici

### Audit de décembre 2026
- [x] Django, Pillow, WeasyPrint et DRF sont relevés : `pip-audit` ne signale plus qu'une alerte Pillow, sans version corrigée publiée
- [ ] CVE-2026-137940 (Pillow 13.0.0) : relever Pillow dès qu'une version corrigée paraît
- [x] Une facture soldée par ses avoirs n'est plus réclamée ; un avoir partiel réduit le reste dû ; la fiche permet « Marquer payée »
- [x] Un reçu d'adhésion ne dépasse pas le montant versé, aucun reçu ne porte un versement futur, et un reçu erroné s'annule avec un motif en gardant son numéro
- [ ] L'association et son comptable valident la forme de l'annulation d'un reçu : numéro conservé, PDF d'origine archivé sans filigrane, aucune mention « annule et remplace » sur le remplaçant
- [x] Un membre représenté ne compte au quorum que si le porteur de son pouvoir est présent, sauf réglage contraire dans les paramètres de gouvernance
- [ ] L'association confronte cette règle de quorum à ses statuts
- [x] Une image téléversée perd ses métadonnées, position GPS comprise, quelle que soit sa taille ; les formats hors JPEG, PNG, WebP, AVIF et GIF sont refusés
- [x] L'ancienne version d'un document suit les droits de la version courante, et supprimer un document supprime ses versions précédentes
- [x] Seul un superutilisateur change l'e-mail d'un superutilisateur ; tout changement d'e-mail prévient l'ancienne adresse
- [x] Une date commencée n'accepte plus de réservation, le français ne dépend plus du navigateur, la trésorerie prévisionnelle se calcule par catégorie, un identifiant forgé ne donne plus d'erreur 500
- [ ] Le courriel envoyé à l'ancienne adresse arrive vraiment (demande un serveur d'envoi, donc DEP-1)

## Contexte

Un audit externe du dépôt (révision `8525e56`, daté du 11 septembre) a été relu constat par
constat contre le code. Il est versé tel quel dans `docs/audit-externe-2026-09-11.md` ;
l'en-tête `audit:` ci-dessus pointe son **index de constats**, écrit par le dépôt, qui donne
à chacun son état et laisse l'outil les compter — le rapport, lui, est en prose et n'a pas
de tableau. Deux de ses constats ont été écartés :

- **Les PV de bureau lisibles par les membres** ne sont pas une fuite mais la règle voulue —
  un compte rendu rend compte à toute l'association. Le cahier §233 et un test le disent
  maintenant explicitement.
- **Les briques de sécurité active commentées** (axes, OTP, CSP, historique) sont un report
  décidé jusqu'au déploiement, pas un oubli. Voir DEP-1.

Trois constats de l'audit étaient justes mais incomplets, et c'est la relecture qui a
trouvé le reste : la suppression atteignait aussi les documents **sans dossier** (donc les
PV) ; l'édition d'un brouillon pouvait effacer le numéro d'une facture validée entre-temps,
ce que l'audit évoquait sans l'avoir reproduit ; et `assurer_pdf_facture` portait le même
défaut d'instance périmée que les transitions, ce que personne n'avait vu — moi le premier,
puisque je venais de l'écrire.

Le **lot 2** a transposé tout cela aux reçus fiscaux, où le garde-fou « un versement = un
seul reçu » vivait dans la vue : ni l'admin, ni le shell, ni un double clic ne le voyaient.
Puis il a coupé la validation d'une facture en deux temps. Le récapitulatif n'est pas qu'un
confort : c'est **la** garantie du parcours sans JavaScript, où rien ne peut signaler un
brouillon non enregistré.

**Décision d'arrondi (12 septembre)** : les montants sont arrondis au centime ligne par
ligne, au pair le plus proche — celui de `Decimal.quantize`, pas l'arrondi commercial au
demi supérieur. Aucun texte ne l'impose, changer toucherait tous les montants, et le
JavaScript reproduit désormais ce calcul à l'identique. Deux tests fixent la convention.

**Douze décisions du 12 septembre.** Quatre constats se ferment sans une ligne de code —
SEC-04, FRONT-03, ARCH-02, PUB-02 — et ce n'est pas la même chose que quatre oublis.
(PUB-02 a été repris le 27 décembre.)
Les deux premiers sont en mémoire de travail, parce qu'une relecture à froid les
reprendrait pour des défauts : le bureau indivisible (`is_staff` ouvre tout le
back-office, c'est voulu) et le sélecteur de palettes offert au visiteur.

FRONT-03 écarté a un coût que le constat ne portait pas : les 18 palettes restant
offertes, le contraste AA se vérifie sur les 18 et non sur une. C'est passé dans
FRONT-08, où ça se paiera.

**Le lot 6 en trois corrections.** L'avoir dupliqué avait une impasse ouverte depuis
FIN-04 : il se préparait puis refusait de s'émettre, sans qu'aucun écran ne dise quoi en
faire. Le geste lui-même n'avait pas de sens, il disparaît. La fin d'adhésion ne fermait
rien du tout : un ancien membre déposait encore des fichiers et se déclarait présent à
une AG où il n'est plus électeur. Et le niveau « Public » des documents n'a jamais rien
mis en ligne — il veut dire « tout compte connecté », et il est plus large que
« Membres » ; le mot disait l'inverse du contrôle, ce qui se paie en documents mal
classés.

Un détail du décorateur mérite d'être retenu : il n'intercepte **que** la fin
d'adhésion. Le compte sans fiche membre garde le 404 anti-énumération gagné en SEC-01,
qu'une redirection bavarde aurait affaibli — deux tests l'ont dit avant moi.

La relecture du lot 6 a trouvé le reste : masquer un lien ne ferme pas l'adresse. Six
écrans rendaient encore un formulaire complet à un ancien membre, qui l'aurait rempli
pour se voir refuser l'enregistrement à la fin. D'où deux gardes distinctes — un écran
qui MÊLE lecture et geste garde son GET, un écran qui n'est QUE le geste se ferme. Et une
régression de performance à moi : contrôler le bureau avant la fiche membre coûtait trois
requêtes de groupes par page servie.

**Le lot 17 — les images, décidées par l'association.** Trois niveaux étaient possibles ;
le choix s'est porté sur le plus complet, celui que l'audit demandait au mot près :
réduction à l'envoi, vignette, `srcset`. Une photo de téléphone de 3 000 px descend à
2 000 et perd les trois quarts de son poids ; une vignette de 600 px l'accompagne, et
c'est elle que le téléphone télécharge.

Deux détails ont demandé un choix. Le **format d'origine est conservé** — réencoder un
PNG en JPEG « pour gagner des octets » aplatirait une transparence et obligerait à
renommer le fichier, donc à changer son URL. Et le fichier réduit est réécrit **sous le
même nom**, par le stockage plutôt que par le champ : `save()` aurait laissé l'original
à côté, Django suffixant un nom déjà pris.

Le traitement vit dans `Media.save()`, pas dans les cinq services qui créent des médias
ni dans l'admin : c'est le seul endroit que tous les chemins traversent. Il est
idempotent — sans quoi chaque enregistrement réencoderait l'image, qui perdrait un peu
de qualité à chaque passage — et silencieux sur un fichier absent ou illisible : un
confort ne doit pas faire tomber un téléversement. Remplacer le fichier d'un média jette
les dimensions et la vignette d'avant, qui ne décrivent plus rien.

Côté gabarits, un seul fragment (`_image.html`) porte `srcset`, `sizes`, les dimensions
et le chargement différé. `sizes` n'est pas un détail : sans lui, le navigateur suppose
toute la largeur de l'écran et reprend la grande image — le `srcset` n'aurait servi à
rien. La relecture a étendu le fragment aux ONZE aperçus des écrans de gestion, oubliés
au premier passage : ils affichaient l'image entière dans 120 px, et une galerie
d'édition en aligne huit.

**Le lot 16 — PERF-01, mesuré avant d'être corrigé.** L'audit annonçait « un N+1 mesuré » ;
la sonde en a trouvé trois, et pas ceux qu'on croyait. La liste des spectacles passait de
4 à 13 requêtes entre 3 et 12 fiches — une par affiche, exactement le motif décrit.
L'accueil avait le même défaut, borné à six par la découpe des listes : pas de croissance,
mais douze requêtes inutiles à chaque visite de la page la plus vue. La page association,
elle, préchargeait déjà photos et projets — son N+1 était ailleurs, sur les liens de
réseaux des membres en vedette, que personne n'avait regardés.

Les trois tests portent sur la CROISSANCE et non sur un total : « le même nombre de
requêtes à 3 et à 12 objets » reste vrai quoi qu'on ajoute autour, là où un budget chiffré
se périme au premier préchargement ajouté ailleurs. C'est la règle déjà posée par le test
de requêtes du lot 6, reprise ici.

La galerie est paginée — elle rassemble les images de tous les spectacles et événements
publiés, donc elle ne cesse de grandir. Le pager du back-office est devenu commun aux deux
faces, gabarit compris, plutôt que d'être réécrit pour le front.

Le flux Instagram, enfin : il est récupéré dans le fil de la requête, et quand Meta ne
répond plus la section d'accueil se vidait pour tout le monde jusqu'au retour de l'API. Une
copie de la dernière réponse valide, gardée une semaine, fait qu'on montre le flux d'hier
plutôt qu'un trou — sans file de tâches ni Redis, que l'audit déconseillait d'introduire
par principe.

**Le lot 15 — la dernière question de l'inventaire, qui n'était pas technique.** Une
adhésion dont un reçu fiscal a été émis se supprimait sans un mot : les liens sont en
`SET_NULL`, donc le reçu survivait, son PDF restait reproductible, mais il cessait de
dire quelle cotisation il couvrait. Le seul garde-fou était un `confirm()` de
navigateur qui ne parlait pas des reçus — une règle qui ne vit que dans le navigateur,
ce que FRONT-01 relevait ailleurs.

La décision revenait à l'association, et un élément du dépôt l'a presque tranchée seul :
`RecuFiscalAdmin` refuse déjà qu'on touche à un reçu émis, « pas même ses rattachements
comptables, qui changent ce que le registre raconte ». Supprimer l'adhésion faisait
exactement cela par l'autre bout. Refus, donc, décidé le 13 septembre — avec sa moitié
souple assumée : les écritures budgétaires restent détachées, elles ne sont parties chez
personne.

L'inventaire ARCH-01 est clos. Ce qu'il aura coûté de plus que prévu tient en une
phrase : trois fois sur six, fermer un chemin d'écriture supprimait le seul moyen de
défaire le geste — le devis bloqué, le pouvoir sans retrait, la réunion sans réouverture
—, et il a fallu rendre ce moyen avant de fermer.

**Le lot 14 — le plafond de pouvoirs, et ce que « trois lignes » cachait.** L'inline
d'admin écrivait des pouvoirs sans passer par `donner_pouvoir` : sans le plafond
statutaire, et — ce que l'inventaire n'avait pas vu — sans inscrire la présence du
mandant, que le service marque « représenté ». Deux pouvoirs au même mandataire avec
un plafond à un, et deux mandants absents du registre. Reproduit par sonde, puis
retenu par un test qui poste le formulaire d'admin.

Mon estimation était fausse, et la vérification manquante est facile à nommer : je
n'avais pas cherché où l'on RETIRE un pouvoir. L'inline était le seul endroit. Le
fermer sans rien mettre à la place aurait enfermé tout pouvoir saisi par erreur —
l'impasse que je passe mon temps à corriger ailleurs. D'où un service de retrait, son
bouton sur la fiche à côté de la saisie, et le mandant remis « absent » : sinon il
compte dans le quorum sans que personne ne porte sa voix. Une présence constatée
autrement — présent, excusé — n'est pas touchée, ce service ne l'a pas écrite.

La relecture a trouvé le revers du bouton neuf : il cherchait le POUVOIR à retirer,
donc au second clic d'un double clic il répondait 404 — une page d'erreur pour un
geste simplement déjà fait. Il résout maintenant le mandant et laisse le service dire
s'il a retiré quelque chose ; le message suit au lieu d'annoncer un retrait qui n'a
pas eu lieu. J'avais fait retourner un booléen au service et je l'ignorais dans la
vue.

GOU-01 est clos. De l'inventaire ARCH-01, il ne reste que le point 6, qui est une
décision à prendre et non une règle mal placée.

**Le lot 13 — le PV régénéré, et un PV corrigé que personne ne voyait.** Régénérer un
compte rendu écrasait son fichier sur le disque : le PV que les membres avaient
téléchargé cessait d'exister, sans trace du changement, alors qu'il part en
confidentialité « Membres », donc à toute l'association. C'est l'invariant de FIN-02
sur les factures, et le remède — `remplacer_document` — était à côté depuis le lot 1.
Un test fixait le défaut à l'endroit du correctif (« même Document, fichier
remplacé ») ; il est remplacé, en gardant ce qu'il protégeait de juste : un seul
document COURANT, donc pas de doublon dans les listes.

Le plus gênant s'est trouvé en corrigeant. `reunion.compte_rendu` pointe une version
précise, et le bureau peut déposer un PV corrigé depuis les pièces de l'association —
cet écran couvre les documents non classés, donc les PV. La fiche de la réunion et la
convocation du membre servaient alors le fichier d'AVANT la correction pendant que la
GED montrait le bon, et une régénération repartait de la version périmée : deux
documents qui divergent, sans que rien ne le signale. Les deux écrans suivent
maintenant la version courante.

Détail de méthode qui a compté : le service lisait d'abord le document par la
relation portée par la réunion, donc depuis le cache de l'instance — il se croyait
courant. La relecture en base l'a corrigé. C'est la même règle que le sceau du lot 12
et que les pièces de facturation : on décide sur ce que dit la base, pas sur ce qu'on
tient en main.

La relecture a trouvé ce que versionner rend possible : un refus qui n'existait pas
avant. Rendre le PDF prend plusieurs secondes, donc on reclique, et la seconde demande
repart d'une version que la première vient de remplacer. La GED refuse — une version
n'a qu'un successeur, et c'est juste — mais ce refus remontait en erreur serveur.
L'écran le dit désormais. Deux autres points de couture : l'écriture va d'un bloc
(une version créée sans que la réunion la pointe laisserait la fiche sur la
précédente), et la fiche annonce la version qu'elle sert — elle testait l'existence
du PV sur le pointeur pendant que le lien servait la version courante, et rien n'y
montrait que les PV précédents sont conservés.

**Le lot 12 — GOU-01, le contenu d'une séance close.** Le lot 4 avait figé les
RÈGLES d'une réunion archivée et la fiche s'était close là-dessus. Son CONTENU restait
ouvert : résolution, point d'ordre du jour, présence, pouvoir et compte rendu s'y
écrivaient encore, depuis le back-office et formulaires affichés. « Une réunion close
garde son résultat » n'était vrai que de ses seuils.

Le sceau est une ligne, dans le service, relue sous verrou — la séance peut être
archivée entre l'affichage de l'écran et l'envoi du formulaire. Cinq services nommés la
portent ; les deux vues qui lisaient `request.POST` en direct passent par un formulaire,
ce qui était le point 5 de l'inventaire et n'est pas un hasard : sans formulaire, il n'y
avait aucun endroit naturel pour poser la règle, et c'est ce qui a permis au défaut de
passer inaperçu.

Les deux moitiés du geste comptent, et c'est la leçon du lot 6 rejouée : refuser à
l'envoi sans retirer le formulaire fait remplir un écran pour rien ; retirer le
formulaire sans refuser laisse l'adresse ouverte. L'écran et la règle lisent donc la même
ligne, et cinq envois directs aux URL l'éprouvent. Le déroulé reste lisible sur une
séance close — masquer le formulaire ne doit pas escamoter le compte rendu, qui est
justement ce qu'on garde ; un seul fragment sert les deux états, pour que l'écran ne
montre jamais autre chose que ce que le PV assemble.

Deux gestes restent permis, assumés : le PV se régénère, parce qu'il ne fait que RENDRE
un contenu scellé et que le refuser enfermerait une séance sans son PV dans une impasse ;
et la réunion se rouvre par son statut, parce qu'une clôture par erreur doit se défaire.
Son en-tête, lui, est figé, et la réouverture s'annonce à l'écran.

La relecture a trouvé deux règles qui ne valaient pas partout. Le compte rendu en
portait deux au lieu d'une : une note absente de l'envoi était laissée telle quelle, une
synthèse absente était remise à blanc — la conclusion de séance s'effaçait sans qu'on la
demande, et l'encart de l'inventaire décrivait déjà la règle uniforme que le code
n'appliquait qu'à moitié. Et le gel des règles vivait sur le chemin de l'ÉDITION : une
réunion créée déjà archivée — une séance passée saisie après coup, ce que l'écran de
création permet — ne figeait rien, et ses seuils suivaient les paramètres pour toujours.
Les deux sont reproduites par sonde avant d'être corrigées.

Trouvaille de chemin : la fiche d'une réunion n'était dans aucun balayage
d'accessibilité, alors que c'est l'écran le plus dense du bureau. L'aide de son champ
« droit de vote » ne s'annonçait pas — le gabarit rendait le champ à la main, sans le
`<span>` que Django cite dans son `aria-describedby`. Le lot 9 avait corrigé la
convention, pas les gabarits qui ne l'empruntent pas. Cette page est maintenant balayée,
avec un point d'ordre du jour et un bloc de récit pour que ses champs existent.

**Le lot 11 — le devis refacturable, et ce que la relecture a dû aller chercher.** Le
garde-fou de `transformer_en_facture` portait sur l'étiquette « Facturé » du devis, que
l'admin remet en arrière ; il porte maintenant sur l'existence de la facture liée. Un
fait ne se remet pas à zéro depuis un formulaire d'admin, une étiquette si.

Corriger le service ne suffisait pas, et c'est la relecture qui l'a montré. Les deux
écrans du bureau gardaient leur lecture de l'étiquette : un devis marqué « Facturé »
dont la facture avait été supprimée depuis restait présenté en lecture seule, annonçant
une facture qu'il ne pouvait même plus lier, changement de statut refusé. Plus aucun
geste n'était offert, alors que le service, lui, acceptait de nouveau — la sortie
existait sans qu'aucun bouton n'y mène. Reproduit par sonde avant d'être corrigé. Les
quatre chemins lisent désormais la même ligne, ce qui est le fond d'ARCH-01 : la règle
à un seul endroit.

**Le lot 10 — l'inventaire ARCH-01, et deux constats à rouvrir.** L'inventaire
(`docs/regles-hors-services.md`) a trouvé trois choses qui pèsent plus que le constat
d'origine, et deux d'entre elles démentent des cases déjà cochées.

Un PV régénéré **supprime le fichier précédent du disque** : ni version, ni trace, alors
que `remplacer_document` est juste à côté depuis le lot 1. Un compte rendu part à toute
l'association ; celui que les membres ont téléchargé peut cesser d'exister.

Une réunion **archivée** accepte encore résolutions, sujets et compte rendu — depuis le
back-office, formulaires à l'écran, pas par contournement d'URL. Le lot 4 avait figé les
RÈGLES d'une réunion close, pas son CONTENU. GOU-01 est donc rouvert, sur ce point seul.

Un devis facturé peut redevenir « accepté » depuis l'admin, puis être refacturé :
`transformer_en_facture` se garde sur le statut, pas sur l'existence d'une facture liée.
Le verrou du lot 1 sérialise l'opération, il ne la rend pas idempotente.

Et une correction qui m'incombe : le lot 4 annonçait « un seul service pour les pouvoirs,
quel que soit le chemin ». Faux — `PouvoirInline` de l'admin écrit sans passer par
`donner_pouvoir`, donc sans le plafond statutaire. Je l'avais écrit sans ouvrir l'inline.
La leçon vaut au-delà : « quel que soit le chemin » est une affirmation qui se vérifie
chemin par chemin, l'admin compris.

**Le lot 9 — FRONT-08, et une panne qui ne faisait aucun bruit.** Django ≥ 5 relie
lui-même l'aide d'un champ à son widget par `aria-describedby`, vers `<id>_helptext`.
Le dépôt portait en plus un mixin maison qui visait `<id>_aide`. Les formulaires
passant par le mixin étaient corrects ; les autres pointaient vers un identifiant
inexistant — et une référence `aria` morte est **ignorée sans erreur**. L'aide
s'affichait à l'écran et ne s'annonçait jamais : inscription à un événement,
création d'une adhésion, fiche d'un membre. Le mixin a disparu ; il dupliquait une
fonction du cadre, et la duplication était la panne.

Un cas dépassait l'accessibilité : l'aide du champ « rôle » d'une ligne de
distribution n'était affichée **nulle part**, le gabarit de ligne rendant label et
champ sans elle. Le conseil était perdu pour l'œil autant que pour l'oreille.

Ce qui rend ces deux défauts intéressants, c'est qu'ils sont invisibles à la
relecture ET muets à l'exécution. Seul un balayage les trouve — d'où trois
invariants neufs, sur les 64 pages que le dépôt sait déjà rendre. Une sonde
signalait un troisième défaut : faux positif, le bouton du panneau
d'accessibilité porte un `aria-label` que mon filtre ne voyait pas.

**Le lot 8 — OPS-01, et ce qu'écrire une liste apt a révélé.** La vérification
distante existait déjà en intention dans le hook de pré-push, qui expliquait pourquoi
elle ne suffirait pas : le webhook se déclenche sur le push, donc une CI arrive après la
mise en ligne. C'est toujours vrai — le workflow constate, il ne retient rien, et la
barrière se ferme à DEP-1. Ce qu'il apporte tout de suite, c'est que les quatre tests de
concurrence tournent enfin ailleurs que sur une machine où l'on peut les contourner.

La trouvaille est ailleurs. En écrivant la liste des bibliothèques natives de WeasyPrint,
je l'ai lue dans `weasyprint/text/ffi.py` au lieu de la recopier : la v69 en ouvre six, et
NI cairo NI gdk-pixbuf n'en font partie. La liste qui vivait dans `requirements.txt` et
dans une case de DEP-1 — celle que quelqu'un aurait suivie sur le VPS — nommait deux
paquets inutiles et en oubliait trois nécessaires. Une étape du workflow la rend
exécutable : elle charge le moteur et produit un vrai PDF, ce qu'aucune machine du projet
n'avait jamais fait, la suite remplaçant `html_vers_pdf` partout et passant donc sur un
poste Windows sans GTK.

**Le lot 7 — FRONT-07.** L'essentiel n'est pas le branchement des quatre vues de Django
mais ce qu'il fallait lui retirer : son formulaire écarte les comptes au mot de passe
inutilisable, or c'est exactement ce que `ouvrir_compte` pose. Le membre invité il y a six
mois, lien d'activation perdu, recevait le silence sur une page lui affirmant qu'un
courriel était parti. C'est le cas le plus probable du parcours, et c'était le seul
non couvert.

Hors périmètre tant que ce n'est pas demandé, et donc volontairement absent du `Reste`
ci-dessus : corbeille et journal des suppressions, quotas par membre, antivirus, MFA,
matrice de rôles fins. Ce sont des fonctionnalités v2, pas des correctifs — cf.
CLAUDE.md, « Périmètre v1 vs plus tard ». Le verrouillage optimiste des fiches les
rejoint par décision (ARCH-02).
