#!/usr/bin/env bash
#
# installer.sh — Première installation sur un serveur Ubuntu 24.04 / Debian 13.
#
#   sudo DOMAINE=improliante.univ-enragee.fr EMAIL=vous@exemple.fr bash installer.sh
#
# Le script se relance sans danger : il garde les secrets, la base et la
# configuration Nginx déjà en place, et reprend ce qui manque. Cas typique :
# le DNS n'était pas encore prêt, donc pas de certificat au premier passage.
#
# Le site naît FERMÉ (mot de passe commun, noindex). L'ouvrir à tous :
#   sudo rm /etc/nginx/improliante-acces.conf && sudo systemctl reload nginx
#
# Prévu pour une machine PARTAGÉE avec d'autres sites : il ajoute un vhost, un
# rôle et une base PostgreSQL, sans mettre à jour ni redémarrer Nginx ou
# PostgreSQL, et sans toucher aux autres sites.
#
# Ce qu'il ne fait PAS : copier les sauvegardes hors du serveur (voir
# RCLONE_REMOTE dans backup.sh), l'envoi de courriels, le pare-feu, ni la
# déclaration du webhook côté GitHub.
set -euo pipefail

DOMAINE="${DOMAINE:?Indiquer le domaine : DOMAINE=improliante.exemple.fr}"
EMAIL="${EMAIL:-}"        # facultatif : alertes d'expiration du certificat
DEPOT="${DEPOT:-https://github.com/Hsbtqemy/Improliante.git}"
BRANCHE="main"            # celle que deploy.sh aligne

BASE="/srv/asso"
APP="$BASE/app"
SITE_NGINX="/etc/nginx/sites-available/improliante"
ACCES_NGINX="/etc/nginx/improliante-acces.conf"
MOTS_DE_PASSE="/etc/nginx/improliante.htpasswd"

etape() { printf '\n==> %s\n' "$*"; }
arret() { printf 'ERREUR : %s\n' "$*" >&2; exit 1; }
en_deploy() { sudo -u deploy -H "$@"; }

