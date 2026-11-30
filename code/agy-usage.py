#!/usr/bin/env python3
"""Local Gemini Antigravity usage dashboard. Costs are API-price equivalents."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import termios
import time
import tty
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# USD per million tokens (input, cached_read, output), checked 2026-11-30.
# Gemini output rates include thinking tokens.
PRICES: dict[str, tuple[float, float, float]] = {
    "gemini-4-carbon": (2.0, 0.10, 10.0),
    "gemini-4-argon": (2.0, 0.10, 10.0),
    "gemini-4-neon": (3.0, 0.15, 15.0),
    "gemini-4-hydrogen": (1.5, 0.075, 7.5),
    "gemini-3.8-flash": (0.75, 0.075, 3.75),
    "gemini-3.6-flash": (0.75, 0.075, 3.75),
    "gemini-3.5-flash": (1.5, 0.15, 9.0),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.5),
    "gemini-3.1-pro": (2.0, 0.20, 12.0),
    "gemini-3.1-pro-preview": (2.0, 0.20, 12.0),
    "gemini-3.1-flash-lite": (0.25, 0.025, 1.5),
    "gemini-3-flash": (0.50, 0.05, 3.0),
    "gemini-3-flash-preview": (0.50, 0.05, 3.0),
    "gemini-2.5-pro": (1.25, 0.125, 10.0),
    "gemini-2.5-flash": (0.30, 0.03, 2.5),
    "gemini-2.5-flash-lite": (0.10, 0.01, 0.40),
    "claude-sonnet-4-6": (3.0, 0.30, 15.0),
    "claude-opus-4-6": (5.0, 0.50, 25.0),
    "gpt-oss-120b": (0.15, 0.075, 0.60),
}

EFFORT_SUFFIXES = (
    "-xhigh",
    "-high",
    "-medium",
    "-low",
    "-thinking",
    "-tiered",
    "-sonar",
)
LONG_CONTEXT_PRO = {"gemini-3.1-pro", "gemini-3.1-pro-preview", "gemini-2.5-pro"}
SUBDIRS = ("antigravity-acp", "antigravity-cli", "antigravity")

PROD_CCPA_URL = "https://cloudcode-pa.googleapis.com"
DAILY_CCPA_URL = "https://daily-cloudcode-pa.googleapis.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _default_user_agent() -> str:
    os_type = platform.system().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    return (
        f"antigravity/acp/1.5.20 (aidev_client; os_type={os_type}; "
        f"arch={arch}; host_path=unknown/unknown; proxy_client=antigravity/sdk)"
    )


USER_AGENT = _default_user_agent()


def normalize_model(model: str) -> str:
    """Strip effort/routing suffixes to match base pricing keys."""
    name = model.strip().lower()
    if name in PRICES:
        return name
    changed = True
    while changed:
        changed = False
        for suffix in EFFORT_SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                changed = True
                if name in PRICES:
                    return name
    return name


def parse_iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def format_duration(target: datetime, now: float | None = None) -> str:
    remaining = max(
        0, int(target.timestamp() - (now if now is not None else time.time()))
    )
    hours, rem = divmod(remaining, 3600)
    mins = rem // 60
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d {hours}h"
    return f"{hours}h {mins:02d}m"


class QuotaClient:
    """Fetches live Antigravity quota limits using existing OAuth credentials."""

    def __init__(self, gemini_home: Path, timeout: float = 15.0) -> None:
        self.gemini_home = gemini_home.expanduser().resolve()
        self.timeout = timeout
        self._access_token: str | None = None
        self._token_expiry: float = 0.0
        self._project_id: str | None = None
        self._endpoint_url: str | None = None
        self._tier_name: str = ""

    def _load_credentials(self) -> dict:
        token_path = self.gemini_home / "antigravity-acp" / "acp_token.json"
        if token_path.is_file():
            try:
                data = json.loads(token_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("refresh_token"):
                    return data
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"could not read {token_path}: {exc}") from exc

        if shutil.which("secret-tool"):
            for account in ("antigravity-acp", "antigravity"):
                try:
                    out = subprocess.check_output(
                        [
                            "secret-tool",
                            "lookup",
                            "service",
                            "gemini",
                            "account",
                            account,
                        ],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=3,
                    )
                except (OSError, subprocess.SubprocessError):
                    continue
                if out.strip():
                    try:
                        data = json.loads(out)
                        if isinstance(data, dict) and data.get("refresh_token"):
                            return data
                    except ValueError:
                        continue

        raise RuntimeError(
            f"Antigravity OAuth credentials not found under {self.gemini_home}; "
            "sign in via agy or Antigravity ACP first"
        )

    def _ensure_access_token(self, creds: dict) -> str:
        now = time.monotonic()
        if self._access_token and now < self._token_expiry - 60:
            return self._access_token

        client_id = creds.get("client_id")
        client_secret = creds.get("client_secret")
        refresh_token = creds.get("refresh_token")
        token_uri = creds.get("token_uri") or TOKEN_URL
        if not (client_id and client_secret and refresh_token):
            raise RuntimeError("incomplete Antigravity OAuth credentials")

        body = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(2):
            req = urllib.request.Request(token_uri, data=body, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last_exc = exc
                if attempt == 1:
                    raise RuntimeError(
                        f"OAuth token refresh failed: {last_exc}"
                    ) from last_exc

        token = payload.get("access_token")
        if not token:
            raise RuntimeError("OAuth token response missing access_token")
        self._access_token = str(token)
        self._token_expiry = now + float(payload.get("expires_in") or 3600)
        return self._access_token

    def _call_ccpa(
        self, endpoint_url: str, token: str, method: str, payload: dict
    ) -> dict:
        url = f"{endpoint_url.rstrip('/')}/v1internal:{method}"
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        last_exc: Exception | None = None
        for attempt in range(2):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace").strip()
                if exc.code >= 500 and attempt == 0:
                    last_exc = exc
                    continue
                raise RuntimeError(
                    f"{method} failed (HTTP {exc.code}): {detail[:180]}"
                ) from exc
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last_exc = exc
                if attempt == 0:
                    continue
                raise RuntimeError(f"{method} failed: {last_exc}") from last_exc
        raise RuntimeError(f"{method} failed: {last_exc}")

    def _load_assist(self, base: str, token: str) -> tuple[str, str, str]:
        info = self._call_ccpa(
            base, token, "loadCodeAssist", {"metadata": {"ideType": "ANTIGRAVITY"}}
        )
        paid_tier = info.get("paidTier") or {}
        current_tier = info.get("currentTier") or {}
        endpoint = PROD_CCPA_URL if paid_tier.get("usesGcpTos") else DAILY_CCPA_URL
        project_id = str(info.get("cloudaicompanionProject") or "")
        tier_name = str(paid_tier.get("name") or current_tier.get("name") or "")
        return project_id, endpoint, tier_name

    def _resolve_target(self, creds: dict, token: str) -> tuple[str, str]:
        if self._project_id and self._endpoint_url:
            return self._project_id, self._endpoint_url

        cached_project = creds.get("project_id")
        last_err: Exception | None = None
        for base in (DAILY_CCPA_URL, PROD_CCPA_URL):
            try:
                project_id, endpoint, tier_name = self._load_assist(base, token)
            except RuntimeError as exc:
                last_err = exc
                continue
            self._endpoint_url = endpoint
            self._project_id = project_id or str(
                cached_project or "default-cli-project"
            )
            self._tier_name = tier_name
            return self._project_id, self._endpoint_url

        if cached_project:
            self._project_id = str(cached_project)
            self._endpoint_url = DAILY_CCPA_URL
            return self._project_id, self._endpoint_url
        raise RuntimeError(f"could not query Antigravity account state: {last_err}")

    def _fetch_endpoints(
        self, endpoint_url: str, token: str, project_id: str, with_assist: bool
    ) -> tuple[dict, dict, str | None]:
        with ThreadPoolExecutor(max_workers=2 if with_assist else 1) as pool:
            assist_fut = (
                pool.submit(self._load_assist, endpoint_url, token)
                if with_assist
                else None
            )
            quota_fut = pool.submit(
                self._call_ccpa,
                endpoint_url,
                token,
                "retrieveUserQuotaSummary",
                {"project": project_id},
            )

            if assist_fut is not None:
                try:
                    resolved_proj, resolved_ep, tier_name = assist_fut.result()
                    self._project_id = resolved_proj or project_id
                    self._endpoint_url = resolved_ep
                    self._tier_name = tier_name
                    if resolved_ep != endpoint_url:
                        return self._fetch_endpoints(
                            resolved_ep, token, self._project_id, False
                        )
                except Exception:
                    pass

            quota_res: dict = {}
            quota_err: str | None = None
            try:
                quota_res = quota_fut.result()
            except Exception as exc:
                quota_err = str(exc)

        models_res: dict = {}
        # Only fetch the full model catalog if retrieveUserQuotaSummary failed or
        # omitted the Gemini/3P groups.
        groups = quota_res.get("groups") or []
        has_gemini = any(
            "gemini" in str(g.get("displayName") or "").lower()
            for g in groups
            if isinstance(g, dict)
        )
        has_3p = any(
            "gemini" not in str(g.get("displayName") or "").lower()
            for g in groups
            if isinstance(g, dict)
        )
        if quota_err or not (has_gemini and has_3p):
            try:
                models_res = self._call_ccpa(
                    endpoint_url, token, "fetchAvailableModels", {"project": project_id}
                )
            except Exception as exc:
                if quota_err:
                    raise RuntimeError(quota_err) from exc

        return quota_res, models_res, quota_err

    def fetch(self) -> dict:
        creds = self._load_credentials()
        token = self._ensure_access_token(creds)

        # When project_id is cached in acp_token.json, run loadCodeAssist alongside
        # retrieveUserQuotaSummary to save a full network round-trip.
        if self._project_id and self._endpoint_url:
            quota_res, models_res, quota_err = self._fetch_endpoints(
                self._endpoint_url, token, self._project_id, False
            )
        elif creds.get("project_id"):
            proj = str(creds["project_id"])
            self._project_id = proj
            self._endpoint_url = DAILY_CCPA_URL
            quota_res, models_res, quota_err = self._fetch_endpoints(
                DAILY_CCPA_URL, token, proj, True
            )
        else:
            proj, ep = self._resolve_target(creds, token)
            quota_res, models_res, quota_err = self._fetch_endpoints(
                ep, token, proj, False
            )

        return parse_quota_snapshot(quota_res, models_res, self._tier_name, quota_err)


@dataclass(frozen=True)
class QuotaWindow:
    key: str
    label: str
    used_percent: float
    resets_at: datetime | None
    window_minutes: int | None
    pool: str  # "gemini" or "third_party"


def _used_percent(bucket: dict) -> float | None:
    frac = bucket.get("remainingFraction")
    if frac is None:
        frac = bucket.get("remaining_fraction")
    if frac is None:
        return None
    try:
        return max(0.0, min(100.0, (1.0 - float(frac)) * 100.0))
    except (TypeError, ValueError):
        return None


def parse_quota_snapshot(
    quota_res: dict, models_res: dict, tier_name: str = "", warning: str | None = None
) -> dict:
    """Normalize retrieveUserQuotaSummary + fetchAvailableModels into quota windows."""
    windows: list[QuotaWindow] = []
    has_gemini_5h = False
    has_3p_5h = False
    has_weekly = False

    for group in quota_res.get("groups") or []:
        if not isinstance(group, dict):
            continue
        group_name = str(
            group.get("displayName") or group.get("display_name") or "Models"
        )
        is_gemini = "gemini" in group_name.lower()
        pool = "gemini" if is_gemini else "third_party"
        prefix = "Gemini" if is_gemini else "Claude/GPT"

        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict) or bucket.get("disabled"):
                continue
            used = _used_percent(bucket)
            if used is None:
                continue
            bucket_id = str(bucket.get("bucketId") or "")
            win_kind = str(bucket.get("window") or "").lower()
            b_name = str(bucket.get("displayName") or bucket.get("display_name") or "")
            is_weekly = (
                "weekly" in win_kind
                or "week" in b_name.lower()
                or "weekly" in bucket_id
            )
            is_5h = "5h" in win_kind or "five" in b_name.lower() or "5h" in bucket_id
            win_label = (
                "Weekly" if is_weekly else ("5H" if is_5h else (b_name or "Quota"))
            )
            win_mins = 10080 if is_weekly else (300 if is_5h else None)
            reset = parse_iso_timestamp(
                bucket.get("resetTime") or bucket.get("reset_time")
            )
            key = f"{pool}_{'weekly' if is_weekly else '5h' if is_5h else bucket_id or 'other'}"
            windows.append(
                QuotaWindow(key, f"{prefix} {win_label}", used, reset, win_mins, pool)
            )
            if is_weekly:
                has_weekly = True
            elif is_gemini and is_5h:
                has_gemini_5h = True
            elif not is_gemini and is_5h:
                has_3p_5h = True

    # Fallback: fill missing 5H windows from fetchAvailableModels if groups omitted them.
    models = models_res.get("models") or {}
    gemini_candidates: list[tuple[float, datetime | None]] = []
    third_party_candidates: list[tuple[float, datetime | None]] = []
    for model_id, info in models.items():
        if not isinstance(info, dict) or model_id.startswith("tab_"):
            continue
        qinfo = info.get("quotaInfo")
        if not isinstance(qinfo, dict):
            continue
        used = _used_percent(qinfo)
        if used is None:
            continue
        reset = parse_iso_timestamp(qinfo.get("resetTime"))
        provider = str(info.get("modelProvider") or "")
        if provider == "MODEL_PROVIDER_GOOGLE":
            gemini_candidates.append((used, reset))
        elif provider in ("MODEL_PROVIDER_ANTHROPIC", "MODEL_PROVIDER_OPENAI"):
            third_party_candidates.append((used, reset))

    if not has_gemini_5h and gemini_candidates:
        used, reset = max(gemini_candidates, key=lambda item: item[0])
        windows.insert(
            0, QuotaWindow("gemini_5h", "Gemini 5H", used, reset, 300, "gemini")
        )
    if not has_3p_5h and third_party_candidates:
        used, reset = max(third_party_candidates, key=lambda item: item[0])
        windows.append(
            QuotaWindow(
                "third_party_5h", "Claude/GPT 5H", used, reset, 300, "third_party"
            )
        )

    return {
        "tier": tier_name,
        "windows": windows,
        "has_weekly": has_weekly,
        "warning": warning or "",
        "fetched_at": datetime.now(timezone.utc),
    }


def fetch_rate_limits(gemini_home: Path) -> dict:
    """Query live Antigravity quota limits without scanning local databases."""
    return QuotaClient(gemini_home).fetch()


def print_short_limits(snapshot: dict) -> None:
    windows: list[QuotaWindow] = snapshot.get("windows") or []
    if not windows:
        print("Antigravity limits: unavailable")
        return
    now = time.time()
    for win in windows:
        line = f"{win.label}: {win.used_percent:.0f}% used"
        if win.resets_at is not None:
            line += f" · resets in {format_duration(win.resets_at, now)}"
        print(line)
    if snapshot.get("warning"):
        print(
            f"Note: weekly quota unavailable ({snapshot['warning']})", file=sys.stderr
        )


@dataclass(frozen=True)
class Usage:
    at: datetime
    model: str
    input: int
    cached: int
    output: int
    thoughts: int = 0

    @property
    def cost(self) -> float | None:
        base = normalize_model(self.model)
        rates = PRICES.get(base)
        if rates is None:
            return None
        inp_rate, cache_rate, out_rate = rates
        if base in LONG_CONTEXT_PRO and (self.input + self.cached) > 200_000:
            inp_rate *= 2.0
            cache_rate *= 2.0
            out_rate *= 1.5
        return (
            self.input * inp_rate + self.cached * cache_rate + self.output * out_rate
        ) / 1_000_000


def _read_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _skip_field(buf: bytes | memoryview, pos: int, wire: int) -> int:
    if wire == 0:
        _, pos = _read_varint(buf, pos)
        return pos
    if wire == 1:
        return pos + 8
    if wire == 2:
        length, pos = _read_varint(buf, pos)
        return pos + length
    if wire == 5:
        return pos + 4
    raise ValueError(f"unsupported wire type {wire}")


def _iter_pb(buf: bytes | memoryview):
    pos = 0
    end = len(buf)
    while pos < end:
        tag, pos = _read_varint(buf, pos)
        field = tag >> 3
        wire = tag & 7
        if wire == 2:
            length, pos = _read_varint(buf, pos)
            yield field, wire, buf[pos : pos + length]
            pos += length
        elif wire == 0:
            val, pos = _read_varint(buf, pos)
            yield field, wire, val
        else:
            pos = _skip_field(buf, pos, wire)


def _decode_token_tuple(chunk: bytes | memoryview) -> tuple[int, int, int, int]:
    inp = out = cached = thoughts = 0
    for field, wire, val in _iter_pb(chunk):
        if wire != 0:
            continue
        if field == 2:
            inp = val
        elif field == 3:
            out = val
        elif field == 5:
            cached = val
        elif field == 9:
            thoughts = val
    return inp, cached, out, thoughts


def decode_gen_metadata(blob: bytes) -> Usage | None:
    """Fast minimal protobuf parser for Antigravity gen_metadata blobs."""
    if not blob:
        return None
    view = memoryview(blob)
    try:
        inner = None
        for field, wire, val in _iter_pb(view):
            if field == 1 and wire == 2:
                inner = val
                break
        if inner is None:
            return None

        epoch_s = 0
        base_model = ""
        selected_model = ""
        toks_f4 = (0, 0, 0, 0)
        toks_f17 = (0, 0, 0, 0)

        for field, wire, val in _iter_pb(inner):
            if field == 4 and wire == 2:
                toks_f4 = _decode_token_tuple(val)
            elif field == 9 and wire == 2:
                for sub_f, sub_w, sub_v in _iter_pb(val):
                    if sub_f == 4 and sub_w == 2:
                        for ts_f, ts_w, ts_v in _iter_pb(sub_v):
                            if ts_f == 1 and ts_w == 0:
                                epoch_s = ts_v
                                break
                        break
            elif field == 17 and wire == 2:
                for sub_f, sub_w, sub_v in _iter_pb(val):
                    if sub_f == 2 and sub_w == 2:
                        toks_f17 = _decode_token_tuple(sub_v)
                        break
            elif field == 19 and wire == 2:
                base_model = bytes(val).decode("utf-8", errors="replace")
            elif field == 21 and wire == 2:
                selected_model = bytes(val).decode("utf-8", errors="replace")
    except (IndexError, ValueError):
        return None

    inp, cached, out, thoughts = toks_f17 if any(toks_f17) else toks_f4
    if not (inp or cached or out) or epoch_s <= 0:
        return None
    model = selected_model or base_model or "unknown"
    at = datetime.fromtimestamp(epoch_s, timezone.utc)
    return Usage(
        at=at, model=model, input=inp, cached=cached, output=out, thoughts=thoughts
    )


def read_conversation_db(path: Path) -> list[Usage]:
    records: list[Usage] = []
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
        rows = con.execute("SELECT data FROM gen_metadata ORDER BY idx").fetchall()
    except sqlite3.Error:
        return records
    finally:
        if con is not None:
            con.close()

    for (blob,) in rows:
        if isinstance(blob, (bytes, bytearray, memoryview)):
            usage = decode_gen_metadata(bytes(blob))
            if usage is not None:
                records.append(usage)
    return records


class ConversationStore:
    """Incrementally caches parsed token records from Antigravity SQLite DBs."""

    def __init__(self, gemini_home: Path) -> None:
        self.root = gemini_home.expanduser().resolve()
        self.files: dict[Path, tuple[tuple[int, int, int, int], list[Usage]]] = {}
        self.snapshot: tuple[list[Usage], int] | None = None

    def _db_stamp(self, path: Path) -> tuple[int, int, int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        if st.st_size == 0:
            return None
        wal = Path(f"{path}-wal")
        try:
            wst = wal.stat()
            return (st.st_mtime_ns, st.st_size, wst.st_mtime_ns, wst.st_size)
        except OSError:
            return (st.st_mtime_ns, st.st_size, 0, 0)

    def load(self) -> tuple[list[Usage], int]:
        seen: set[Path] = set()
        changed = self.snapshot is None
        for sub in SUBDIRS:
            conv_dir = self.root / sub / "conversations"
            if not conv_dir.is_dir():
                continue
            for path in conv_dir.glob("*.db"):
                stamp = self._db_stamp(path)
                if stamp is None:
                    continue
                seen.add(path)
                cached = self.files.get(path)
                if cached is None or cached[0] != stamp:
                    self.files[path] = (stamp, read_conversation_db(path))
                    changed = True

        if seen != self.files.keys():
            changed = True
            self.files = {
                path: value for path, value in self.files.items() if path in seen
            }
        if not changed:
            assert self.snapshot is not None
            return self.snapshot

        all_usage: list[Usage] = []
        active_dbs = 0
        for _, records in self.files.values():
            if records:
                active_dbs += 1
                all_usage.extend(records)
        self.snapshot = (all_usage, active_dbs)
        return self.snapshot


def money(value: float) -> str:
    return f"${value:,.4f}" if value < 1 else f"${value:,.2f}"


def compact(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:,.2f}M"
    if value >= 10_000:
        return f"{value / 1_000:,.1f}K"
    return f"{value:,}"


def summary(rows: list[Usage]) -> tuple[float, int, int, int, int, int]:
    total = 0.0
    inp = cached = out = thoughts = unknown = 0
    for row in rows:
        cost = row.cost
        total += cost or 0.0
        inp += row.input
        cached += row.cached
        out += row.output
        thoughts += row.thoughts
        unknown += cost is None
    return total, inp, cached, out, thoughts, unknown


def period_key(at: datetime, kind: str, zone: ZoneInfo) -> date:
    d = at.astimezone(zone).date()
    if kind == "day":
        return d
    if kind == "week":
        return d - timedelta(days=d.weekday())
    return d.replace(day=1)


def calendar_periods(
    rows: list[Usage], kind: str, zone: ZoneInfo
) -> list[tuple[str, tuple]]:
    buckets: dict[date, list] = defaultdict(lambda: [0.0, 0, 0, 0, 0, 0])
    for row in rows:
        b = buckets[period_key(row.at, kind, zone)]
        cost = row.cost
        b[0] += cost or 0.0
        b[1] += row.input
        b[2] += row.cached
        b[3] += row.output
        b[4] += 1
        b[5] += cost is None
    fmt = "%Y-%m" if kind == "month" else "%Y-%m-%d"
    return [(k.strftime(fmt), tuple(buckets[k])) for k in sorted(buckets, reverse=True)]


def model_periods(rows: list[Usage]) -> list[tuple[str, tuple]]:
    buckets: dict[str, list] = defaultdict(lambda: [0.0, 0, 0, 0, 0, 0])
    for row in rows:
        b = buckets[normalize_model(row.model)]
        cost = row.cost
        b[0] += cost or 0.0
        b[1] += row.input
        b[2] += row.cached
        b[3] += row.output
        b[4] += 1
        b[5] += cost is None
    ranked = sorted(
        buckets.items(),
        key=lambda item: (item[1][0], item[1][1] + item[1][3]),
        reverse=True,
    )
    return [(model, tuple(vals)) for model, vals in ranked]


class Style:
    """Minimal ANSI styler that degrades cleanly when NO_COLOR or non-TTY."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self.wrap("1", text)

    def dim(self, text: str) -> str:
        return self.wrap("2", text)

    def cyan(self, text: str) -> str:
        return self.wrap("1;96", text)

    def magenta(self, text: str) -> str:
        return self.wrap("1;95", text)

    def green(self, text: str) -> str:
        return self.wrap("92", text)

    def yellow(self, text: str) -> str:
        return self.wrap("93", text)

    def blue(self, text: str) -> str:
        return self.wrap("94", text)


