"""Stdlib-only read-only client for the live ChatWithCongress Public Agent API v1.

Connects `chatwith-government` to `https://chatwithcongress.com/api/v1/*` with:
  - Free tier out of the box (zero API key and zero AI subscription required):
    public search, entity dossiers, and 1-hop `/api/v1/graph/neighborhood` (`depth=1`).
  - Optional API key tier (`CHATWITH_API_KEY` or local owner-only session config):
    sends `Authorization: Bearer <key>` over HTTPS ONLY, letting the upstream
    server enforce your tier's hop depth (up to 3 hops) and rate limits.
    The raw key is NEVER logged, echoed in responses, placed in query strings,
    transmitted over plain HTTP, or written to SHA-256 receipts.
  - Strict network & SSRF guard:
      * Remote URLs must use HTTPS with no embedded credentials.
      * Rejects non-global IP addresses (`not ip.is_global`, including loopback,
        RFC 1918 private ranges, RFC 6598 shared CGNAT space, link-local,
        unspecified, reserved, and multicast) on BOTH literal IPs AND DNS-resolved
        addresses via `socket.getaddrinfo()`.
      * Cross-origin redirects and non-HTTPS redirects strip `Authorization` and
        re-run full URL + DNS global-IP validation.
  - Owner-only local key storage:
      * On POSIX, created atomically with `os.open(..., 0o600)` before writing.
      * On Windows, locked to the current user via `icacls /inheritance:r /grant:r <user>:(R,W)`
        before writing secret bytes. If tightening fails, the file is deleted and an
        explicit error advises setting `CHATWITH_API_KEY` in the environment instead.
  - Full offline independence: network errors return structured `unavailable`
    responses and NEVER fabricate records or coerce missing values to 0.
"""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
import secrets
import socket
import stat
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_LIVE_API_BASE = "https://chatwithcongress.com"
SIGNUP_URL = "https://chatwithcongress.com/developers"
LABS_PORTAL_URL = "https://chatwithlabs.com/portal"
UPGRADE_CALLOUT = (
    "Need deeper 2–3 hop graphs or higher limits? Connect a ChatWith API key "
    "(free or paid) at chatwithcongress.com/developers"
)
KEY_CONFIGURED_NOTE = (
    "API key configured — server enforces your tier's hop depth (up to 3 hops) and rate limits."
)
FREE_TIER_NOTE = "Free tier active — instant public search and 1-hop graphs with zero key."
USER_AGENT = "ChatWithGovernment/0.5 (+https://chatwithcongress.com/developers)"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GRAPHABLE_KINDS = frozenset({"member", "bill", "pac", "lobbying", "committee"})
_LOCAL_CONFIG_FILENAME = "api_session.json"
_CGNAT_NET = ipaddress.IPv4Network((0x64400000, 10))  # RFC 6598 shared address space
_PAID_TIER_HEADER_VALUES = frozenset(
    {"pro", "paid", "enterprise", "api_pro", "api_enterprise", "verified", "team", "standard", "plus"}
)
_FREE_TIER_HEADER_VALUES = frozenset({"free", "public", "anonymous", "none"})


def _is_windows_platform() -> bool:
    """Return True on Windows hosts (extracted for cross-platform tests without patching os.name)."""
    return os.name == "nt"


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def _response_explicitly_downgrades_entitlement(headers: Any, payload: Any) -> bool:
    """Return True if a 200 response explicitly reports free-only, clamped depth=1, or unverified entitlement."""
    if headers is not None and hasattr(headers, "get"):
        tier_hdr = str(
            headers.get("X-ChatWith-Tier")
            or headers.get("X-ChatWith-Entitlement")
            or ""
        ).strip().lower()
        max_depth_hdr = _parse_int(headers.get("X-ChatWith-Max-Depth"))
        if tier_hdr in _FREE_TIER_HEADER_VALUES or (max_depth_hdr is not None and max_depth_hdr <= 1):
            return True

    containers: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        containers.append(payload)
    inner = _unwrap_data(payload)
    if isinstance(inner, dict) and inner is not payload:
        containers.append(inner)

    for container in containers:
        if container.get("entitlement_verified") is False:
            return True
        ent = container.get("entitlement")
        if isinstance(ent, dict):
            if ent.get("verified") is False or ent.get("entitlement_verified") is False:
                return True
            ent_tier = str(ent.get("tier") or "").strip().lower()
            if ent_tier in _FREE_TIER_HEADER_VALUES:
                return True
            ent_max = _parse_int(ent.get("max_depth"))
            if ent_max is not None and ent_max <= 1:
                return True
        meta = container.get("meta")
        if isinstance(meta, dict):
            if meta.get("entitlement_verified") is False:
                return True
            meta_ent = meta.get("entitlement")
            if isinstance(meta_ent, dict) and (
                meta_ent.get("verified") is False or meta_ent.get("entitlement_verified") is False
            ):
                return True
            meta_tier = str(meta.get("tier") or "").strip().lower()
            if meta_tier in _FREE_TIER_HEADER_VALUES:
                return True
        stats = container.get("stats")
        if isinstance(stats, dict):
            if stats.get("entitlement_verified") is False or stats.get("depth_clamped") is True:
                return True
            stats_max_depth = _parse_int(stats.get("max_depth"))
            if stats_max_depth is not None and stats_max_depth <= 1:
                return True
            stats_tier = str(stats.get("tier") or "").strip().lower()
            if stats_tier in _FREE_TIER_HEADER_VALUES:
                return True
        tier = str(container.get("tier") or "").strip().lower()
        if tier in _FREE_TIER_HEADER_VALUES:
            return True
    return False


