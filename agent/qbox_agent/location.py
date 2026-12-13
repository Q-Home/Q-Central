"""Best-effort public egress IP location. This never selects a customer or site."""
import ipaddress
import math
import time

import requests

_cache = None
_next_lookup = 0.0


def parse_response(data, now=None):
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError("Geolocation unavailable")
    ip = str(data.get("ip", ""))
    if not ipaddress.ip_address(ip).is_global:
        raise ValueError("Not a public IP address")
    coordinates = []
    for field, limit in (("latitude", 90), ("longitude", 180)):
        raw = data.get(field)
        if isinstance(raw, bool) or raw is None:
            raise ValueError("Missing coordinates")
        value = float(raw)
        if not math.isfinite(value) or not -limit <= value <= limit:
            raise ValueError("Invalid coordinates")
        coordinates.append(value)
    return {
        "source": "public_ip", "ip": ip,
        "latitude": coordinates[0], "longitude": coordinates[1],
        "city": str(data.get("city") or "")[:255],
        "region": str(data.get("region") or "")[:255],
        "country": str(data.get("country") or "")[:255],
        "observed_at": int(time.time() if now is None else now),
    }


def location_suggestion(enabled=True):
    global _cache, _next_lookup
    if not enabled:
        return None
    if time.monotonic() >= _next_lookup:
        try:
            # Resolve this device's egress IP, never Central's or its ZeroTier IP.
            response = requests.get("https://ipwho.is/", timeout=(2, 3),
                                    allow_redirects=False)
            response.raise_for_status()
            _cache = parse_response(response.json())
            _next_lookup = time.monotonic() + 6 * 3600
        except Exception:
            # Connectivity/provider failures must not stop heartbeat or OTA jobs.
            _cache = None
            _next_lookup = time.monotonic() + 15 * 60
    return dict(_cache) if _cache else None