def visible_len(text: str) -> int:
    return len(ANSI_RE.sub("", text))


def pad_right(text: str, width: int) -> str:
    return text + " " * max(0, width - visible_len(text))


def pad_center(text: str, width: int) -> str:
    vis = visible_len(text)
    if vis >= width:
        return text
    left = (width - vis) // 2
    right = width - vis - left
    return (" " * left) + text + (" " * right)


def progress_bar(percent: float, width: int, sty: Style) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = round(clamped / 100.0 * width)
    return sty.magenta("━" * filled) + sty.dim("─" * (width - filled))


def render_box(
    title: str, lines: list[str], width: int, sty: Style, subtitle: str = ""
) -> list[str]:
    inner = max(12, width - 2)
    title_str = f" {title} " if title else ""
    if len(title_str) > inner - 2:
        title_str = title_str[: inner - 2]
    top_dashes = inner - len(title_str)
    left_d = top_dashes // 2
    right_d = top_dashes - left_d
    top = (
        sty.blue("╭" + "─" * left_d)
        + sty.bold(title_str)
        + sty.blue("─" * right_d + "╮")
    )

    sub_str = f" {subtitle} " if subtitle else ""
    if len(sub_str) > inner - 2:
        sub_str = sub_str[: inner - 2]
    bot_dashes = inner - len(sub_str)
    left_b = bot_dashes // 2
    right_b = bot_dashes - left_b
    bot = (
        sty.blue("╰" + "─" * left_b) + sty.dim(sub_str) + sty.blue("─" * right_b + "╯")
    )

    out = [top]
    for line in lines:
        if visible_len(line) > inner - 2:
            plain = ANSI_RE.sub("", line)
            line = plain[: max(0, inner - 3)] + "…"
        out.append(
            sty.blue("│") + " " + pad_right(line, inner - 2) + " " + sty.blue("│")
        )
    out.append(bot)
    return out


