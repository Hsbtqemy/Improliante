---
chantier: DEP-1
statut: interrompu
---

# DEP-1 — déploiement VPS

**Arrêté sur** — `deploiement/installer.sh` écrit et essayé dans un conteneur Ubuntu 24.04
(systemd et certificat simulés), 27 décembre. Cible provisoire : `improliante.univ-enragee.fr`,
sur le VPS de Hugo, site fermé par un mot de passe commun. Rien n'est encore lancé sur le VPS.

## Reste

### Version provisoire
- [ ] `improliante.univ-enragee.fr` pointe vers le VPS, et `installer.sh` y va jusqu'à « Installation terminée »
- [ ] Sans le mot de passe commun, `https://improliante.univ-enragee.fr/` rend 401 ; avec, l'accueil
- [ ] Les autres sites du VPS répondent comme avant l'installation, et Nginx et PostgreSQL n'ont pas redémarré — machine partagée, une dizaine de sites
- [ ] `/srv/asso/backups` contient l'archive de la nuit, et une copie part hors du serveur (`RCLONE_REMOTE`)
- [ ] Avant de retirer `/etc/nginx/improliante-acces.conf` : mentions légales et page Confidentialité complètes

### Serveur
- [ ] PostgreSQL répond sur le VPS, avec la base et le rôle de l'application créés — `psql -c 'select version()'` sort une version, pas une erreur de socket
- [ ] Les libs natives de WeasyPrint sont installées — `libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libfontconfig1`, liste éprouvée sur Debian par `.github/workflows/verification.yml` et non plus devinée : la v69 n'ouvre NI cairo NI gdk-pixbuf, que cette case nommait, et exige glib, harfbuzz et fontconfig, qu'elle oubliait. Vérifié par un rendu réel, pas par un `import`
- [ ] L'utilisateur `deploy` existe et possède `/srv/asso/{app,venv,run,logs}`, groupe `www-data` — l'arborescence attendue par `asso.service`
- [ ] La règle sudoers est installée et vérifiée : `sudo -n /bin/systemctl restart asso` passe depuis `deploy`, `… restart nginx` est refusé — fichier `deploiement/sudoers-asso-deploy`

### Application
- [ ] `/srv/asso/app.env` porte `DJANGO_SECRET_KEY` et les `DB_*`, en mode 0600, hors dépôt — règle 3 de CLAUDE.md, vérifiée par un `git check-ignore` et un `stat`
- [ ] `DEBUG` vaut False en production et `manage.py check --deploy` sort sans avertissement — règle 6 de CLAUDE.md
- [ ] `manage.py migrate` puis `collectstatic --noinput` passent sur le VPS, et Nginx sert bien le `STATIC_ROOT` produit
- [ ] `manage.py preparer_medias --tout` a été lancé UNE FOIS après la première mise en ligne : les images déposées avant le lot 17 n'ont ni dimensions ni vignette, et peuvent porter une position GPS que `--tout` retire, et le traitement ne se déclenche qu'à l'enregistrement — la commande dit combien de médias elle a traités
- [ ] `TEST_POSTGRES=1 pytest` passe contre la base du VPS avant la première mise en ligne — la suite a été éprouvée sur un PostgreSQL local, pas encore sur celui-ci ; pytest ne s'installe plus avec `requirements.txt`, il faut `pip install -r requirements-dev.txt` sur la machine
- [ ] `systemctl enable --now asso` laisse le service `active (running)` et le socket `/srv/asso/run/gunicorn.sock` présent

- [x] `deploy.sh` charge lui-même `app.env` : lancé avec le seul environnement du webhook, il va jusqu'au redémarrage — éprouvé en local sur PostgreSQL, `pip` et `sudo` simulés
- [ ] `/srv/asso/app.env` appartient à `deploy` : systemd le lit en root, `deploy.sh` non — `sudo -u deploy test -r /srv/asso/app.env` rend 0

### Réseau et TLS
- [ ] **PUB-01** — `PROXIES_DE_CONFIANCE` vaut **1** dans `/srv/asso/app.env` dès qu'Nginx
  est en façade, et Nginx pose bien `X-Forwarded-For` avec
  `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. Mal réglé, ce nombre est
  le SEUL moyen de contourner toutes les limites de débit : laissé à zéro, toutes les
  requêtes s'imputent à Nginx et le premier abus ferme les formulaires à tout le monde ;
  monté sans qu'un relais existe, on lit l'en-tête que le client écrit lui-même. Se
  constate : deux envois depuis deux machines différentes ne partagent pas leur compteur
- [ ] Nginx joint Gunicorn par le socket Unix — une requête sur `/` rend 200 avec le HTML de l'accueil, pas une 502
- [ ] Certbot a délivré le certificat : `https://<domaine>` est valide et le HTTP répond 301 vers HTTPS
- [ ] La `location` interne X-Accel sert un fichier privé : le propriétaire reçoit le fichier, un autre membre connecté reçoit 403 et jamais l'octet — règles 1 et 5 de CLAUDE.md

