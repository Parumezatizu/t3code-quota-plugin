#!/usr/bin/env bash
set -euo pipefail

T3_HOME="${T3CODE_HOME:-$HOME/.t3}"
SETTINGS="${T3_HOME}/userdata/settings.json"
BACKUP_DIR="${T3_HOME}/quota-plugin/backups"
QUOTA_PORT="${T3_QUOTA_BIND_PORT:-18793}"
mkdir -p "${BACKUP_DIR}"

echo "[1/3] Stopping t3code.service safely so settings.json is not overwritten from memory..."
systemctl --user stop t3code.service

if [[ -f "${SETTINGS}" ]]; then
  cp -a "${SETTINGS}" "${BACKUP_DIR}/settings.json.bak-$(date +%Y%m%d-%H%M%S)"
fi

echo "[2/3] Merging HTTP Quota Source (HttpQuotaResponse v1) & native Usage permissions into settings.json..."
T3_SETTINGS_PATH="${SETTINGS}" T3_QUOTA_PORT="${QUOTA_PORT}" python3 - <<'PY_EOF'
import json, os, pathlib

p = pathlib.Path(os.environ["T3_SETTINGS_PATH"])
port = os.environ["T3_QUOTA_PORT"]
data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

pi = data.setdefault("providerInstances", {})
for key, driver in [("codex", "codex"), ("antigravity", "antigravity"), ("opencode", "opencode")]:
    inst = pi.setdefault(key, {"driver": driver, "enabled": True})
    inst["usageAccess"] = "allowed"

sources = data.setdefault("usageLimitSources", {})
sources["local-dsh-quota-bridge"] = {
    "kind": "http",
    "label": "Subscriptions (Codex / Antigravity / OpenCode Go)",
    "url": f"http://127.0.0.1:{port}/t3-http-quota",
    "managementKey": "",
    "enabled": True,
}

p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY_EOF

echo "[3/3] Starting t3code.service..."
systemctl --user start t3code.service
systemctl --user status t3code.service --no-pager | head -n 12
echo "T3 Code restarted and native Usage -> Limits + DSH composer quota ring are both active."