class Dashboard:
    def __init__(self, snapshot: tuple[list[Usage], int], zone: ZoneInfo) -> None:
        self.rows, self.files = snapshot
        self.zone = zone
        self._period_cache: dict[str, list[tuple[str, tuple]]] = {}

    def periods(self, kind: str) -> list[tuple[str, tuple]]:
        if kind not in self._period_cache:
            if kind == "model":
                self._period_cache[kind] = model_periods(self.rows)
            else:
                self._period_cache[kind] = calendar_periods(self.rows, kind, self.zone)
        return self._period_cache[kind]


def _pool_rows(
    rows: list[Usage], pool: str, start: datetime, end: datetime
) -> list[Usage]:
    out = []
    for row in rows:
        if not (start <= row.at <= end):
            continue
        is_3p = row.model.startswith(("claude-", "gpt-"))
        if (pool == "third_party" and is_3p) or (pool == "gemini" and not is_3p):
            out.append(row)
    return out


def build_card(
    title: str,
    pool: str,
    rows: list[Usage],
    windows: list[QuotaWindow],
    zone: ZoneInfo,
    width: int,
    sty: Style,
    quota_status: str,
) -> list[str]:
    inner = max(20, width - 4)
    now = datetime.now(timezone.utc)
    now_ts = now.timestamp()

    primary = next(
        (w for w in windows if w.window_minutes == 300), windows[0] if windows else None
    )

    if primary and primary.resets_at and primary.resets_at.timestamp() > now_ts:
        end = primary.resets_at
        # Include a 60s grace margin for the request that initiated the window.
        start = end - timedelta(minutes=primary.window_minutes or 300, seconds=60)
        note = f"5H window {start.astimezone(zone):%d %b %H:%M} → {end.astimezone(zone):%d %b %H:%M}"
        win_rows = _pool_rows(rows, pool, start, end)
    else:
        start = now - timedelta(hours=5)
        win_rows = _pool_rows(rows, pool, start, now)
        note = "Rolling 5h window (local usage)"

    total, inp, cached, out, thoughts, unknown = summary(win_rows)
    lines = [
        pad_center(sty.cyan(money(total)) + sty.dim("  est. 5h API equiv."), inner),
    ]

    bar_w = min(22, max(10, inner - 26))
    if windows:
        ordered = sorted(windows, key=lambda w: (w.window_minutes or 0, w.label))
        for win in ordered:
            tag = (
                "5H"
                if win.window_minutes == 300
                else ("WK" if win.window_minutes == 10080 else win.label)
            )
            reset_txt = (
                f"reset {format_duration(win.resets_at, now_ts)}"
                if win.resets_at
                else "active"
            )
            row_txt = (
                f"{sty.bold(f'{tag:<2}')} {progress_bar(win.used_percent, bar_w, sty)} "
                f"{win.used_percent:4.0f}% · {reset_txt}"
            )
            lines.append(pad_center(row_txt, inner))
        if not any(w.window_minutes == 10080 for w in ordered) and quota_status:
            lines.append(pad_center(sty.yellow(quota_status), inner))
    else:
        lines.append(
            pad_center(sty.yellow(quota_status or "Live quota unavailable"), inner)
        )

    tok_line = f"In {compact(inp)} · cache {compact(cached)} · out {compact(out)}"
    if thoughts and len(tok_line) + len(f" (think {compact(thoughts)})") <= inner:
        tok_line += f" (think {compact(thoughts)})"
    lines.append(pad_center(sty.dim(tok_line), inner))
    if unknown:
        lines.append(pad_center(sty.yellow(f"{unknown} unpriced response(s)"), inner))
    lines.append(pad_center(sty.dim(note), inner))
    return render_box(title, lines, width, sty)


