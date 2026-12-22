#!/usr/bin/env bash
set -euo pipefail

T3_HOME="${T3CODE_HOME:-$HOME/.t3}"
PLUGIN_DIR="${T3_HOME}/quota-plugin"

mkdir -p "${PLUGIN_DIR}"
touch "${PLUGIN_DIR}/.client-disabled"
systemctl --user disable --now t3-quota-bridge.service 2>/dev/null || true

strip_plugin_tag() {
  local html_path="$1"
  python3 - "$html_path" <<'PY_EOF'
import os
import pathlib
import re
import sys

p = pathlib.Path(sys.argv[1])
if not p.is_file():
    sys.exit(0)

text = p.read_text(encoding="utf-8")
# Remove only the <script ... data-t3-dsh-quota="1" ...></script> tag (and its own line padding)
# so other T3 plugins' injections in index.html stay intact.
pattern = re.compile(
    r'[ \t]*<script\b[^>]*\bdata-t3-dsh-quota="1"[^>]*>\s*</script>[ \t]*(?:\r?\n)?',
    re.IGNORECASE,
)
updated, count = pattern.subn("", text)
if count > 0:
    tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}")
    tmp.write_text(updated, encoding="utf-8")
    os.chmod(tmp, p.stat().st_mode & 0o777)
    os.replace(tmp, p)
PY_EOF
}

if [[ -d "${T3_HOME}/runtime/versions" ]]; then
  for ver_dir in "${T3_HOME}/runtime/versions/"*; do
    [[ -d "${ver_dir}" ]] || continue
    client_dir="${ver_dir}/client"
    [[ -d "${client_dir}" ]] || continue
    strip_plugin_tag "${client_dir}/index.html"
    rm -f \
      "${client_dir}/t3-quota-plugin.js" \
      "${client_dir}/t3-quota-snapshot.json" \
      "${client_dir}/t3-local-telemetry.json" \
      "${client_dir}/.t3-quota-plugin.js.tmp-"* \
      "${client_dir}/.t3-quota-snapshot.json.tmp-"* \
      "${client_dir}/.t3-local-telemetry.json.tmp-"*
  done
fi

echo "Removed t3code-quota-plugin tags and generated client files, and stopped t3-quota-bridge.service (t3code.service was NOT restarted)."
