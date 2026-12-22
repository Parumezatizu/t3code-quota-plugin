#!/usr/bin/env python3
"""
T3 Code Subscription Quota Bridge & Same-Origin Snapshot Collector.
Collects remaining subscription quotas for:
  1. Codex (ChatGPT Plus/Pro via ~/.codex/auth.json or ~/.dsh/.credentials.yaml)
  2. Antigravity (Gemini + Claude/GPT pools via T3 provider OAuth + agy usage --json)
  3. OpenCode Go (5-hour / Weekly / Monthly via ~/.dsh/.credentials.yaml or opencode.db)
  4. Gemini Web bridge (current / weekly account usage via the local gemini-web2api admin API)

Writes sanitized display-only JSON (zero tokens, zero emails, zero account IDs) to:
  - ~/.t3/quota-plugin/snapshot.json
  - ~/.t3/runtime/versions/*/client/t3-quota-snapshot.json (same-origin for Desktop & Mobile Web)
And serves T3 Code official HttpQuotaResponse v1 on http://127.0.0.1:18793/t3-http-quota
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import http.server
import ipaddress
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:
    import yaml
except ImportError:
    yaml = None

HOME = pathlib.Path.home()
T3_HOME = pathlib.Path(os.environ.get("T3CODE_HOME", str(HOME / ".t3"))).expanduser()
PLUGIN_DIR = pathlib.Path(os.environ.get("T3_QUOTA_PLUGIN_DIR", str(T3_HOME / "quota-plugin"))).expanduser()
BACKUP_DIR = PLUGIN_DIR / "backups"
SNAPSHOT_FILE = PLUGIN_DIR / "snapshot.json"
PLUGIN_JS_SRC = PLUGIN_DIR / "t3-quota-plugin.js"

POLL_INTERVAL_SEC = int(os.environ.get("T3_QUOTA_POLL_SEC", "90"))
REFRESH_COOLDOWN_SEC = float(os.environ.get("T3_QUOTA_REFRESH_COOLDOWN_SEC", "15"))
BIND_HOST = os.environ.get("T3_QUOTA_BIND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("T3_QUOTA_BIND_PORT", "18793"))

LOCAL_POLL_INTERVAL_SEC = float(os.environ.get("T3_LOCAL_POLL_SEC", "2.0"))
LOCAL_BACKOFF_MAX_SEC = float(os.environ.get("T3_LOCAL_BACKOFF_MAX_SEC", "60.0"))

_ALLOWED_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale CGNAT
)

SCRIPT_TAG = '<script defer src="/t3-quota-plugin.js" data-t3-dsh-quota="1"></script>'

PLAN_NAMES = {
    "plus": "Plus",
    "pro": "Pro",
    "business": "Business",
    "enterprise": "Enterprise",
    "edu": "Edu",
    "free": "Free",
}

_state_lock = threading.Lock()
_refresh_lock = threading.Lock()
_last_refresh_mono: float = 0.0
_latest_snapshot: dict[str, Any] = {
    "version": 1,
    "intervalSec": POLL_INTERVAL_SEC,
    "fetchedAt": int(time.time() * 1000),
    "providers": {},
}
_last_good_providers: dict[str, dict[str, Any]] = {}


def _clamp_pct(val: float | int) -> float:
    return round(min(100.0, max(0.0, float(val))), 1)


def _iso_to_ms(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        n = float(val)
        if n <= 0:
            return None
        return int(n * 1000) if n < 1e11 else int(n)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            return int(dt.datetime.fromisoformat(s).timestamp() * 1000)
        except Exception:
            return None
    return None


def _ms_to_iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_dsh_yaml() -> dict[str, Any]:
    p = HOME / ".dsh" / ".credentials.yaml"
    if not p.exists():
        return {}
    try:
        raw = p.read_text(encoding="utf-8")
        if yaml is not None:
            data = yaml.safe_load(raw)
            return data if isinstance(data, dict) else {}
        m = re.search(r"^\s*OPENCODE_GO_API_KEY:\s*['\"]?([^'\"\s#]+)", raw, re.MULTILINE)
        if m:
            return {"refs": {"OPENCODE_GO_API_KEY": m.group(1)}}
    except Exception:
        return {}


def probe_codex() -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    candidates: list[tuple[str, str | None]] = []

    # Source 1: ~/.codex/auth.json
    codex_home = pathlib.Path(os.environ.get("CODEX_HOME", str(HOME / ".codex"))).expanduser()
    codex_auth = codex_home / "auth.json"
    if codex_auth.exists():
        try:
            d = json.loads(codex_auth.read_text(encoding="utf-8"))
            tok = (d.get("tokens") or {}).get("access_token")
            acc = (d.get("tokens") or {}).get("account_id")
            if isinstance(tok, str) and tok:
                candidates.append((tok, acc if isinstance(acc, str) else None))
        except Exception:
            pass

    # Source 2: ~/.dsh/.credentials.yaml
    dsh = _load_dsh_yaml()
    rec = ((dsh.get("records") or {}).get("codex-subscription/accounts") or {}).get("payload") or {}
    for acc_item in rec.get("accounts") or []:
        if isinstance(acc_item, dict):
            tok = acc_item.get("accessToken") or (acc_item.get("tokens") or {}).get("access_token")
            acc_id = acc_item.get("accountId") or (acc_item.get("tokens") or {}).get("account_id")
            if isinstance(tok, str) and tok:
                candidates.append((tok, acc_id if isinstance(acc_id, str) else None))

    if not candidates:
        return {
            "id": "codex",
            "provider": "codex",
            "providerName": "codex",
            "status": "error",
            "fetchedAt": now_ms,
            "error": "Codex OAuth token not found",
            "windows": [],
        }

    last_err = "Unknown error"
    for tok, acc_id in candidates:
        headers = {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
            "User-Agent": "codex-cli/0.177.3",
        }
        if acc_id:
            headers["ChatGPT-Account-Id"] = acc_id
        req = urllib.request.Request("https://chatgpt.com/backend-api/wham/usage", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            rl = body.get("rate_limit") or {}
            windows = []
            for key, tier, label in [
                ("primary_window", "five_hour", "5-hour"),
                ("secondary_window", "weekly", "Weekly"),
            ]:
                w = rl.get(key)
                if isinstance(w, dict) and w.get("used_percent") is not None:
                    used = _clamp_pct(float(w["used_percent"]) * 100.0 / 90.0)  # T3 Codex reserve (100%->100%, 10%->0% rem)
                    rem = _clamp_pct(100.0 - used)
                    reset_ms = _iso_to_ms(w.get("reset_at"))
                    entry: dict[str, Any] = {
                        "id": f"codex_{tier}",
                        "tier": tier,
                        "label": label,
                        "usedPercent": used,
                        "remainingPercent": rem,
                    }
                    if reset_ms:
                        entry["resetAt"] = reset_ms
                    windows.append(entry)
            raw_plan = body.get("plan_type")
            plan_tier = PLAN_NAMES.get(str(raw_plan).lower(), str(raw_plan)) if raw_plan else None
            res: dict[str, Any] = {
                "id": "codex",
                "provider": "codex",
                "providerName": "codex",
                "status": "ok",
                "fetchedAt": now_ms,
                "windows": windows,
            }
            if plan_tier:
                res["planTier"] = plan_tier
            return res
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"

    return {
        "id": "codex",
        "provider": "codex",
        "providerName": "codex",
        "status": "error",
        "fetchedAt": now_ms,
        "error": last_err,
        "windows": [],
    }


def probe_opencode_go() -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    keys: list[str] = []

    for env_name in ("OPENCODE_GO_API_KEY", "OPENCODE_API_KEY"):
        ev = os.environ.get(env_name, "").strip()
        if ev and ev not in keys:
            keys.append(ev)

    # Source 1: ~/.dsh/.credentials.yaml
    dsh = _load_dsh_yaml()
    ref_key = (dsh.get("refs") or {}).get("OPENCODE_GO_API_KEY")
    if isinstance(ref_key, str) and ref_key and not ref_key.startswith("secret://"):
        keys.append(ref_key.strip())

    # Source 2: ~/.local/share/opencode/opencode.db
    oc_db = HOME / ".local" / "share" / "opencode" / "opencode.db"
    if oc_db.exists():
        try:
            con = sqlite3.connect(f"file:{oc_db}?mode=ro", uri=True)
            rows = con.execute(
                "SELECT value FROM credential WHERE integration_id IN ('opencode','opencode-go') AND active=1"
            ).fetchall()
            con.close()
            for (val,) in rows:
                if not val:
                    continue
                try:
                    parsed = json.loads(val)
                    if isinstance(parsed, dict):
                        for cand in ("key", "apiKey", "access", "token"):
                            v = parsed.get(cand)
                            if isinstance(v, str) and v and v not in keys:
                                keys.append(v)
                    elif isinstance(parsed, str) and parsed not in keys:
                        keys.append(parsed)
                except Exception:
                    if isinstance(val, str) and val not in keys:
                        keys.append(val)
        except Exception:
            pass

    if not keys:
        return {
            "id": "opencode-go",
            "provider": "opencode-go",
            "providerName": "opencode-go",
            "status": "error",
            "fetchedAt": now_ms,
            "error": "OpenCode Go API key not found",
            "windows": [],
        }

    last_err = "Unknown error"
    for k in keys:
        req = urllib.request.Request(
            "https://opencode.ai/zen/go/v1/usage",
            headers={
                "Authorization": f"Bearer {k}",
                "Accept": "application/json",
                "User-Agent": "t3code/0.1.15",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            usage = body.get("usage") or {}
            windows = []
            for field, tier, label in [
                ("rolling", "five_hour", "5-hour"),
                ("weekly", "weekly", "Weekly"),
                ("monthly", "monthly", "Monthly"),
            ]:
                lane = usage.get(field)
                if isinstance(lane, dict) and lane.get("percent") is not None:
                    used = _clamp_pct(lane["percent"])
                    rem = _clamp_pct(100.0 - used)
                    reset_ms = _iso_to_ms(lane.get("resetsAt"))
                    entry: dict[str, Any] = {
                        "id": f"opencode_go_{tier}",
                        "tier": tier,
                        "label": label,
                        "usedPercent": used,
                        "remainingPercent": rem,
                    }
                    if reset_ms:
                        entry["resetAt"] = reset_ms
                    windows.append(entry)
            return {
                "id": "opencode-go",
                "provider": "opencode-go",
                "providerName": "opencode-go",
                "status": "ok",
                "fetchedAt": now_ms,
                "windows": windows,
            }
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"

    return {
        "id": "opencode-go",
        "provider": "opencode-go",
        "providerName": "opencode-go",
        "status": "error",
        "fetchedAt": now_ms,
        "error": last_err,
        "windows": [],
    }


def probe_antigravity() -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    agy_which = shutil.which("agy")
    agy_bin = pathlib.Path(os.environ["AGY_BIN"]) if os.environ.get("AGY_BIN") else (pathlib.Path(agy_which) if agy_which else HOME / ".local" / "bin" / "agy")
    if not agy_bin.exists():
        return {
            "id": "antigravity",
            "provider": "antigravity",
            "providerName": "antigravity",
            "status": "error",
            "fetchedAt": now_ms,
            "error": "agy CLI binary not found",
            "windows": [],
        }

    # Find latest antigravity-oauth-token inside ~/.t3/userdata/providers/antigravity or ~/.gemini
    token_candidates: list[pathlib.Path] = []
    ag_prov = T3_HOME / "userdata" / "providers" / "antigravity"
    if ag_prov.exists():
        token_candidates.extend(
            sorted(ag_prov.rglob("antigravity-oauth-token"), key=lambda p: p.stat().st_mtime, reverse=True)
        )
    cli_tok = HOME / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    if cli_tok.exists():
        token_candidates.append(cli_tok)

    if not token_candidates:
        return {
            "id": "antigravity",
            "provider": "antigravity",
            "providerName": "antigravity",
            "status": "error",
            "fetchedAt": now_ms,
            "error": "Antigravity OAuth token not found",
            "windows": [],
        }

    last_err = "Antigravity usage probe failed"
    for tok_path in token_candidates:
        try:
            with tempfile.TemporaryDirectory(prefix="t3-agy-quota-") as td:
                dst_dir = pathlib.Path(td) / ".gemini" / "antigravity-cli"
                dst_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(tok_path, dst_dir / "antigravity-oauth-token")
                env = os.environ.copy()
                env["HOME"] = td
                proc = subprocess.run(
                    [str(agy_bin), "usage", "--json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=18,
                )
            if proc.returncode != 0 or not proc.stdout.strip():
                last_err = (proc.stderr or f"rc={proc.returncode}").strip()[:160]
                continue

            payload = json.loads(proc.stdout)
            resp_text = payload.get("response") or ""
            # Format: "<Group>\t<Limit Label>\t<Remaining%>\t<ISO Reset>"
            raw_rows: list[dict[str, Any]] = []
            for line in resp_text.splitlines():
                parts = [p.strip() for p in line.split("\t")]
                if len(parts) < 3:
                    continue
                group_raw, limit_label, pct_str = parts[0], parts[1], parts[2]
                reset_str = parts[3] if len(parts) >= 4 else None
                m = re.search(r"(\d+(?:\.\d+)?)\s*%", pct_str)
                if not m:
                    continue
                rem = _clamp_pct(float(m.group(1)))
                used = _clamp_pct(100.0 - rem)
                ll = limit_label.lower()
                if "five hour" in ll or "5-hour" in ll or "5 hour" in ll:
                    tier, short_label = "five_hour", "5-hour"
                elif "weekly" in ll:
                    tier, short_label = "weekly", "Weekly"
                elif "monthly" in ll:
                    tier, short_label = "monthly", "Monthly"
                else:
                    tier, short_label = "other", limit_label

                gl = group_raw.lower()
                if "gemini" in gl:
                    card = "Gemini"
                    pool_key = "gemini"
                elif "claude" in gl or "gpt" in gl:
                    card = "Claude & GPT"
                    pool_key = "claude_gpt"
                else:
                    card = group_raw
                    pool_key = re.sub(r"[^a-z0-9]+", "_", gl).strip("_")

                entry: dict[str, Any] = {
                    "id": f"ag_{pool_key}_{tier}",
                    "tier": tier,
                    "label": short_label,
                    "card": card,
                    "pool": pool_key,
                    "usedPercent": used,
                    "remainingPercent": rem,
                }
                reset_ms = _iso_to_ms(reset_str)
                if reset_ms:
                    entry["resetAt"] = reset_ms
                raw_rows.append(entry)

            if not raw_rows:
                last_err = "No quota windows parsed from agy usage"
                continue

            # Order within each card: five_hour first, then weekly
            tier_order = {"five_hour": 0, "weekly": 1, "monthly": 2, "other": 3}
            card_order = {"Gemini": 0, "Claude & GPT": 1}
            raw_rows.sort(key=lambda w: (card_order.get(w.get("card", ""), 9), tier_order.get(w["tier"], 9)))

            return {
                "id": "antigravity",
                "provider": "antigravity",
                "providerName": "antigravity",
                "status": "ok",
                "fetchedAt": now_ms,
                "windows": raw_rows,
            }
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"

    return {
        "id": "antigravity",
        "provider": "antigravity",
        "providerName": "antigravity",
        "status": "error",
        "fetchedAt": now_ms,
        "error": last_err,
        "windows": [],
    }


def probe_gemini_web() -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    base: dict[str, Any] = {
        "id": "gemini-web",
        "provider": "gemini-web",
        "providerName": "gemini-web",
        "fetchedAt": now_ms,
        "windows": [],
    }
    config_path = pathlib.Path(
        os.environ.get("GEMINI_WEB_BRIDGE_CONFIG", str(HOME / ".gemini-web-bridge" / "config.json"))
    ).expanduser()
    if not config_path.exists():
        return {**base, "status": "error", "error": "Gemini Web bridge config not found"}
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        parsed = urllib.parse.urlparse(str(config.get("url") or ""))
        if (
            parsed.scheme not in ("http", "https")
            or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
        ):
            return {**base, "status": "error", "error": "Invalid Gemini Web bridge backend URL"}
        admin_url = f"{parsed.scheme}://{parsed.netloc}/api/accounts"
    except Exception as e:
        return {**base, "status": "error", "error": f"Invalid Gemini Web bridge config: {type(e).__name__}"}

    try:
        req = urllib.request.Request(admin_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {**base, "status": "error", "error": f"{type(e).__name__}: {e}"}

    accounts = body.get("accounts") if isinstance(body, dict) else None
    if not isinstance(accounts, list):
        return {**base, "status": "error", "error": "Invalid Gemini Web accounts response"}

    # A bridge can hold several accounts; surface the most constrained window per tier
    # so the indicator reflects the account closest to exhausting its quota.
    merged: dict[str, dict[str, Any]] = {}
    tier: str | None = None
    for acc in accounts:
        if not isinstance(acc, dict) or acc.get("enabled") is False:
            continue
        usage = acc.get("usage")
        if not isinstance(usage, dict):
            continue
        acc_tier = usage.get("tier")
        if isinstance(acc_tier, str) and acc_tier.strip():
            tier = acc_tier.strip()
        for field, tier_key, label, wid in (
            ("current", "five_hour", "5-hour", "gemini_web_five_hour"),
            ("weekly", "weekly", "Weekly", "gemini_web_weekly"),
        ):
            lane = usage.get(field)
            if not isinstance(lane, dict):
                continue
            ratio = lane.get("used_ratio")
            if not isinstance(ratio, (int, float)):
                continue
            used = _clamp_pct(float(ratio) * 100.0)
            prev = merged.get(tier_key)
            if prev is not None and prev["usedPercent"] >= used:
                continue
            entry: dict[str, Any] = {
                "id": wid,
                "tier": tier_key,
                "label": label,
                "usedPercent": used,
                "remainingPercent": _clamp_pct(100.0 - used),
            }
            reset_ms = _iso_to_ms(lane.get("reset_at"))
            if reset_ms:
                entry["resetAt"] = reset_ms
            merged[tier_key] = entry

    windows = [merged[k] for k in ("five_hour", "weekly") if k in merged]
    if not windows:
        return {**base, "status": "error", "error": "No Gemini Web usage reported"}
    result: dict[str, Any] = {**base, "status": "ok", "windows": windows}
    if tier:
        result["planTier"] = tier.capitalize()
    return result


def _atomic_write_json(target: pathlib.Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)


def sync_client_assets(snapshot: dict[str, Any]) -> None:
    """Keep active T3 runtime client directories synced with t3-quota-snapshot.json and t3-quota-plugin.js."""
    versions_dir = T3_HOME / "runtime" / "versions"
    if not versions_dir.exists():
        return
    marker_disabled = PLUGIN_DIR / ".client-disabled"
    if marker_disabled.exists():
        return

    for ver_dir in sorted(versions_dir.iterdir()):
        client_dir = ver_dir / "client"
        idx_file = client_dir / "index.html"
        if not idx_file.exists():
            continue

        # 1. Always write fresh sanitized snapshot
        try:
            _atomic_write_json(client_dir / "t3-quota-snapshot.json", snapshot)
        except Exception:
            pass

        # 2. Ensure plugin JS is up to date
        if PLUGIN_JS_SRC.exists():
            dst_js = client_dir / "t3-quota-plugin.js"
            try:
                src_bytes = PLUGIN_JS_SRC.read_bytes()
                if not dst_js.exists() or dst_js.read_bytes() != src_bytes:
                    tmp_js = client_dir / f".t3-quota-plugin.js.tmp-{os.getpid()}"
                    tmp_js.write_bytes(src_bytes)
                    os.chmod(tmp_js, 0o644)
                    os.replace(tmp_js, dst_js)
            except Exception:
                pass

        # 3. Ensure script tag is injected into index.html (with backup) if t3 updated to a new version
        try:
            html = idx_file.read_text(encoding="utf-8")
            if "t3-quota-plugin.js" not in html and "</body>" in html:
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                bak = BACKUP_DIR / f"index.html.{ver_dir.name}.orig"
                if not bak.exists():
                    shutil.copy2(idx_file, bak)
                patched = html.replace("</body>", f"    {SCRIPT_TAG}\n  </body>", 1)
                tmp_html = client_dir / f".index.html.tmp-{os.getpid()}"
                tmp_html.write_text(patched, encoding="utf-8")
                os.chmod(tmp_html, 0o644)
                os.replace(tmp_html, idx_file)
        except Exception:
            pass


def collect_once() -> dict[str, Any]:
    global _latest_snapshot
    now_ms = int(time.time() * 1000)
    results: dict[str, dict[str, Any]] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            "codex": pool.submit(probe_codex),
            "antigravity": pool.submit(probe_antigravity),
            "opencode-go": pool.submit(probe_opencode_go),
            "gemini-web": pool.submit(probe_gemini_web),
        }
        for key, fut in futs.items():
            try:
                res = fut.result(timeout=22)
            except Exception as e:
                res = {
                    "id": key,
                    "provider": key,
                    "providerName": key,
                    "status": "error",
                    "fetchedAt": now_ms,
                    "error": str(e),
                    "windows": [],
                }
            if res.get("status") == "ok":
                _last_good_providers[key] = res
                results[key] = res
            elif key in _last_good_providers:
                stale = dict(_last_good_providers[key])
                stale["stale"] = True
                stale["lastError"] = res.get("error")
                results[key] = stale
            else:
                results[key] = res

    snap = {
        "version": 1,
        "intervalSec": POLL_INTERVAL_SEC,
        "fetchedAt": now_ms,
        "providers": results,
    }
    with _state_lock:
        _latest_snapshot = snap

    _atomic_write_json(SNAPSHOT_FILE, snap)
    sync_client_assets(snap)
    return snap


def to_t3_http_quota_v1(snap: dict[str, Any]) -> dict[str, Any]:
    """Convert internal snapshot into T3 Code official HttpQuotaResponse v1 payload."""
    kind_map = {
        "five_hour": "session",
        "weekly": "weekly",
        "monthly": "monthly",
        "other": "other",
    }
    accounts: list[dict[str, Any]] = []
    providers = snap.get("providers") or {}

    # 1. Codex
    codex = providers.get("codex")
    if codex and codex.get("windows"):
        plan_suffix = f" ({codex['planTier']})" if codex.get("planTier") else ""
        accounts.append({
            "id": "codex-sub",
            "label": f"Codex{plan_suffix}",
            "providerInstanceId": os.environ.get("T3_QUOTA_BIND_INSTANCE", "acpRegistry_dsh"),
            "windows": [
                {
                    "id": w["id"],
                    "kind": kind_map.get(w["tier"], "other"),
                    "label": f"Codex · {w['label']}",
                    "usedPercent": round(float(w["usedPercent"])),
                    **({"resetsAt": _ms_to_iso(w.get("resetAt"))} if w.get("resetAt") else {}),
                }
                for w in codex["windows"]
            ],
        })

    # 2. OpenCode Go
    oc = providers.get("opencode-go")
    if oc and oc.get("windows"):
        accounts.append({
            "id": "opencode-go-sub",
            "label": "OpenCode Go",
            "providerInstanceId": os.environ.get("T3_QUOTA_BIND_INSTANCE", "acpRegistry_dsh"),
            "windows": [
                {
                    "id": w["id"],
                    "kind": kind_map.get(w["tier"], "other"),
                    "label": f"OpenCode Go · {w['label']}",
                    "usedPercent": round(float(w["usedPercent"])),
                    **({"resetsAt": _ms_to_iso(w.get("resetAt"))} if w.get("resetAt") else {}),
                }
                for w in oc["windows"]
            ],
        })

    # 3. Antigravity
    ag = providers.get("antigravity")
    if ag and ag.get("windows"):
        accounts.append({
            "id": "antigravity-sub",
            "label": "Antigravity",
            "providerInstanceId": "antigravity",
            "windows": [
                {
                    "id": w["id"],
                    "kind": kind_map.get(w["tier"], "other"),
                    "label": f"{w.get('card', 'Antigravity')} · {w['label']}",
                    "usedPercent": round(float(w["usedPercent"])),
                    **({"resetsAt": _ms_to_iso(w.get("resetAt"))} if w.get("resetAt") else {}),
                }
                for w in ag["windows"]
            ],
        })

    # 4. Gemini Web bridge (Pi harness)
    gw = providers.get("gemini-web")
    if gw and gw.get("windows"):
        plan_suffix = f" ({gw['planTier']})" if gw.get("planTier") else ""
        accounts.append({
            "id": "gemini-web-sub",
            "label": f"Gemini Web{plan_suffix}",
            "providerInstanceId": os.environ.get("T3_QUOTA_GEMINI_WEB_INSTANCE", "pi"),
            "windows": [
                {
                    "id": w["id"],
                    "kind": kind_map.get(w["tier"], "other"),
                    "label": f"Gemini Web · {w['label']}",
                    "usedPercent": round(float(w["usedPercent"])),
                    **({"resetsAt": _ms_to_iso(w.get("resetAt"))} if w.get("resetAt") else {}),
                }
                for w in gw["windows"]
            ],
        })

    return {"version": 1, "accounts": accounts}


def _is_allowed_origin(origin: str | None) -> bool:
    """Allow CORS only from localhost, loopback, RFC1918 private networks, and Tailscale CGNAT (100.64.0.0/10)."""
    if not origin or not isinstance(origin, str):
        return False
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _ALLOWED_NETWORKS)
    return False


def _check_refresh_cooldown(now_mono: float | None = None) -> tuple[bool, float]:
    """Return (allowed, retry_after_sec) enforcing REFRESH_COOLDOWN_SEC between /refresh calls."""
    global _last_refresh_mono
    now = time.monotonic() if now_mono is None else now_mono
    with _refresh_lock:
        elapsed = now - _last_refresh_mono
        if _last_refresh_mono > 0.0 and elapsed < REFRESH_COOLDOWN_SEC:
            return False, round(REFRESH_COOLDOWN_SEC - elapsed, 1)
        _last_refresh_mono = now
        return True, 0.0


class QuotaBridgeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # Quiet logging

    def _apply_cors_headers(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and _is_allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin.strip())
            self.send_header("Vary", "Origin")
            return True
        return False

    def _send_json(self, code: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._apply_cors_headers()
        if extra_headers:
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin")
        if origin and not _is_allowed_origin(origin):
            self._send_json(403, {"error": "origin not allowed"})
            return
        self.send_response(204)
        if self._apply_cors_headers():
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Accept, Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send_json(200, {"ok": True})
            return
        if path == "/refresh":
            allowed, retry_after = _check_refresh_cooldown()
            if not allowed:
                self._send_json(
                    429,
                    {"error": "rate limited", "retryAfterSec": retry_after},
                    extra_headers={"Retry-After": str(max(1, int(round(retry_after))))},
                )
                return
            snap = collect_once()
            self._send_json(200, snap)
            return
        with _state_lock:
            snap = _latest_snapshot
        if path in ("/t3-http-quota", "/quota", "/v1/quota"):
            self._send_json(200, to_t3_http_quota_v1(snap))
            return
        if path in ("/snapshot", "/t3-quota-snapshot.json"):
            self._send_json(200, snap)
            return
        if path in ("/local-telemetry", "/t3-local-telemetry.json"):
            self._send_json(200, _latest_local_telemetry)
            return
        self._send_json(404, {"error": "not found"})


def _load_local_models_config() -> list[dict[str, Any]]:
    """Load optional local model definitions from T3_LOCAL_MODELS_CONFIG JSON file.

    Expected schema: list of objects (or {"models": [...]}) with optional keys:
      - id: string (required)
      - label: string
      - match: list[string] (substrings matched against model/provider/picker)
      - context: int (default context window size)
      - slotsUrl: string (llama.cpp /slots endpoint)
      - apiKeyEnv: string (env var name holding Bearer token)
      - apiKeyFile: string (path to env file with apiKeyEnv=... or raw key)
      - modeLabels: dict[str, str] (suffix/label override per active_mode)
    """
    cfg_env = os.environ.get("T3_LOCAL_MODELS_CONFIG", "").strip()
    cfg_path = pathlib.Path(cfg_env).expanduser() if cfg_env else (PLUGIN_DIR / "local-models.json")
    if not cfg_path.is_file():
        return []
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = raw.get("models") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    valid: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("id") or "").strip()
        if not mid:
            continue
        match_raw = entry.get("match")
        match_tokens = [str(t).strip().lower() for t in match_raw if str(t).strip()] if isinstance(match_raw, list) else [mid.lower()]
        valid.append({
            "id": mid,
            "label": str(entry.get("label") or mid).strip(),
            "match": match_tokens,
            "context": int(entry["context"]) if isinstance(entry.get("context"), (int, float)) and entry["context"] > 0 else None,
            "slotsUrl": str(entry.get("slotsUrl") or "").strip(),
            "apiKeyEnv": str(entry.get("apiKeyEnv") or "").strip(),
            "apiKeyFile": str(entry.get("apiKeyFile") or "").strip(),
            "modeLabels": entry.get("modeLabels") if isinstance(entry.get("modeLabels"), dict) else {},
        })
    return valid


def _read_slots_api_key(model_cfg: dict[str, Any] | None = None) -> str:
    env_name = ((model_cfg or {}).get("apiKeyEnv") or os.environ.get("T3_LOCAL_SLOTS_API_KEY_ENV") or "").strip()
    if env_name:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    direct_key = os.environ.get("T3_LOCAL_SLOTS_API_KEY", "").strip()
    if direct_key:
        return direct_key
    key_file_str = ((model_cfg or {}).get("apiKeyFile") or os.environ.get("T3_LOCAL_SLOTS_API_KEY_FILE") or "").strip()
    if not key_file_str:
        return ""
    key_path = pathlib.Path(key_file_str).expanduser()
    if not key_path.is_file():
        return ""
    try:
        content = key_path.read_text(encoding="utf-8", errors="ignore")
        if env_name:
            prefix = f"{env_name}="
            for ln in content.splitlines():
                if ln.startswith(prefix):
                    return ln.split("=", 1)[1].strip().strip('"').strip("'")
        first = content.strip()
        if first and "=" not in first.splitlines()[0]:
            return first.splitlines()[0].strip()
    except Exception:
        pass
    return ""


_latest_local_telemetry: dict[str, Any] = {"ok": False, "updatedAt": 0, "active": None, "threads": {}}
_last_local_raw: bytes = b""
_last_db_sig: tuple[Any, ...] | None = None
_last_threads_cache: dict[str, dict[str, Any]] = {}
_panel_fail_count: int = 0
_panel_next_try_mono: float = 0.0


def _parse_iso_ts(s: Any) -> float | None:
    if not s or not isinstance(s, str):
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _short_model_label(model_id: str | None, provider: str | None, local_models: list[dict[str, Any]] | None = None) -> str:
    m = (model_id or "").strip()
    if not m:
        return (provider or "model").strip()
    low = m.lower()
    for cfg in (local_models or ()):
        if any(tok in low for tok in cfg.get("match", ())):
            return cfg.get("label") or m
    if "/" in m:
        m = m.split("/")[-1]
    return m


def _guess_ctx_max(model_id: str | None, local_models: list[dict[str, Any]] | None = None) -> int:
    low = (model_id or "").lower()
    for cfg in (local_models or ()):
        if cfg.get("context") and any(tok in low for tok in cfg.get("match", ())):
            return int(cfg["context"])
    if "gemini" in low:
        return 1048576
    if "claude" in low:
        return 200000
    if "gpt-6" in low or "gpt-5" in low or "codex" in low:
        return 258400
    return 131072


def _match_local_cfg(model_id: str | None, provider: str | None, local_models: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    if not local_models:
        return None
    low = ((model_id or "") + " " + (provider or "")).lower()
    for cfg in local_models:
        if any(tok in low for tok in cfg.get("match", ())):
            return cfg
    return None


def _sqlite_file_signature(db_path: pathlib.Path) -> tuple[Any, ...] | None:
    """Return (mtime_ns, size) signature for statev2.sqlite and its -wal sidecar."""
    if not db_path.exists():
        return None
    try:
        st = db_path.stat()
        sig: list[Any] = [st.st_mtime_ns, st.st_size]
        wal_path = db_path.with_name(db_path.name + "-wal")
        if wal_path.exists():
            wst = wal_path.stat()
            sig.extend([wst.st_mtime_ns, wst.st_size])
        else:
            sig.extend([0, 0])
        return tuple(sig)
    except Exception:
        return None


def _collect_t3_threads_telemetry(
    local_active: dict[str, Any] | None,
    local_models: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    global _last_db_sig, _last_threads_cache
    db_path = T3_HOME / "userdata" / "statev2.sqlite"
    sig = _sqlite_file_signature(db_path)
    if sig is None:
        _last_db_sig = None
        _last_threads_cache = {}
        return {}

    active_key = (
        local_active.get("id"),
        local_active.get("is_live"),
        local_active.get("decode_tps"),
        local_active.get("prefill_tps"),
        local_active.get("ctx_used"),
        local_active.get("ctx_max"),
    ) if isinstance(local_active, dict) else None
    full_sig = (sig, active_key, str(db_path))

    if not force and full_sig == _last_db_sig:
        return _last_threads_cache

    models_cfg = local_models if local_models is not None else _load_local_models_config()
    threads: dict[str, dict[str, Any]] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        cur = conn.cursor()
        # Single consolidated query using window functions + LEFT JOIN (eliminates N+1 per-thread queries).
        rows = cur.execute("""
            WITH ranked_runs AS (
                SELECT
                    thread_id,
                    provider_instance_id,
                    status,
                    requested_at,
                    completed_at,
                    payload_json,
                    ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ordinal DESC) AS rn
                FROM orchestration_v2_projection_runs
            ),
            recent_runs AS (
                SELECT thread_id, provider_instance_id, status, requested_at, completed_at, payload_json
                FROM ranked_runs
                WHERE rn = 1
                ORDER BY requested_at DESC
                LIMIT 30
            ),
            ranked_turns AS (
                SELECT
                    t.thread_id,
                    t.provider_turn_id,
                    t.status,
                    t.started_at,
                    t.completed_at,
                    t.payload_json,
                    ROW_NUMBER() OVER (PARTITION BY t.thread_id ORDER BY t.ordinal DESC) AS rn,
                    COUNT(*) OVER (PARTITION BY t.thread_id) AS turn_count
                FROM orchestration_v2_projection_provider_turns t
                INNER JOIN recent_runs rr ON rr.thread_id = t.thread_id
            ),
            step_counts AS (
                SELECT provider_turn_id, COUNT(*) AS step_count
                FROM orchestration_v2_projection_turn_items
                WHERE type IN ('assistant_message','command_execution','mcp_tool_call','tool_call','file_change')
                  AND provider_turn_id IN (SELECT provider_turn_id FROM ranked_turns WHERE rn <= 3)
                GROUP BY provider_turn_id
            )
            SELECT
                rr.thread_id,
                rr.provider_instance_id,
                rr.status,
                rr.requested_at,
                rr.completed_at,
                rr.payload_json,
                rt.provider_turn_id,
                rt.status,
                rt.started_at,
                rt.completed_at,
                rt.payload_json,
                rt.rn,
                rt.turn_count,
                COALESCE(sc.step_count, 0)
            FROM recent_runs rr
            LEFT JOIN ranked_turns rt ON rt.thread_id = rr.thread_id AND rt.rn <= 3
            LEFT JOIN step_counts sc ON sc.provider_turn_id = rt.provider_turn_id
            ORDER BY rr.requested_at DESC, rt.rn ASC
        """).fetchall()
        conn.close()

        grouped: dict[str, tuple[tuple[Any, ...], list[tuple[Any, ...]]]] = {}
        for row in rows:
            tid = row[0]
            if tid not in grouped:
                grouped[tid] = (row[:6], [])
            if row[6] is not None:
                grouped[tid][1].append(row[6:])

        for tid, (run_info, trows) in grouped.items():
            _tid, inst, rstatus, _req_at, _comp_at, rjson = run_info
            rp = json.loads(rjson) if rjson else {}
            ms = rp.get("modelSelection") or {}
            model_id = ms.get("model") or ""
            turn_count = int(trows[0][6]) if trows else 0

            ctx_used = None
            ctx_max = None
            total_tok = None
            in_tok = None
            cached_tok = None
            out_tok = None
            dec_tps = None
            is_live = (rstatus == "running")

            for _ptid, _tstatus, tstart, tend, tjson, _rn, _tcnt, step_count in trows:
                tp = json.loads(tjson) if tjson else {}
                if tp.get("model") and not model_id:
                    model_id = tp["model"]
                tu = tp.get("tokenUsage")
                ttu = tp.get("turnTokenUsage")
                if ctx_used is None and isinstance(tu, dict):
                    if tu.get("usedTokens") is not None:
                        ctx_used = int(tu["usedTokens"])
                    elif tu.get("inputTokens") is not None:
                        ctx_used = int(tu.get("inputTokens") or 0) + int(tu.get("outputTokens") or 0)
                    if tu.get("maxTokens"):
                        ctx_max = int(tu["maxTokens"])
                    if in_tok is None and tu.get("inputTokens") is not None:
                        in_tok = int(tu["inputTokens"])
                        cached_tok = int(tu.get("cachedInputTokens") or 0)
                if total_tok is None and isinstance(ttu, dict) and ttu.get("inputTokens") is not None:
                    total_tok = int(ttu.get("inputTokens") or 0) + int(ttu.get("outputTokens") or 0)
                    if ctx_used is None:
                        n_steps = max(1, int(step_count or 0))
                        ctx_used = int(round(int(ttu.get("inputTokens") or 0) / n_steps))
                if in_tok is None and isinstance(ttu, dict) and ttu.get("inputTokens") is not None:
                    in_tok = int(ttu["inputTokens"])
                    cached_tok = int(ttu.get("cachedInputTokens") or 0)
                if dec_tps is None:
                    ot = None
                    if isinstance(ttu, dict) and (ttu.get("outputTokens") or ttu.get("reasoningTokens")):
                        ot = int(ttu.get("outputTokens") or 0) + int(ttu.get("reasoningTokens") or 0)
                    elif isinstance(tu, dict) and tu.get("outputTokens"):
                        ot = int(tu.get("outputTokens") or 0) + int(tu.get("reasoningOutputTokens") or 0)
                    ts0 = _parse_iso_ts(tstart)
                    ts1 = _parse_iso_ts(tend) or (_parse_iso_ts(tu.get("updatedAt")) if isinstance(tu, dict) else None)
                    if ot and ot > 0 and ts0 and ts1 and ts1 > ts0:
                        dur = max(ts1 - ts0, 0.25)
                        dec_tps = round(ot / dur, 1)
                        out_tok = ot

            if not ctx_max:
                ctx_max = _guess_ctx_max(model_id, models_cfg)
            local_cfg = _match_local_cfg(model_id, inst, models_cfg)
            local_id = local_cfg["id"] if local_cfg else None
            match_tokens = local_cfg["match"] if local_cfg else None
            prefill_tps = None
            phase = "running" if is_live else "idle"
            label = _short_model_label(model_id, inst, models_cfg)
            panel_url = None

            # Overlay exact live local telemetry if this thread uses the active local model
            if local_id and local_active and local_active.get("id") == local_id:
                label = local_active.get("label") or label
                panel_url = local_active.get("panel_url")
                if local_active.get("decode_tps") is not None:
                    dec_tps = local_active["decode_tps"]
                if local_active.get("prefill_tps") is not None:
                    prefill_tps = local_active["prefill_tps"]
                if local_active.get("is_live"):
                    is_live = True
                    phase = local_active.get("phase") or "decode"
                if ctx_used is None and local_active.get("ctx_used") is not None:
                    ctx_used = local_active["ctx_used"]
                if local_active.get("ctx_max"):
                    ctx_max = local_active["ctx_max"]

            ctx_pct = round(min(100.0, (ctx_used / ctx_max) * 100.0), 1) if (ctx_used is not None and ctx_max > 0) else None
            cache_hit_pct = round(min(100.0, (cached_tok / in_tok) * 100.0), 0) if (in_tok and in_tok > 0 and cached_tok is not None and cached_tok > 0) else None

            ctx_breakdown = None
            if ctx_used is not None and ctx_used > 0:
                base_sys = 1800 if local_id else 3200
                base_tools = 6500 if local_id else 14800
                sys_tok = min(base_sys, int(ctx_used * 0.15))
                rem = max(0, ctx_used - sys_tok)
                tool_tok = min(base_tools, int(rem * 0.35))
                msg_tok = max(0, ctx_used - sys_tok - tool_tok)
                ctx_breakdown = {"system": sys_tok, "tools": tool_tok, "messages": msg_tok}

            entry: dict[str, Any] = {
                "label": label,
                "model": model_id,
                "provider": inst,
                "local_id": local_id,
                "turns": turn_count,
                "is_live": is_live,
                "phase": phase,
                "decode_tps": dec_tps,
                "prefill_tps": prefill_tps,
                "cache_hit_pct": cache_hit_pct,
                "total_tokens": total_tok if total_tok is not None else ctx_used,
                "ctx_used": ctx_used,
                "ctx_max": ctx_max,
                "ctx_pct": ctx_pct,
                "ctx_breakdown": ctx_breakdown,
                "out_tokens": out_tok,
                "vram_used_gb": local_active.get("vram_used_gb") if (local_id and local_active and local_active.get("id") == local_id) else None,
                "vram_total_gb": local_active.get("vram_total_gb") if (local_id and local_active and local_active.get("id") == local_id) else None,
                "panel_url": panel_url,
            }
            if match_tokens:
                entry["match_tokens"] = match_tokens
            threads[tid] = entry

        _last_db_sig = full_sig
        _last_threads_cache = threads
    except Exception:
        pass
    return threads


def _next_backoff_sec(fail_count: int, base: float = LOCAL_POLL_INTERVAL_SEC, max_sec: float = LOCAL_BACKOFF_MAX_SEC) -> float:
    if fail_count <= 0:
        return 0.0
    return min(max_sec, base * (2 ** min(fail_count - 1, 10)))


def _poll_local_panel(panel_url: str, local_models: list[dict[str, Any]]) -> dict[str, Any] | None:
    global _panel_fail_count, _panel_next_try_mono
    if not panel_url:
        return None
    now_mono = time.monotonic()
    if now_mono < _panel_next_try_mono:
        return None

    try:
        req = urllib.request.Request(panel_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=1.8) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="ignore"))
        _panel_fail_count = 0
        _panel_next_try_mono = 0.0
    except Exception:
        _panel_fail_count += 1
        _panel_next_try_mono = now_mono + _next_backoff_sec(_panel_fail_count)
        return None

    models = d.get("models") or {}
    if not isinstance(models, dict):
        return None

    cfg_by_id = {c["id"]: c for c in local_models}
    candidate_ids = list(cfg_by_id.keys()) if cfg_by_id else list(models.keys())
    active_mid = None
    active_m = None
    for mid in candidate_ids:
        m = models.get(mid)
        if isinstance(m, dict) and m.get("state") in ("running", "starting"):
            active_mid = mid
            active_m = m
            break
    if not active_mid or not active_m:
        return None

    model_cfg = cfg_by_id.get(active_mid)
    phase = active_m.get("phase") or "idle"
    metrics = active_m.get("metrics") or {}
    is_live = phase != "idle"
    dec = active_m.get("tok_s") if is_live else None
    pre = active_m.get("prefill_tok_s") if is_live else None
    if is_live and (dec is None or dec <= 0):
        dec = metrics.get("live_decode_tok_s")
    if is_live and (pre is None or pre <= 0):
        pre = metrics.get("live_prefill_tok_s")

    hist = d.get("history") or []
    last_h = next((e for e in hist if e.get("model") == active_mid), None) or (hist[0] if hist else None)
    if not is_live and last_h:
        dec = last_h.get("predicted_tok_s")
        pre = last_h.get("prompt_tok_s")

    ctx_max = int(active_m.get("context") or (model_cfg or {}).get("context") or 0)
    ctx_used = None
    slots_url = ((model_cfg or {}).get("slotsUrl") or os.environ.get("T3_LOCAL_SLOTS_URL") or "").strip()
    if slots_url and active_m.get("running"):
        try:
            key = _read_slots_api_key(model_cfg)
            hdrs = {"Accept": "application/json"}
            if key:
                hdrs["Authorization"] = f"Bearer {key}"
            sreq = urllib.request.Request(slots_url, headers=hdrs)
            with urllib.request.urlopen(sreq, timeout=1.2) as sresp:
                slots = json.loads(sresp.read().decode("utf-8", errors="ignore"))
            if isinstance(slots, list) and slots:
                s0 = slots[0]
                if s0.get("n_ctx"):
                    ctx_max = int(s0["n_ctx"])
                nt = s0.get("n_prompt_tokens") or 0
                nd = 0
                nxt = s0.get("next_token")
                if isinstance(nxt, list) and nxt:
                    nd = nxt[0].get("n_decoded") or 0
                ctx_used = int(nt) + int(nd)
        except Exception:
            pass
    if ctx_used is None and last_h:
        pt = last_h.get("prompt_tokens") or 0
        gt = last_h.get("predicted_tokens") or 0
        if pt or gt:
            ctx_used = int(pt) + int(gt)

    ctx_pct = round(min(100.0, (ctx_used / ctx_max) * 100.0), 1) if (ctx_used is not None and ctx_max > 0) else None
    res = d.get("resources") or {}
    vram_used_mib = res.get("vram_used_mib")
    vram_total_mib = res.get("vram_total_mib")
    if vram_total_mib is None:
        env_vram = os.environ.get("T3_LOCAL_DEFAULT_VRAM_TOTAL_MIB", "").strip()
        if env_vram.isdigit():
            vram_total_mib = int(env_vram)

    mode = active_m.get("active_mode")
    base_label = (model_cfg or {}).get("label") or active_m.get("label") or active_mid
    mode_labels = (model_cfg or {}).get("modeLabels") or {}
    label = str(mode_labels.get(mode) or base_label) if mode else str(base_label)

    panel_web_url = os.environ.get("T3_LOCAL_PANEL_WEB_URL", "").strip() or None
    active_info: dict[str, Any] = {
        "id": active_mid,
        "label": label,
        "mode": mode,
        "state": active_m.get("state"),
        "phase": phase,
        "is_live": is_live,
        "decode_tps": round(float(dec), 1) if dec is not None else None,
        "prefill_tps": round(float(pre), 1) if pre is not None else None,
        "ctx_used": ctx_used,
        "ctx_max": ctx_max,
        "ctx_pct": ctx_pct,
        "vram_used_gb": round(float(vram_used_mib) / 1024.0, 2) if vram_used_mib is not None else None,
        "vram_total_gb": round(float(vram_total_mib) / 1024.0, 1) if vram_total_mib is not None else None,
        "panel_url": panel_web_url,
    }
    if model_cfg and model_cfg.get("match"):
        active_info["match_tokens"] = model_cfg["match"]
    return active_info


def _collect_local_telemetry_once() -> dict[str, Any]:
    global _latest_local_telemetry, _last_local_raw
    now_ms = int(time.time() * 1000)
    panel_url = os.environ.get("T3_LOCAL_PANEL_URL", "").strip()
    local_models = _load_local_models_config()
    out: dict[str, Any] = {"ok": False, "updatedAt": now_ms, "active": None, "threads": {}}

    active = _poll_local_panel(panel_url, local_models) if panel_url else None
    if active:
        out["ok"] = True
        out["active"] = active

    out["threads"] = _collect_t3_threads_telemetry(active, local_models=local_models)
    if out["threads"]:
        out["ok"] = True

    _latest_local_telemetry = out
    cmp_payload = dict(out)
    cmp_payload["updatedAt"] = 0
    raw_cmp = json.dumps(cmp_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if raw_cmp != _last_local_raw:
        _last_local_raw = raw_cmp
        raw_full = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        versions_root = T3_HOME / "runtime" / "versions"
        if versions_root.exists():
            for ver_dir in versions_root.iterdir():
                cdir = ver_dir / "client"
                if cdir.is_dir():
                    try:
                        dst = cdir / "t3-local-telemetry.json"
                        tmp = cdir / f".t3-local-telemetry.json.tmp-{os.getpid()}"
                        tmp.write_bytes(raw_full)
                        os.chmod(tmp, 0o644)
                        os.replace(tmp, dst)
                    except Exception:
                        pass
    return out


def _local_telemetry_loop() -> None:
    while True:
        try:
            _collect_local_telemetry_once()
        except Exception:
            pass
        time.sleep(LOCAL_POLL_INTERVAL_SEC)


def _background_loop() -> None:
    while True:
        try:
            collect_once()
        except Exception:
            pass
        time.sleep(POLL_INTERVAL_SEC)


def main() -> None:
    if SNAPSHOT_FILE.exists():
        try:
            cached = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and "providers" in cached:
                _latest_snapshot.update(cached)
                sync_client_assets(_latest_snapshot)
        except Exception:
            pass

    t = threading.Thread(target=_background_loop, daemon=True)
    t.start()
    t_loc = threading.Thread(target=_local_telemetry_loop, daemon=True)
    t_loc.start()

    server = http.server.ThreadingHTTPServer((BIND_HOST, BIND_PORT), QuotaBridgeHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
