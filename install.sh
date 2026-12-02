#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run: sudo bash install.sh"
  exit 1
fi
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
target_dir="/opt/astrbot-play-together-relay"
command -v python3 >/dev/null || { echo "Install python3 and python3-venv first."; exit 1; }
mkdir -p "$target_dir"
for item in server.py requirements.txt play-together-relay.service; do
  if [[ "$source_dir/$item" != "$target_dir/$item" ]]; then
    install -m 644 "$source_dir/$item" "$target_dir/$item"
  fi
done
if ! id play-relay >/dev/null 2>&1; then
  useradd --system --home-dir "$target_dir" --shell /usr/sbin/nologin play-relay
fi
if [[ ! -x "$target_dir/.venv/bin/python" ]]; then
  python3 -m venv "$target_dir/.venv" || { echo "Install python3-venv, then run this script again."; exit 1; }
fi
"$target_dir/.venv/bin/python" -m pip install -r "$target_dir/requirements.txt"
if [[ ! -f "$target_dir/relay.env" ]]; then
  relay_key="$($target_dir/.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
  printf 'PLAY_RELAY_KEY=%s\nPLAY_RELAY_HOST=0.0.0.0\nPLAY_RELAY_PORT=8787\n' "$relay_key" > "$target_dir/relay.env"
fi
chown root:play-relay "$target_dir/relay.env"
chmod 640 "$target_dir/relay.env"
install -m 644 "$target_dir/play-together-relay.service" /etc/systemd/system/play-together-relay.service
systemctl daemon-reload
systemctl enable play-together-relay
systemctl restart play-together-relay
echo "Relay installed. View its key: sudo cat $target_dir/relay.env"
echo "Allow the configured TCP port in the cloud security group and host firewall."
echo "Check: curl http://127.0.0.1:8787/health"
echo "Logs: journalctl -u play-together-relay -f"