def _response_confirms_paid_entitlement(
    path: str,
    params: dict[str, Any] | None,
    headers: Any,
    payload: Any,
) -> bool:
    """Return True ONLY when server confirms paid/multi-hop entitlement via header or depth>=2 payload."""
    if _response_explicitly_downgrades_entitlement(headers, payload):
        return False

    if headers is not None and hasattr(headers, "get"):
        tier_hdr = str(
            headers.get("X-ChatWith-Tier")
            or headers.get("X-ChatWith-Entitlement")
            or ""
        ).strip().lower()
        max_depth_hdr = _parse_int(headers.get("X-ChatWith-Max-Depth"))
        if tier_hdr in _PAID_TIER_HEADER_VALUES or (max_depth_hdr is not None and max_depth_hdr >= 2):
            return True

    requested_depth = _parse_int((params or {}).get("depth")) or 1
    if path != "/api/v1/graph/neighborhood" or requested_depth < 2:
        return False

    inner = _unwrap_data(payload)
    if not isinstance(inner, dict):
        return False
    stats = inner.get("stats") if isinstance(inner.get("stats"), dict) else {}
    inner_tier = str(inner.get("tier") or stats.get("tier") or "").strip().lower()
    if inner_tier in _PAID_TIER_HEADER_VALUES or inner.get("entitlement_verified") is True:
        return True
    depth_completed = _parse_int(stats.get("depth_completed") or stats.get("depth"))
    if depth_completed is not None and depth_completed >= 2:
        return True
    stats_max_depth = _parse_int(stats.get("max_depth"))
    if stats_max_depth is not None and stats_max_depth >= 2:
        return True
    for edge in inner.get("edges") or []:
        if isinstance(edge, dict) and (_parse_int(edge.get("hop")) or 1) >= 2:
            return True
    return False


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_api_key(raw: str | None) -> str:
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in ("\r", "\n", "\0")):
        raise ValueError("API key contains invalid control characters")
    if len(cleaned) > 512:
        raise ValueError("API key exceeds maximum supported length")
    return cleaned


def _is_public_global_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True strictly for globally routable public IPs (rejecting loopback, private, CGNAT, link-local, etc.)."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return False
    if not ip_obj.is_global:
        return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    ):
        return False
    return True


def _is_loopback_host(host: str) -> bool:
    low = host.lower().strip("[]")
    if low in _LOOPBACK_HOSTS:
        return True
    try:
        ip_obj = ipaddress.ip_address(low)
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return ip_obj.is_loopback