def build_table(
    periods: list[tuple[str, tuple]],
    kind: str,
    offset: int,
    page_size: int,
    width: int,
    sty: Style,
) -> tuple[list[str], int]:
    inner = max(36, width - 4)
    col_label = {"day": "Day", "week": "Week", "month": "Month", "model": "Model"}[kind]

    w_usd, w_in, w_ca, w_out, w_cnt = 10, 8, 8, 8, 6
    fixed = w_usd + w_in + w_ca + w_out + w_cnt + 10
    w_lbl = max(12, inner - fixed)

    header = (
        f"{pad_right(col_label, w_lbl)}  "
        f"{'USD est.':>{w_usd}}  {'Input':>{w_in}}  {'Cached':>{w_ca}}  "
        f"{'Output':>{w_out}}  {'Turns':>{w_cnt}}"
    )
    lines = [sty.magenta(header)]

    page = periods[offset : offset + page_size]
    if not page:
        lines.append(sty.dim("No local usage recorded"))
    else:
        for idx, (label, (total, inp, cached, out, count, unknown)) in enumerate(page):
            name = label + (" *" if unknown else "")
            if len(name) > w_lbl:
                name = name[: w_lbl - 1] + "…"
            row = (
                f"{name:<{w_lbl}}  "
                f"{money(total):>{w_usd}}  {compact(inp):>{w_in}}  {compact(cached):>{w_ca}}  "
                f"{compact(out):>{w_out}}  {count:>{w_cnt},}"
            )
            lines.append(sty.dim(row) if idx % 2 else row)

    max_offset = max(0, len(periods) - page_size)
    title_kind = "MODELS" if kind == "model" else f"CALENDAR {kind.upper()}S"
    start_row = offset + 1 if periods else 0
    end_row = min(offset + page_size, len(periods))
    title = f"{title_kind} · {start_row}–{end_row} of {len(periods)}"
    subtitle = (
        "Sorted by USD est."
        if kind == "model"
        else "Weeks start Monday · local timezone"
    )
    return render_box(title, lines, width, sty, subtitle=subtitle), max_offset


