#!/usr/bin/env bash
set -euo pipefail

T3_HOME="${T3CODE_HOME:-$HOME/.t3}"
PLUGIN_DIR="${T3_HOME}/quota-plugin"

mkdir -p "${PLUGIN_DIR}"
touch "${PLUGIN_DIR}/.client-disabled"
systemctl --user disable --now t3-quota-bridge.service 2>/dev/null || true

if [[ -d "${T3_HOME}/runtime/versions" ]]; then
  for ver_dir in "${T3_HOME}/runtime/versions/"*; do
    [[ -d "${ver_dir}" ]] || continue
    ver="$(basename "${ver_dir}")"
    orig="${PLUGIN_DIR}/backups/index.html.${ver}.orig"
    if [[ -f "${orig}" && -d "${ver_dir}/client" ]]; then
      cp -a "${orig}" "${ver_dir}/client/index.html"
    fi
    rm -f "${ver_dir}/client/t3-quota-plugin.js" "${ver_dir}/client/t3-quota-snapshot.json"
  done
fi

echo "Rolled back client UI injection and stopped t3-quota-bridge.service (t3code.service was NOT restarted)."