def _resolve_and_verify_global_ips(host: str, port: int) -> None:
    """Resolve DNS hostname via socket.getaddrinfo() and reject any non-global IP address."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve remote API host {host!r}: {exc}") from exc
    if not infos:
        raise ValueError(f"Remote API host {host!r} resolved to no addresses")
    for _family, _type, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(f"Unparseable resolved IP for {host!r}") from exc
        if not _is_public_global_ip(ip_obj):
            raise ValueError(
                f"Refusing connection to {host!r}: hostname resolved to non-global IP address"
            )


def _current_windows_principal() -> str:
    user = getpass.getuser()
    domain = os.environ.get("USERDOMAIN", "").strip()
    return f"{domain}\\{user}" if domain else user


def load_local_api_key(data_dir: Path | None) -> str:
    """Read optional local-only session API key stored outside git in `data_dir`."""
    if data_dir is None:
        return ""
    path = Path(data_dir) / _LOCAL_CONFIG_FILENAME
    if not path.is_file():
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    try:
        return _clean_api_key(payload.get("api_key"))
    except ValueError:
        return ""


def save_local_api_key(data_dir: Path, api_key: str) -> None:
    """Persist or clear an optional local-only session API key with strict owner-only permissions.

    Raises PermissionError if owner-only permissions cannot be enforced before writing secret bytes.
    """
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / _LOCAL_CONFIG_FILENAME
    cleaned = _clean_api_key(api_key)
    if not cleaned:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return

    payload_bytes = (
        json.dumps({"api_key": cleaned, "updated_at": _utc_now()}, indent=2) + "\n"
    ).encode("utf-8")
    tmp = root / f".{_LOCAL_CONFIG_FILENAME}.{os.getpid()}.{secrets.token_hex(6)}.tmp"

    try:
        if _is_windows_platform():
            # Create empty file FIRST, lock ACL to current user ONLY, then write secret bytes.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            principal = _current_windows_principal()
            res = subprocess.run(
                ["icacls", str(tmp), "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                raise PermissionError(
                    "Could not restrict local API key file permissions to your Windows user account. "
                    "Set the CHATWITH_API_KEY environment variable instead."
                )
            with open(tmp, "wb") as fh:
                fh.write(payload_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        else:
            # Create with mode 0600 atomically before writing any bytes; verify resulting mode.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if mode != 0o600:
                    os.fchmod(fd, 0o600)
                    mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if mode != 0o600:
                    raise PermissionError(
                        "Could not restrict local API key file permissions to owner-only (0600). "
                        "Set the CHATWITH_API_KEY environment variable instead."
                    )
                with os.fdopen(fd, "wb") as fh:
                    fd = -1
                    fh.write(payload_bytes)
                    fh.flush()
                    os.fsync(fh.fileno())
            finally:
                if fd >= 0:
                    os.close(fd)
            os.replace(tmp, path)
    except Exception as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        if isinstance(exc, PermissionError):
            raise
        raise PermissionError(
            "Could not safely store local API key with owner-only permissions. "
            "Set the CHATWITH_API_KEY environment variable instead."
        ) from exc


def validate_api_base_url(
    base_url: str,
    *,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate API base URL: HTTPS + globally routable public IP only (loopback requires explicit test opt-in)."""
    cleaned = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if not cleaned or not parsed.hostname:
        raise ValueError(f"Invalid API base URL: {base_url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("API base URL must not contain embedded credentials")
    host = parsed.hostname.lower()

    if _is_loopback_host(host):
        if allow_loopback and parsed.scheme in ("http", "https"):
            return cleaned
        raise ValueError(
            f"Refusing loopback API base URL without explicit test opt-in (got {base_url!r})"
        )

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if not _is_public_global_ip(ip_obj):
            raise ValueError(f"Refusing non-global IP address for remote API URL: {base_url!r}")
        if parsed.scheme == "https":
            return cleaned
        raise ValueError(f"Remote API base URL must use HTTPS (got {base_url!r})")

    if parsed.scheme != "https":
        raise ValueError(f"Remote API base URL must use HTTPS (got {base_url!r})")

    if resolve_dns:
        port = parsed.port or 443
        _resolve_and_verify_global_ips(host, port)

    return cleaned


def _origin_key(url: str) -> tuple[str, str, int]:
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    port = p.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate redirect targets (including DNS global-IP checks) and strip Authorization across origins or non-HTTPS."""

    def __init__(self, *, allow_loopback: bool = False) -> None:
        super().__init__()
        self._allow_loopback = bool(allow_loopback)
        self.auth_stripped = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target_host = (urllib.parse.urlsplit(newurl).hostname or "").lower()
        check_dns = not (self._allow_loopback and _is_loopback_host(target_host))
        validate_api_base_url(
            newurl,
            allow_loopback=self._allow_loopback,
            resolve_dns=check_dns,
        )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_scheme = (urllib.parse.urlsplit(newurl).scheme or "").lower()
            if _origin_key(req.full_url) != _origin_key(newurl) or new_scheme != "https":
                new_req.remove_header("Authorization")
                if hasattr(new_req, "unredirected_hdrs"):
                    new_req.unredirected_hdrs.pop("Authorization", None)
                self.auth_stripped = True
            elif not new_req.has_header("Authorization"):
                self.auth_stripped = True
        return new_req


def _unwrap_data(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    inner = payload.get("data")
    return inner if isinstance(inner, dict) else payload


class LiveCongressApiClient:
    """Read-only HTTP client for `/api/v1/*` on chatwithcongress.com."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        data_dir: Path | None = None,
        timeout_seconds: float = 12.0,
        offline: bool | None = None,
        allow_loopback: bool = False,
        allow_insecure_http_auth: bool = False,
    ) -> None:
        raw_base = base_url or os.environ.get("CHATWITH_API_BASE_URL") or DEFAULT_LIVE_API_BASE
        self._allow_loopback = bool(allow_loopback)
        self._allow_insecure_http_auth = bool(allow_insecure_http_auth)
        self.base_url = validate_api_base_url(raw_base, allow_loopback=self._allow_loopback)
        self.timeout_seconds = float(timeout_seconds)
        if offline is None:
            self.offline = os.environ.get("CHATWITH_API_OFFLINE", "").strip().lower() in ("1", "true", "yes")
        else:
            self.offline = bool(offline)
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._entitlement_verified = False

        if api_key is not None:
            cleaned = _clean_api_key(api_key)
            self._api_key = cleaned
            self._key_source = "explicit" if cleaned else "none"
        else:
            env_key = _clean_api_key(os.environ.get("CHATWITH_API_KEY"))
            if env_key:
                self._api_key = env_key
                self._key_source = "env"
            else:
                local_key = load_local_api_key(self._data_dir)
                self._api_key = local_key
                self._key_source = "local_config" if local_key else "none"

    def __repr__(self) -> str:
        return (
            f"LiveCongressApiClient(base_url={self.base_url!r}, "
            f"mode={self.tier_mode!r}, offline={self.offline!r})"
        )

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    @property
    def tier_mode(self) -> str:
        return "api_key_configured" if self._api_key else "free"

    @property
    def max_default_depth(self) -> int:
        return 3 if self._api_key else 1

    @property
    def key_source(self) -> str:
        return self._key_source

    def configure_api_key(self, api_key: str | None, *, persist: bool = False) -> dict[str, Any]:
        """Update the in-process (and optionally local-disk owner-only) API key without echoing it."""
        cleaned = _clean_api_key(api_key)
        if persist and self._data_dir is not None:
            save_local_api_key(self._data_dir, cleaned)
            self._api_key = cleaned
            self._key_source = "local_config" if cleaned else "none"
        else:
            self._api_key = cleaned
            self._key_source = "local_session" if cleaned else "none"
        self._entitlement_verified = False
        return self.tier_info()

    def tier_info(self) -> dict[str, Any]:
        """Return honest, sanitized API tier metadata — NEVER exposes the raw API key."""
        return {
            "mode": self.tier_mode,
            "base_url": self.base_url,
            "max_default_depth": self.max_default_depth,
            "entitlement_verified": bool(self._entitlement_verified and self.has_api_key),
            "status_note": KEY_CONFIGURED_NOTE if self.has_api_key else FREE_TIER_NOTE,
            "signup_url": SIGNUP_URL,
            "labs_portal_url": LABS_PORTAL_URL,
            "key_configured": self.has_api_key,
            "key_source": self._key_source,
            "offline": self.offline,
        }

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        checked_at = _utc_now()
        query = ""
        if params:
            clean_params = {k: str(v) for k, v in params.items() if v is not None and str(v) != ""}
            if clean_params:
                query = "?" + urllib.parse.urlencode(clean_params)
        url = f"{self.base_url}{path}{query}"

        if self.offline:
            return {
                "status": "offline",
                "http_status": None,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": "Offline mode enabled; live API request skipped.",
                "upgrade_required": False,
            }

        parsed = urllib.parse.urlsplit(url)
        target_host = (parsed.hostname or "").lower()
        check_dns = not (self._allow_loopback and _is_loopback_host(target_host))
        try:
            validate_api_base_url(
                url,
                allow_loopback=self._allow_loopback,
                resolve_dns=check_dns,
            )
        except ValueError as exc:
            return {
                "status": "unavailable",
                "http_status": None,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": str(exc),
                "upgrade_required": False,
            }

        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        auth_sent = False
        if self._api_key:
            if parsed.scheme != "https" and not self._allow_insecure_http_auth:
                return {
                    "status": "insecure_transport",
                    "http_status": None,
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": None,
                    "error": "Refusing to transmit API key over non-HTTPS transport. Use an https:// API base URL.",
                    "upgrade_required": False,
                }
            headers["Authorization"] = f"Bearer {self._api_key}"
            auth_sent = True

        req = urllib.request.Request(url, headers=headers, method="GET")
        redirect_handler = _SafeRedirectHandler(allow_loopback=self._allow_loopback)
        opener = urllib.request.build_opener(redirect_handler)
        try:
            with opener.open(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read()
                payload = json.loads(raw.decode("utf-8"))
                final_hop_authorized = auth_sent and not redirect_handler.auth_stripped
                if final_hop_authorized:
                    if _response_confirms_paid_entitlement(path, params, resp.headers, payload):
                        self._entitlement_verified = True
                    elif _response_explicitly_downgrades_entitlement(resp.headers, payload):
                        self._entitlement_verified = False
                return {
                    "status": "ok",
                    "http_status": getattr(resp, "status", 200),
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": payload,
                    "error": None,
                    "upgrade_required": False,
                }
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            try:
                exc.close()
            except OSError:
                pass
            if code in (401, 402, 403, 429):
                if auth_sent and code in (401, 402, 403):
                    self._entitlement_verified = False
                status = "rate_limited" if code == 429 else ("upgrade_required" if code == 402 else "auth_error")
                return {
                    "status": status,
                    "http_status": code,
                    "checked_at": checked_at,
                    "request_url": url,
                    "data": None,
                    "error": UPGRADE_CALLOUT,
                    "upstream_status": code,
                    "upgrade_required": True,
                    "signup_url": SIGNUP_URL,
                    "labs_portal_url": LABS_PORTAL_URL,
                }
            return {
                "status": "not_found" if code == 404 else "unavailable",
                "http_status": code,
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": f"HTTP {code}",
                "upgrade_required": False,
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            err_text = str(exc)
            if self._api_key and self._api_key in err_text:
                err_text = err_text.replace(self._api_key, "[REDACTED]")
            return {
                "status": "unavailable",
                "http_status": getattr(exc, "code", None),
                "checked_at": checked_at,
                "request_url": url,
                "data": None,
                "error": err_text,
                "upgrade_required": False,
            }
        finally:
            if auth_sent and redirect_handler.auth_stripped:
                self._entitlement_verified = False

    def search(self, query: str, *, entity_type: str | None = None, limit: int = 10) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("Search query must be non-empty")
        return self._get_json(
            "/api/v1/search",
            {"q": q, "type": entity_type, "limit": max(1, min(int(limit), 50))},
        )

    def get_entity(self, entity_id: str) -> dict[str, Any]:
        eid = (entity_id or "").strip()
        if not eid:
            raise ValueError("entity_id must be non-empty")
        encoded = urllib.parse.quote(eid, safe=":")
        return self._get_json(f"/api/v1/entities/{encoded}")

    def get_graph_neighborhood(
        self,
        entity_id: str,
        *,
        depth: int = 1,
        limit: int = 50,
    ) -> dict[str, Any]:
        eid = (entity_id or "").strip()
        if not eid:
            raise ValueError("entity_id must be non-empty")
        clamped_depth = max(1, min(int(depth), 3))
        if clamped_depth > 1 and not self.has_api_key:
            return {
                "status": "upgrade_required",
                "http_status": 402,
                "checked_at": _utc_now(),
                "request_url": None,
                "data": None,
                "error": UPGRADE_CALLOUT,
                "upgrade_required": True,
                "requested_depth": clamped_depth,
                "max_default_depth": 1,
                "signup_url": SIGNUP_URL,
                "labs_portal_url": LABS_PORTAL_URL,
            }
        return self._get_json(
            "/api/v1/graph/neighborhood",
            {
                "id": eid,
                "depth": clamped_depth,
                "limit": max(1, min(int(limit), 150)),
            },
        )

    def get_graph_multi_hop(
        self,
        entity_id: str,
        *,
        depth: int = 1,
        limit: int = 50,
        max_frontier: int = 6,
    ) -> dict[str, Any]:
        """Fetch 1-hop (free) or 2–3 hop (keyed) neighborhood with bounded frontier expansion."""
        clamped_depth = max(1, min(int(depth), 3))
        clamped_limit = max(1, min(int(limit), 150))
        first = self.get_graph_neighborhood(entity_id, depth=clamped_depth, limit=clamped_limit)
        if first["status"] != "ok" or clamped_depth == 1:
            return {
                **first,
                "depth_requested": clamped_depth,
                "depth_completed": 1 if first["status"] == "ok" else 0,
            }

        inner = _unwrap_data(first.get("data"))
        if not isinstance(inner, dict):
            return {**first, "depth_requested": clamped_depth, "depth_completed": 1}

        stats = inner.get("stats") if isinstance(inner.get("stats"), dict) else {}
        if int(stats.get("depth_completed") or 1) >= clamped_depth:
            return {**first, "depth_requested": clamped_depth, "depth_completed": clamped_depth}

        nodes_by_id: dict[str, dict[str, Any]] = {}
        edges_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
        for n in inner.get("nodes") or []:
            if isinstance(n, dict) and n.get("id"):
                nodes_by_id[str(n["id"])] = dict(n)
        for e in inner.get("edges") or []:
            if not isinstance(e, dict):
                continue
            ek = (str(e.get("source") or ""), str(e.get("target") or ""), str(e.get("type") or ""))
            if ek not in edges_by_key:
                edges_by_key[ek] = {**e, "hop": int(e.get("hop") or 1)}

        center_id = str((inner.get("center") or {}).get("id") or entity_id)
        visited = {center_id}
        frontier = [
            nid
            for nid, node in nodes_by_id.items()
            if nid not in visited and str(node.get("kind") or "") in _GRAPHABLE_KINDS
        ]
        completed_depth = 1
        truncated = bool(stats.get("truncated"))

        for hop in range(2, clamped_depth + 1):
            if not frontier or len(edges_by_key) >= clamped_limit:
                break
            next_frontier: list[str] = []
            hop_ran = False
            for seed_id in frontier[: max(1, int(max_frontier))]:
                if len(edges_by_key) >= clamped_limit:
                    truncated = True
                    break
                visited.add(seed_id)
                sub = self.get_graph_neighborhood(seed_id, depth=1, limit=min(40, clamped_limit))
                if sub.get("upgrade_required"):
                    return {
                        **sub,
                        "depth_requested": clamped_depth,
                        "depth_completed": completed_depth,
                    }
                if sub["status"] != "ok":
                    continue
                hop_ran = True
                sub_inner = _unwrap_data(sub.get("data"))
                if not isinstance(sub_inner, dict):
                    continue
                for n in sub_inner.get("nodes") or []:
                    if isinstance(n, dict) and n.get("id"):
                        nid = str(n["id"])
                        if nid not in nodes_by_id:
                            nodes_by_id[nid] = dict(n)
                            if nid not in visited and str(n.get("kind") or "") in _GRAPHABLE_KINDS:
                                next_frontier.append(nid)
                for e in sub_inner.get("edges") or []:
                    if not isinstance(e, dict):
                        continue
                    if len(edges_by_key) >= clamped_limit:
                        truncated = True
                        break
                    ek = (str(e.get("source") or ""), str(e.get("target") or ""), str(e.get("type") or ""))
                    if ek not in edges_by_key:
                        edges_by_key[ek] = {**e, "hop": hop}
            if hop_ran:
                completed_depth = hop
            frontier = next_frontier

        merged_inner = {
            **inner,
            "nodes": list(nodes_by_id.values()),
            "edges": list(edges_by_key.values()),
            "stats": {
                **stats,
                "node_count": len(nodes_by_id),
                "edge_count": len(edges_by_key),
                "truncated": truncated,
                "limit": clamped_limit,
                "depth_requested": clamped_depth,
                "depth_completed": completed_depth,
            },
        }
        outer = first.get("data")
        if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
            merged_payload = {**outer, "data": merged_inner}
        else:
            merged_payload = merged_inner
        return {
            **first,
            "data": merged_payload,
            "depth_requested": clamped_depth,
            "depth_completed": completed_depth,
        }

    def list_bills(self, *, congress: int | None = None, limit: int = 20) -> dict[str, Any]:
        return self._get_json(
            "/api/v1/bills",
            {"congress": congress, "limit": max(1, min(int(limit), 100))},
        )

    def list_members(self, *, state: str | None = None, chamber: str | None = None, limit: int = 20) -> dict[str, Any]:
        return self._get_json(
            "/api/v1/members",
            {"state": state, "chamber": chamber, "limit": max(1, min(int(limit), 100))},
        )

    def list_investigations(self) -> dict[str, Any]:
        return self._get_json("/api/v1/investigations")
