#!/usr/bin/env bash
# One-time bootstrap for the production nginx+certbot setup
# (docker-compose.prod.yml, nginx/templates/default.conf.template).
#
# The chicken-and-egg problem this works around: nginx's HTTPS server
# block needs a certificate file to exist before nginx will even start,
# but certbot needs nginx already serving the ACME HTTP-01 challenge path
# over plain HTTP before it can *issue* that certificate. The standard fix
# (this script, adapted from the widely-used certbot/nginx docker-compose
# recipe) is: generate a throwaway self-signed cert so nginx can start at
# all, obtain the real one via the ACME challenge, then discard the
# throwaway and reload nginx with the real cert.
#
# Usage: DOMAIN=review.example.com CERTBOT_EMAIL=you@example.com ./scripts/init-letsencrypt.sh
#
# Not run against a real domain in this session — no VPS/DNS was available
# in this sandboxed environment (see ARCHITECTURE.md §5n). This follows
# the standard recipe closely enough that it should work as-is against a
# real domain with DNS already pointed at the host, but treat a fresh
# deployment's first run as the actual test of this script, not this
# comment.

set -euo pipefail

if [[ -z "${DOMAIN:-}" ]]; then
  echo "DOMAIN must be set, e.g. DOMAIN=review.example.com $0" >&2
  exit 1
fi
CERTBOT_EMAIL="${CERTBOT_EMAIL:-}"
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
DATA_PATH="./certbot-data"

if [[ -d "$DATA_PATH" ]]; then
  read -rp "Existing certbot data found at $DATA_PATH — continue and replace it? [y/N] " decision
  if [[ "$decision" != "y" && "$decision" != "Y" ]]; then
    exit 0
  fi
fi

echo "### Creating a throwaway self-signed certificate for $DOMAIN so nginx can start ..."
mkdir -p "$DATA_PATH/conf/live/$DOMAIN"
docker run --rm -v "$(pwd)/$DATA_PATH/conf:/etc/letsencrypt" certbot/certbot \
  openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
    -keyout "/etc/letsencrypt/live/$DOMAIN/privkey.pem" \
    -out "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" \
    -subj "/CN=localhost"

echo "### Starting nginx with the throwaway certificate ..."
DOMAIN="$DOMAIN" $COMPOSE up -d nginx

echo "### Deleting the throwaway certificate ..."
docker run --rm -v "$(pwd)/$DATA_PATH/conf:/etc/letsencrypt" certbot/certbot \
  rm -rf "/etc/letsencrypt/live/$DOMAIN" "/etc/letsencrypt/archive/$DOMAIN" "/etc/letsencrypt/renewal/$DOMAIN.conf"

echo "### Requesting the real Let's Encrypt certificate for $DOMAIN ..."
email_arg="--register-unsafely-without-email"
if [[ -n "$CERTBOT_EMAIL" ]]; then
  email_arg="--email $CERTBOT_EMAIL --no-eff-email"
fi
docker run --rm \
  -v "$(pwd)/$DATA_PATH/conf:/etc/letsencrypt" \
  -v "$(pwd)/$DATA_PATH/www:/var/www/certbot" \
  certbot/certbot certonly --webroot -w /var/www/certbot \
    $email_arg -d "$DOMAIN" --agree-tos --non-interactive

echo "### Reloading nginx with the real certificate ..."
DOMAIN="$DOMAIN" $COMPOSE exec nginx nginx -s reload

echo "Done. $DOMAIN should now be serving over HTTPS with a real certificate."