# --- 0. Contrôles, avant toute modification ---------------------------
[ "$(id -u)" -eq 0 ] || arret "à lancer avec sudo."
[[ "$DOMAINE" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || arret "domaine invalide : $DOMAINE"
command -v apt-get >/dev/null || arret "serveur Debian ou Ubuntu attendu."
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null \
    || arret "Python 3.12 au moins est requis (Ubuntu 24.04 ou Debian 13)."
# Un autre serveur web (Apache…) tient peut-être déjà le port 80 : installer
# Nginx par-dessus échouerait à moitié, ou couperait le site en place.
if [ -n "$(ss -ltnpH 'sport = :80' | grep -v '"nginx"' || true)" ]; then
    arret "le port 80 est déjà pris par un autre logiciel que Nginx."
fi

# --- 1. Paquets -------------------------------------------------------
etape "Paquets système"
export DEBIAN_FRONTEND=noninteractive
# Sur une machine partagée, `install` mettrait à niveau un Nginx ou un
# PostgreSQL déjà là, et needrestart relancerait d'autres services.
export NEEDRESTART_SUSPEND=1
apt-get update -qq
apt-get install -y -qq --no-upgrade git sudo openssl python3-venv postgresql nginx \
    certbot python3-certbot-nginx \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libfontconfig1 fonts-dejavu-core

# --- 2. Compte et dossiers --------------------------------------------
etape "Compte deploy et dossiers"
id deploy >/dev/null 2>&1 \
    || useradd --system --user-group --home-dir "$BASE" --shell /usr/sbin/nologin deploy
install -d -m 0755 -o deploy -g www-data "$BASE" "$BASE/run"
install -d -m 0750 -o deploy -g www-data "$BASE/logs"
install -d -m 0700 -o deploy -g deploy "$BASE/backups"   # données personnelles
[ -d "$APP/.git" ] || en_deploy git clone --quiet --branch "$BRANCHE" "$DEPOT" "$APP"
install -d -m 0750 -o deploy -g www-data "$APP/media" "$APP/media_prive"
[ -x "$BASE/venv/bin/python" ] || en_deploy /usr/bin/python3 -m venv "$BASE/venv"

# --- 3. Secrets et base -----------------------------------------------
# En hexadécimal : ni `$`, ni antislash, donc lisibles à l'identique par
# systemd, deploy.sh et un shell.
etape "Secrets et base de données"
if [ ! -f "$BASE/app.env" ]; then
    install -m 0600 -o deploy -g deploy /dev/null "$BASE/app.env"
    cat >"$BASE/app.env" <<ENV
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=$(openssl rand -hex 48)
DJANGO_ALLOWED_HOSTS=$DOMAINE
DJANGO_CSRF_TRUSTED_ORIGINS=https://$DOMAINE
PROXIES_DE_CONFIANCE=1
DB_NAME=asso
DB_USER=asso
DB_PASSWORD=$(openssl rand -hex 24)
DB_HOST=localhost
DB_PORT=5432
ENV
fi
if [ ! -f "$BASE/webhook.env" ]; then
    install -m 0600 -o deploy -g deploy /dev/null "$BASE/webhook.env"
    echo "GITHUB_WEBHOOK_SECRET=$(openssl rand -hex 32)" >"$BASE/webhook.env"
fi

systemctl start postgresql
postgres_sql() { (cd / && sudo -u postgres psql -v ON_ERROR_STOP=1 -qtA "$@"); }
DB_PASSWORD=$(sed -n 's/^DB_PASSWORD=//p' "$BASE/app.env")
[ "$(postgres_sql -c "SELECT 1 FROM pg_roles WHERE rolname='asso'")" = 1 ] \
    || postgres_sql -c "CREATE ROLE asso LOGIN"
# Par l'entrée standard : en argument, le mot de passe se lirait dans `ps`.
echo "ALTER ROLE asso PASSWORD '$DB_PASSWORD'" | postgres_sql
# UTF8 explicite : sur un serveur en locale C, la base naîtrait en SQL_ASCII.
[ "$(postgres_sql -c "SELECT 1 FROM pg_database WHERE datname='asso'")" = 1 ] \
    || postgres_sql -c "CREATE DATABASE asso OWNER asso ENCODING 'UTF8' TEMPLATE template0"
# PostgreSQL laisse par défaut tout rôle se connecter à toute base : les autres
# applications de la machine n'ont rien à faire dans celle-ci.
postgres_sql -c "REVOKE CONNECT, TEMPORARY ON DATABASE asso FROM PUBLIC"

# --- 4. Services ------------------------------------------------------
etape "Services et premier déploiement"
install -m 0755 "$APP/deploiement/deploy.sh" "$APP/deploiement/backup.sh" \
    "$APP/deploiement/webhook_receiver.py" "$BASE/"
# Validé AVANT d'être installé : un sudoers faux casse sudo pour tout le monde.
visudo -cqf "$APP/deploiement/sudoers-asso-deploy"
install -m 0440 "$APP/deploiement/sudoers-asso-deploy" /etc/sudoers.d/asso-deploy
install -m 0644 "$APP/deploiement/asso.service" "$APP/deploiement/asso-webhook.service" \
    /etc/systemd/system/
install -m 0644 "$APP/deploiement/logrotate-asso" /etc/logrotate.d/asso
install -m 0644 "$APP/deploiement/cron-asso" /etc/cron.d/asso
systemctl daemon-reload
systemctl enable --quiet asso asso-webhook
en_deploy bash "$BASE/deploy.sh"      # dépendances, migrations, statiques, démarrage
systemctl restart asso-webhook

# --- 5. Nginx ---------------------------------------------------------
etape "Nginx"
if [ ! -f "$SITE_NGINX" ]; then
    # Premier passage seulement : ensuite, certbot a écrit le TLS dans ce
    # fichier, et le verrou a pu être retiré exprès.
    MOT_DE_PASSE=$(openssl rand -hex 6)
    printf 'improliante:%s\n' "$(openssl passwd -apr1 -stdin <<<"$MOT_DE_PASSE")" >"$MOTS_DE_PASSE"
    chown root:www-data "$MOTS_DE_PASSE"
    chmod 0640 "$MOTS_DE_PASSE"
    cat >"$ACCES_NGINX" <<ACCES
auth_basic "Improliante, version provisoire";
auth_basic_user_file $MOTS_DE_PASSE;
add_header X-Robots-Tag "noindex, nofollow" always;
ACCES
    sed "s/^\( *server_name \).*/\1$DOMAINE;/" "$APP/deploiement/nginx-improliante.conf" >"$SITE_NGINX"
    # Sans IPv6 sur la machine, cette ligne empêcherait Nginx de démarrer.
    [ -s /proc/net/if_inet6 ] || sed -i '/listen \[::\]/d' "$SITE_NGINX"
    # Affiché tout de suite : si la suite échoue, une relance ne le remontrerait pas.
    printf '\nAccès au site, À NOTER MAINTENANT (affiché une seule fois) :\n'
    printf '  identifiant  : improliante\n  mot de passe : %s\n' "$MOT_DE_PASSE"
fi
ln -sfn "$SITE_NGINX" /etc/nginx/sites-enabled/improliante
if ! nginx -t -q; then
    # Ne pas laisser un lien fautif : il bloquerait le prochain rechargement
    # de Nginx, donc tous les autres sites de la machine.
    rm -f /etc/nginx/sites-enabled/improliante
    arret "configuration Nginx refusée ; le site a été retiré, les autres ne sont pas touchés."
fi
systemctl enable --quiet nginx
systemctl reload-or-restart nginx

# --- 6. Certificat ----------------------------------------------------
etape "Certificat HTTPS"
if [ -n "$EMAIL" ]; then CONTACT=(--email "$EMAIL"); else CONTACT=(--register-unsafely-without-email); fi
if ! certbot --nginx --non-interactive --agree-tos --redirect --keep-until-expiring \
    "${CONTACT[@]}" -d "$DOMAINE"; then
    arret "pas de certificat. Vérifier que $DOMAINE pointe vers ce serveur, puis relancer la même commande."
fi

cat <<FIN

Le site répond sur https://$DOMAINE

Créer le premier compte administrateur :
  sudo -u deploy bash -c 'set -a; . $BASE/app.env; cd $APP && $BASE/venv/bin/python manage.py createsuperuser'

Mise à jour automatique (facultatif) : GitHub → Settings → Webhooks, en JSON,
  adresse https://$DOMAINE/webhook, secret : sudo cat $BASE/webhook.env
FIN