### Déploiement continu
- [ ] `asso-webhook.service` tourne et un push sur `main` déclenche `deploy.sh` : `/srv/asso/logs/deploy.log` porte le hash du commit déployé
- [ ] Une requête au webhook portant une signature HMAC fausse est rejetée en 403 et laisse une trace dans le journal
- [ ] GitHub affiche la livraison en vert : le récepteur répond `202` en moins de dix secondes, sans attendre la fin du déploiement
- [ ] **OPS-02** — un second push pendant un déploiement laisse « Déploiement déjà en cours » dans `deploy.log` au lieu de lancer un doublon — `flock` n'existe pas sur macOS, ce verrou n'a jamais été exécuté
- [ ] Le socket sort bien en 0770 (`ls -l /srv/asso/run/gunicorn.sock`) : c'est `--umask 0o007` qui l'obtient, et son absence donnait un 502 systématique — la forme `007` ferait échouer le démarrage de Gunicorn, qui la passe à `int(val, 0)`
- [ ] `staticfiles.json` existe après déploiement et `/static/css/site.<empreinte>.css` répond 200 : sans le manifeste, chaque `{% static %}` lève une erreur et toutes les pages rendent 500
- [ ] Un second déploiement ne casse pas les pages déjà ouvertes : `collectstatic` tourne SANS `--clear`, les anciens fichiers empreintés restent servis

### Protections différées au déploiement
- [ ] **SEC-03** — les cinq protections installées mais inactives sont activées et constatées
  UNE À UNE sur le VPS : `axes`, `django_otp` et son greffon TOTP, `csp`, `simple_history`
  (`config/settings.py`, lignes 85-89). Elles sont commentées par DÉCISION — elles gênent la
  mise au point locale —, pas par oubli : ce qui manque est le geste de fin, pas le choix
- [ ] **SEC-03** — une fois `axes` actif, cinq tentatives de connexion ratées d'affilée
  bloquent le compte, et le bureau sait le débloquer sans passer par la base
- [ ] **SEC-03** — une réponse du site porte un en-tête `Content-Security-Policy` qui ne
  casse ni le panneau de confort, ni le sélecteur de palettes, ni le lecteur vidéo au clic
- [ ] **OPS-01** — le webhook écoute la CONCLUSION de `.github/workflows/verification.yml`
  et non le push : un commit dont la suite échoue ne part pas en ligne. La vérification
  distante existe déjà et tourne à chaque push ; c'est le branchement qui demande la machine

### Sauvegardes
- [ ] `backup.sh` tourne en cron et dépose un dump daté sur Swiss Backup — l'externalisation est demandée dès le départ (cahier §14)
- [ ] `pg_dump` s'authentifie sans terminal : crontab de `postgres`, ou `.pgpass` en 0600 — sinon la sauvegarde échoue chaque nuit sans bruit
- [ ] Une restauration d'essai repart d'un dump : la base restaurée porte les dernières adhésions, pas un schéma vide
- [ ] L'archive des médias contient `media` **et** `media_prive` — `tar tzf` le montre ; sans le privé, ni facture ni reçu fiscal n'est sauvegardé
- [ ] **OPS-03** — `RCLONE_REMOTE` est renseigné : sans lui le script sort en **code 1** et les sauvegardes restent sur le VPS — encore faut-il que quelque chose lise ce code, un cron qui redirige tout dans un log ne le regarde pas

## Contexte

Le déploiement est le seul module de la v1 qui n'ait jamais été exécuté. Tout le reste
de l'application est implémenté et testé (~590 tests verts) ; ici, rien n'a été confronté
à une vraie machine, et c'est précisément ce que les items ci-dessus demandent de faire.

Trois règles non négociables de CLAUDE.md se jouent sur ce chantier, et aucune n'est
testable depuis le poste de développement : les secrets hors Git (3), les fichiers privés
servis par une vue authentifiée ou X-Accel (5), et `DEBUG = False` avec `check --deploy`
qui passe (6). Elles ont chacune leur case.

`deploy.sh` fait un `git reset --hard origin/main` : le VPS ne doit jamais porter de
commit local. À garder en tête si un correctif est tenté directement sur le serveur — il
sera écrasé au déploiement suivant, sans avertissement.

## Audit du 28 août (avant toute machine)

Les six fichiers ont été relus ligne à ligne et croisés avec `config/settings.py`. Six
défauts corrigés, dont quatre auraient empêché la mise en ligne et deux auraient coûté
des données. Le détail vit dans le message de `1146628` ; ce qu'il faut retenir ici,
c'est que **chacun se serait manifesté par un symptôme trompeur** :

