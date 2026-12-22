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
BIND_HOST = os.environ.get("T3_QUOTA_BIND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("T3_QUOTA_BIND_PORT", "18793"))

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


class QuotaBridgeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # Quiet logging

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send_json(200, {"ok": True})
            return
        if path == "/refresh":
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


def _read_muse_api_key() -> str:
    env_p = HOME / ".config" / "dsh" / "muse-glimmer.env"
    if not env_p.exists():
        return ""
    try:
        for ln in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.startswith("MUSE_GLIMMER_API_KEY="):
                return ln.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


_latest_local_telemetry: dict[str, Any] = {"ok": False, "updatedAt": 0, "active": None}
_last_local_raw: bytes = b""


def _parse_iso_ts(s: Any) -> float | None:
    if not s or not isinstance(s, str):
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _short_model_label(model_id: str | None, provider: str | None) -> str:
    m = (model_id or "").strip()
    if not m:
        return (provider or "model").strip()
    if "/" in m:
        m = m.split("/")[-1]
    low = m.lower()
    if "muse-glimmer" in low:
        return "Muse 1.5"
    if "qwen4" in low and "strata" in low:
        return "Qwen4 Strata"
    if "qwen4" in low:
        return "Qwen4"
    return m


def _guess_ctx_max(model_id: str | None) -> int:
    low = (model_id or "").lower()
    if "muse-glimmer" in low:
        return 131072
    if "qwen4" in low and "strata" in low:
        return 262400
    if "qwen4" in low:
        return 65536
    if "gemini" in low:
        return 1048576
    if "claude" in low:
        return 200000
    if "gpt-6" in low or "gpt-5" in low or "codex" in low:
        return 258400
    return 131072


def _match_local_id(model_id: str | None, provider: str | None) -> str | None:
    low = ((model_id or "") + " " + (provider or "")).lower()
    if "muse-glimmer" in low or "muse_glimmer" in low:
        return "muse"
    if "qwen4" in low and ("strata" in low or "gsqrco" in low):
        return "qwen4_strata"
    if "qwen4-local" in low or "qwen4-35b-a3b" in low:
        return "qwen4_llama"
    return None


def _collect_t3_threads_telemetry(local_active: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    db_path = T3_HOME / "userdata" / "statev2.sqlite"
    if not db_path.exists():
        return {}
    threads: dict[str, dict[str, Any]] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        cur = conn.cursor()
        # Latest run per recent thread (last 30 threads)
        runs = cur.execute("""
            SELECT r.thread_id, r.provider_instance_id, r.status, r.requested_at, r.completed_at, r.payload_json
            FROM orchestration_v2_projection_runs r
            INNER JOIN (
                SELECT thread_id, MAX(ordinal) AS max_ord
                FROM orchestration_v2_projection_runs
                GROUP BY thread_id
            ) m ON r.thread_id = m.thread_id AND r.ordinal = m.max_ord
            ORDER BY r.requested_at DESC
            LIMIT 30
        """).fetchall()

        for tid, inst, rstatus, req_at, comp_at, rjson in runs:
            rp = json.loads(rjson) if rjson else {}
            ms = rp.get("modelSelection") or {}
            model_id = ms.get("model") or ""

            # Fetch latest 2 turns for this thread (running turn may not have turnTokenUsage yet)
            trows = cur.execute("""
                SELECT provider_turn_id, status, started_at, completed_at, payload_json
                FROM orchestration_v2_projection_provider_turns
                WHERE thread_id = ?
                ORDER BY ordinal DESC
                LIMIT 3
            """, (tid,)).fetchall()
            turn_count_row = cur.execute(
                "SELECT COUNT(*) FROM orchestration_v2_projection_provider_turns WHERE thread_id = ?",
                (tid,),
            ).fetchone()
            turn_count = int(turn_count_row[0]) if turn_count_row else len(trows)

            ctx_used = None
            ctx_max = None
            total_tok = None
            in_tok = None
            cached_tok = None
            out_tok = None
            dec_tps = None
            is_live = (rstatus == "running")

            for ptid, tstatus, tstart, tend, tjson in trows:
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
                        step_row = cur.execute(
                            "SELECT COUNT(*) FROM orchestration_v2_projection_turn_items WHERE provider_turn_id = ? AND type IN ('assistant_message','command_execution','mcp_tool_call','tool_call','file_change')",
                            (ptid,),
                        ).fetchone()
                        n_steps = max(1, int(step_row[0]) if step_row else 1)
                        ctx_used = int(round(int(ttu.get("inputTokens") or 0) / n_steps))
                if in_tok is None and isinstance(ttu, dict) and ttu.get("inputTokens") is not None:
                    in_tok = int(ttu["inputTokens"])
                    cached_tok = int(ttu.get("cachedInputTokens") or 0)
                if dec_tps is None:
                    # Compute output tok/s from turn with outputTokens + timestamps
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
                ctx_max = _guess_ctx_max(model_id)
            local_id = _match_local_id(model_id, inst)
            prefill_tps = None
            phase = "running" if is_live else "idle"
            label = _short_model_label(model_id, inst)
            panel_url = None

            # Overlay exact live Windows local telemetry if this thread uses the active local model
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
                # Estimate DSH-style 3-way breakdown (System prompt / Tool definitions / Messages)
                base_sys = 1800 if local_id else 3200
                base_tools = 6500 if local_id else 14800
                sys_tok = min(base_sys, int(ctx_used * 0.15))
                rem = max(0, ctx_used - sys_tok)
                tool_tok = min(base_tools, int(rem * 0.35))
                msg_tok = max(0, ctx_used - sys_tok - tool_tok)
                ctx_breakdown = {"system": sys_tok, "tools": tool_tok, "messages": msg_tok}

            threads[tid] = {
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
        conn.close()
    except Exception:
        pass
    return threads


def _collect_local_telemetry_once() -> dict[str, Any]:
    global _latest_local_telemetry, _last_local_raw
    now_ms = int(time.time() * 1000)
    panel_url = os.environ.get("T3_LOCAL_PANEL_URL", "http://127.0.0.1:18097/api/status")
    muse_slots_url = os.environ.get("T3_MUSE_SLOTS_URL", "http://127.0.0.1:18096/slots")
    out: dict[str, Any] = {"ok": False, "updatedAt": now_ms, "active": None, "threads": {}}
    try:
        req = urllib.request.Request(panel_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=1.8) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="ignore"))
        out["ok"] = True
        models = d.get("models") or {}
        active_mid = None
        active_m = None
        for mid in ("muse", "qwen4_strata", "qwen4_llama"):
            m = models.get(mid)
            if isinstance(m, dict) and m.get("state") in ("running", "starting"):
                active_mid = mid
                active_m = m
                break
        if active_mid and active_m:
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
            last_h = None
            for e in hist:
                if e.get("model") == active_mid:
                    last_h = e
                    break
            if not last_h and hist:
                last_h = hist[0]

            if not is_live and last_h:
                dec = last_h.get("predicted_tok_s")
                pre = last_h.get("prompt_tok_s")

            ctx_max = int(active_m.get("context") or 0)
            ctx_used = None
            if active_mid == "muse" and active_m.get("running"):
                try:
                    key = _read_muse_api_key()
                    hdrs = {"Accept": "application/json"}
                    if key:
                        hdrs["Authorization"] = f"Bearer {key}"
                    sreq = urllib.request.Request(muse_slots_url, headers=hdrs)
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
            vram_total_mib = res.get("vram_total_mib") or 16304
            mode = active_m.get("active_mode")
            label_map = {
                "muse": "Muse 1.5" + (" (画像)" if mode == "vision" else (" (無検閲)" if mode == "uncensored" else "")),
                "qwen4_strata": "Qwen4 Strata",
                "qwen4_llama": "Qwen4 llama.cpp",
            }
            out["active"] = {
                "id": active_mid,
                "label": label_map.get(active_mid, active_mid),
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
                "vram_total_gb": round(float(vram_total_mib) / 1024.0, 1),
                "panel_url": os.environ.get("T3_LOCAL_PANEL_WEB_URL", "http://127.0.0.1:18097/"),
            }
    except Exception:
        pass

    out["threads"] = _collect_t3_threads_telemetry(out["active"])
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
        time.sleep(2.0)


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
