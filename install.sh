#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T3_HOME="${T3CODE_HOME:-$HOME/.t3}"
PLUGIN_DIR="${T3_HOME}/quota-plugin"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PYTHON_BIN="$(command -v python3)"

mkdir -p "${PLUGIN_DIR}" "${PLUGIN_DIR}/backups" "${SYSTEMD_USER_DIR}"

cp -a "${SCRIPT_DIR}/collector.py" "${PLUGIN_DIR}/collector.py"
cp -a "${SCRIPT_DIR}/t3-quota-plugin.js" "${PLUGIN_DIR}/t3-quota-plugin.js"
cp -a "${SCRIPT_DIR}/apply-settings-and-restart.sh" "${PLUGIN_DIR}/apply-settings-and-restart.sh"
cp -a "${SCRIPT_DIR}/uninstall.sh" "${PLUGIN_DIR}/rollback.sh"
chmod +x "${PLUGIN_DIR}/collector.py" "${PLUGIN_DIR}/apply-settings-and-restart.sh" "${PLUGIN_DIR}/rollback.sh"

cat <<UNIT_EOF > "${SYSTEMD_USER_DIR}/t3-quota-bridge.service"
[Unit]
Description=T3 Code Subscription Quota Bridge (Codex / Antigravity / OpenCode Go)
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${PLUGIN_DIR}
Environment=T3CODE_HOME=${T3_HOME}
ExecStart=${PYTHON_BIN} ${PLUGIN_DIR}/collector.py
Restart=always
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
UNIT_EOF

rm -f "${PLUGIN_DIR}/.client-disabled"
systemctl --user daemon-reload
systemctl --user enable --now t3-quota-bridge.service

echo "Installed and started t3-quota-bridge.service."
echo "Composer ring UI is now served same-origin from T3 Code without restarting t3code.service."
echo "To also register T3 native Usage -> Limits (requires t3code.service restart), run:"
echo "  ${PLUGIN_DIR}/apply-settings-and-restart.sh"