- Socket Gunicorn en 0755 faute d'`--umask 007` → 502 sur toutes les requêtes, avec pour
  seul indice un « permission denied » dans le log d'erreur de Nginx.
- `NoNewPrivileges=true` sur le service qui lance `deploy.sh` → le `sudo systemctl` final
  échoue, à chaque déploiement, tout à la fin.
- Aucune route Nginx vers le récepteur de webhook → GitHub ne peut pas l'atteindre.
- Récepteur synchrone (timeout 600 s) contre une coupure GitHub vers 10 s → le webhook
  passe au rouge pendant que le déploiement réussit.
- `backup.sh` sur le mauvais chemin de médias, et sans `media_prive` du tout.
- Envoi hors VPS en commentaire, alors que le cahier §14 le demande dès le départ.

Rien de tout cela n'a été **exécuté** : la syntaxe bash et Python est vérifiée, mais
`flock` n'existe pas sur macOS et aucune de ces lignes n'a touché un serveur. Les cases
ci-dessus restent donc entières — l'audit réduit le risque, il ne le remplace pas.

Ce qu'il faut pour reprendre : un VPS joignable en `ssh`, un nom de domaine pointant
dessus, et les valeurs de `app.env` (`DJANGO_SECRET_KEY`, `DB_*`,
`DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`).

## Relecture de l'audit (même jour)

L'audit a été relu à froid, et **deux de ses six corrections étaient fausses** — vues en
les éprouvant, pas en les relisant.

`--umask 007` empêchait Gunicorn de démarrer : la valeur passe par `int(valeur, 0)`, et
Python 3 refuse l'octal à l'ancienne. La correction censée éviter un 502 installait donc
une panne plus grave. La forme juste est `0o007`.

Le témoin d'installation des dépendances ne corrigeait rien : après un `git clone`, HEAD
existe et ne bouge pas au `reset`, si bien que la comparaison concluait « inchangées » sur
un venv nu, exactement comme la version qu'elle remplaçait. La bonne question n'était pas
« le dépôt a-t-il bougé ? » mais « le venv correspond-il au fichier ? » — c'est une
empreinte sha256 qui y répond désormais.

S'y ajoute un manque : la règle sudoers n'existait nulle part. `deploy.sh` renvoyait au
cahier, qui se contente de dire qu'elle existe. Elle est maintenant dans
`deploiement/sudoers-asso-deploy`.

Éprouvé pour de bon : le parsing de l'umask par Gunicorn, la logique d'empreinte sur trois
passages, le `tar` à deux `-C`, et `check --deploy --fail-level WARNING` qui rend 0 sur une
configuration de production réaliste tout en bloquant une clé faible. **Non éprouvé** :
`flock`, absent de macOS — et tout le reste, qui attend une machine.

## PostgreSQL éprouvé en local (28 août)

Avant la machine, la v1 a été rejouée sur le **moteur de production**, en local. Les 401
tests passent sans modification : SQLite ne masquait aucun bug.

Ce qui a changé, c'est ce qu'on peut désormais affirmer. La règle 4 — numérotation
séquentielle, continue, sans trou — repose sur `select_for_update`, qui ne fait **rien**
sous SQLite. La contrainte la plus sensible juridiquement du projet n'avait donc jamais
été confrontée à son propre mécanisme. Deux tests neufs lancent huit validations de
factures et huit émissions de reçus au même instant, derrière une barrière, et exigent
huit numéros contigus. Verrou retiré, ils échouent sur des numéros dupliqués — c'est
cette vérification par mutation qui leur donne leur valeur.

Reste à refaire sur le VPS, contre SA base : `TEST_POSTGRES=1 pytest`. Un PostgreSQL
local n'est pas celui d'Infomaniak (version, encodage, fuseau, droits du rôle).

## Mis en attente le 28 août

Le déploiement est **différé sur décision** : les fonctionnalités passent devant. Ce
n'est pas un arrêt en plein travail — l'audit des six fichiers et la validation sur
PostgreSQL sont finis et tiennent tout seuls. La fiche porte donc `différé`, que l'outil
ne dément pas mécaniquement : la date de mise en attente est ici, faute d'un champ pour
la porter.

Ce que le report coûte, pour mémoire : **BO-1 reste bloqué** — son premier arbitrage (le
déclencheur des relances : cron sur le VPS ou tâche applicative) ne peut pas se trancher
sans savoir ce que la machine fait tourner. Et tout ce qui s'ajoute d'ici là s'ajoute à
du code qui n'a jamais tourné en production : WeasyPrint et ses bibliothèques natives,
X-Accel-Redirect, CSRF derrière un proxy HTTPS.