def build_view(
    data: Dashboard,
    quota: dict | None,
    quota_status: str,
    kind: str,
    offset: int,
    page_size: int,
    width: int,
    sty: Style,
) -> tuple[str, int]:
    width = max(60, width)
    tier = (quota or {}).get("tier") or ""
    header_txt = "ANTIGRAVITY USAGE" + (f" · {tier}" if tier else "")
    header = render_box("", [pad_center(sty.bold(header_txt), width - 4)], width, sty)

    windows: list[QuotaWindow] = (quota or {}).get("windows") or []
    gem_wins = [w for w in windows if w.pool == "gemini"]
    tp_wins = [w for w in windows if w.pool == "third_party"]

    if width >= 100:
        left_w = width // 2
        right_w = width - left_w - 1
        c1 = build_card(
            "GEMINI QUOTA",
            "gemini",
            data.rows,
            gem_wins,
            data.zone,
            left_w,
            sty,
            quota_status,
        )
        c2 = build_card(
            "CLAUDE & GPT QUOTA",
            "third_party",
            data.rows,
            tp_wins,
            data.zone,
            right_w,
            sty,
            quota_status,
        )
        max_h = max(len(c1), len(c2))
        c1.extend([" " * left_w] * (max_h - len(c1)))
        c2.extend([" " * right_w] * (max_h - len(c2)))
        cards_lines = [f"{a} {b}" for a, b in zip(c1, c2)]
    else:
        c1 = build_card(
            "GEMINI QUOTA",
            "gemini",
            data.rows,
            gem_wins,
            data.zone,
            width,
            sty,
            quota_status,
        )
        c2 = build_card(
            "CLAUDE & GPT QUOTA",
            "third_party",
            data.rows,
            tp_wins,
            data.zone,
            width,
            sty,
            quota_status,
        )
        cards_lines = c1 + c2

    periods = data.periods(kind)
    table_lines, max_offset = build_table(periods, kind, offset, page_size, width, sty)

    nav = (
        f"{sty.bold('d/w/m')} calendar  ·  {sty.bold('o')} models  ·  "
        f"{sty.bold('j/k')} scroll  ·  {sty.bold('r')} reload  ·  {sty.bold('q')} quit"
    )
    footer = sty.dim(
        f"{data.files} conversations · {len(data.rows)} responses · {data.zone.key} · API est. (* unpriced)"
    )
    bottom = render_box("", [nav, footer], width, sty)

    all_lines = header + cards_lines + table_lines + bottom
    return "\n".join(all_lines), max_offset


