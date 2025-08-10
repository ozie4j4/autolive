#!/usr/bin/env bash
set -euo pipefail

APP_NAME="${APP_NAME:-autolive}"
APP_PORT="${APP_PORT:-5000}"
REPO_URL="${REPO_URL:-}"
PY="python3"
APP_DIR="/var/www/${APP_NAME}"

if [ -z "$REPO_URL" ]; then
  echo "❌ REPO_URL belum diisi. Contoh:"
  echo 'REPO_URL="https://github.com/ozie4j4/autolive.git" APP_NAME="autolive" ./install.sh'
  exit 1
fi

echo "===> Update & install packages"
apt update -y
DEBIAN_FRONTEND=noninteractive apt upgrade -y
apt install -y python3 python3-venv python3-pip ffmpeg nginx git pkg-config build-essential curl

echo "===> Siapkan direktori app: $APP_DIR"
mkdir -p /var/www
if [ ! -d "$APP_DIR/.git" ]; then
  if [ -d "$APP_DIR" ] && [ -n "$(ls -A "$APP_DIR" || true)" ]; then
    echo "⚠️  $APP_DIR sudah ada (bukan repo git). Dipakai apa adanya."
  else
    git clone "$REPO_URL" "$APP_DIR"
  fi
else
  git -C "$APP_DIR" pull --ff-only || true
fi

cd "$APP_DIR"

echo "===> Buat folder penting"
mkdir -p "$APP_DIR/uploads/videos" "$APP_DIR/uploads/thumbnails" \
         "$APP_DIR/tokens" "$APP_DIR/csv_uploads" "$APP_DIR/playlists" \
         "$APP_DIR/logs" "$APP_DIR/static" "$APP_DIR/templates/stream_configs"

echo "===> Virtualenv & dependencies"
if [ ! -d "$APP_DIR/venv" ]; then
  $PY -m venv "$APP_DIR/venv"
fi
source "$APP_DIR/venv/bin/activate"
pip install -U pip wheel setuptools
if [ -f "$APP_DIR/requirements.lock" ]; then
  pip install -r "$APP_DIR/requirements.lock"
elif [ -f "$APP_DIR/requirements.txt" ]; then
  pip install -r "$APP_DIR/requirements.txt"
else
  pip install Flask gunicorn requests Pillow pandas google-api-python-client google-auth google-auth-oauthlib google-auth-httplib2
fi
deactivate

echo "===> .env (SECRET_KEY, UPLOAD_DIR)"
if [ ! -f "$APP_DIR/.env" ]; then
  $PY - <<'PY' > "$APP_DIR/.env"
import secrets
print("SECRET_KEY="+secrets.token_hex(32))
PY
  echo "UPLOAD_DIR=$APP_DIR/uploads" >> "$APP_DIR/.env"
fi

SERVICE_PATH="/etc/systemd/system/${APP_NAME}.service"
echo "===> systemd service"
cat > "$SERVICE_PATH" <<SERVICE
[Unit]
Description=${APP_NAME} Flask App
After=network.target

[Service]
User=root
WorkingDirectory=${APP_DIR}
Environment=PATH=${APP_DIR}/venv/bin
EnvironmentFile=-${APP_DIR}/.env
ExecStart=${APP_DIR}/venv/bin/gunicorn --workers 3 --timeout 300 --bind 127.0.0.1:${APP_PORT} app:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
SERVICE

systemctl daemon-reload
systemctl enable "${APP_NAME}"
systemctl restart "${APP_NAME}"

NGINX_SITE="/etc/nginx/sites-available/${APP_NAME}"
echo "===> Nginx reverse proxy"
cat > "$NGINX_SITE" <<NGINX
server {
    listen 80;
    server_name _;

    client_max_body_size 1024M;

    location /static/ {
        alias ${APP_DIR}/static/;
        expires 30d;
        access_log off;
    }

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
NGINX

ln -sf "$NGINX_SITE" "/etc/nginx/sites-enabled/${APP_NAME}"
nginx -t
systemctl reload nginx

echo "===> logrotate"
cat > "/etc/logrotate.d/${APP_NAME}" <<ROT
${APP_DIR}/logs/*.log {
  weekly
  rotate 12
  compress
  missingok
  notifempty
  copytruncate
}
ROT

IP_PUB="$(curl -fsSL ifconfig.me || echo 'SERVER_IP')"
echo "✅ Selesai. Akses: http://${IP_PUB}"
echo "ℹ️  Logs: journalctl -u ${APP_NAME} -f"