def resolve_timezone(tz_name: str | None) -> ZoneInfo:
    try:
        if tz_name:
            return ZoneInfo(tz_name)
        env_tz = os.environ.get("TZ")
        if env_tz:
            return ZoneInfo(env_tz)
        local = Path("/etc/localtime").resolve().as_posix()
        if "/zoneinfo/" in local:
            return ZoneInfo(local.split("/zoneinfo/", 1)[-1])
    except Exception:
        pass
    return ZoneInfo("UTC")


def _read_key(fd: int) -> str:
    ch = os.read(fd, 1).decode("utf-8", errors="replace")
    if ch != "\x1b":
        return ch.lower()
    # Translate Up/Down arrow escape sequences cleanly without blocking.
    ready, _, _ = select.select([fd], [], [], 0.02)
    if not ready:
        return "esc"
    seq = os.read(fd, 2).decode("utf-8", errors="replace")
    if seq == "[A":
        return "k"
    if seq == "[B":
        return "j"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--short", action="store_true", help="print only live Antigravity quota limits"
    )
    parser.add_argument(
        "--gemini-home",
        type=Path,
        default=Path(os.environ.get("GEMINI_HOME") or (Path.home() / ".gemini")),
        help="path to Gemini home directory (default: ~/.gemini)",
    )
    parser.add_argument(
        "--timezone", help="IANA timezone; defaults to system local timezone"
    )
    parser.add_argument("--refresh", type=float, default=30.0, metavar="SECONDS")
    args = parser.parse_args()

    if args.short:
        try:
            print_short_limits(fetch_rate_limits(args.gemini_home))
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0

    if args.refresh <= 0:
        parser.error("--refresh must be positive")
    if not args.gemini_home.expanduser().is_dir():
        parser.error(f"Gemini home does not exist: {args.gemini_home}")

    zone = resolve_timezone(args.timezone)
    store = ConversationStore(args.gemini_home)
    snapshot = store.load()
    data = Dashboard(snapshot, zone)
    kind, offset = "day", 0
    is_tty = sys.stdin.isatty() and sys.stdout.isatty()
    use_color = is_tty and not os.environ.get("NO_COLOR")
    sty = Style(use_color)

    if not is_tty:
        quota = None
        quota_status = "Live quota unavailable"
        try:
            quota = fetch_rate_limits(args.gemini_home)
            quota_status = quota.get("warning") or ""
        except RuntimeError as exc:
            quota_status = str(exc)
        term = shutil.get_terminal_size((100, 34))
        page_size = max(5, min(14, term.lines - 20))
        view, _ = build_view(
            data, quota, quota_status, kind, offset, page_size, term.columns, sty
        )
        print(view)
        return 0

    quota_client = QuotaClient(args.gemini_home, timeout=15.0)
    quota_state: dict = {
        "snapshot": None,
        "status": "Fetching live quota...",
        "inflight": False,
    }

    wake_read, wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    previous_wakeup = signal.set_wakeup_fd(wake_write)
    previous_winch = signal.signal(signal.SIGWINCH, lambda *_: None)

    def trigger_quota_fetch(pool: ThreadPoolExecutor) -> None:
        if quota_state["inflight"]:
            return
        quota_state["inflight"] = True

        def work() -> None:
            try:
                snap = quota_client.fetch()
                prev = quota_state["snapshot"]
                if prev and prev.get("has_weekly") and not snap.get("has_weekly"):
                    # Keep previous weekly windows if retrieveUserQuotaSummary failed transiently.
                    prev_weekly = [
                        w
                        for w in prev.get("windows") or []
                        if w.window_minutes == 10080
                    ]
                    snap["windows"] = list(snap.get("windows") or []) + prev_weekly
                    snap["has_weekly"] = bool(prev_weekly)
                quota_state["snapshot"] = snap
                quota_state["status"] = (
                    f"Weekly quota stale: {snap['warning']}"
                    if snap.get("warning")
                    else ""
                )
            except Exception as exc:
                quota_state["status"] = f"Quota unavailable: {exc}"
            finally:
                quota_state["inflight"] = False
                try:
                    os.write(wake_write, b"q")
                except OSError:
                    pass

        pool.submit(work)

    stdin_fd = sys.stdin.fileno()
    original_term = termios.tcgetattr(stdin_fd)
    key_map = {"d": "day", "w": "week", "m": "month", "o": "model"}

    try:
        tty.setcbreak(stdin_fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l")
        sys.stdout.flush()

        with ThreadPoolExecutor(max_workers=1) as bg_pool:
            trigger_quota_fetch(bg_pool)
            next_refresh = time.monotonic() + args.refresh
            dirty = True
            max_offset = 0

            while True:
                if dirty:
                    term = shutil.get_terminal_size((100, 34))
                    card_rows = 9 if term.columns >= 100 else 18
                    page_size = max(3, min(16, term.lines - (card_rows + 11)))
                    offset = min(offset, max(0, len(data.periods(kind)) - page_size))
                    view, max_offset = build_view(
                        data,
                        quota_state["snapshot"],
                        quota_state["status"],
                        kind,
                        offset,
                        page_size,
                        term.columns,
                        sty,
                    )
                    sys.stdout.write("\x1b[H\x1b[2J" + view)
                    sys.stdout.flush()
                    dirty = False

                wait = max(0.0, next_refresh - time.monotonic())
                ready, _, _ = select.select([stdin_fd, wake_read], [], [], wait)

                if wake_read in ready:
                    try:
                        os.read(wake_read, 4096)
                    except BlockingIOError:
                        pass
                    dirty = True

                if stdin_fd in ready:
                    key = _read_key(stdin_fd)
                    if key == "q":
                        break
                    if key in key_map:
                        new_kind = key_map[key]
                        if new_kind != kind:
                            kind, offset = new_kind, 0
                            dirty = True
                    elif key == "j" and offset < max_offset:
                        offset += 1
                        dirty = True
                    elif key == "k" and offset > 0:
                        offset -= 1
                        dirty = True
                    elif key == "r":
                        new_snapshot = store.load()
                        if new_snapshot is not snapshot:
                            snapshot = new_snapshot
                            data = Dashboard(snapshot, zone)
                        if quota_state["snapshot"] is None:
                            quota_state["status"] = "Refreshing live quota..."
                        trigger_quota_fetch(bg_pool)
                        next_refresh = time.monotonic() + args.refresh
                        dirty = True

                if time.monotonic() >= next_refresh:
                    new_snapshot = store.load()
                    if new_snapshot is not snapshot:
                        snapshot = new_snapshot
                        data = Dashboard(snapshot, zone)
                    trigger_quota_fetch(bg_pool)
                    next_refresh = time.monotonic() + args.refresh
                    dirty = True
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        signal.signal(signal.SIGWINCH, previous_winch)
        signal.set_wakeup_fd(previous_wakeup)
        os.close(wake_read)
        os.close(wake_write)
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, original_term)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
