"""Multi-city Google Flights search through SerpApi (https://serpapi.com/google-flights-api).

Needs a SerpApi key in the SERPAPI_API_KEY environment variable. The free plan gives 250
searches a month; checking the remaining count (Account API) and repeating an identical search
within an hour (cache) are free.
"""
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

SEARCH_URL = "https://serpapi.com/search"
ACCOUNT_URL = "https://serpapi.com/account.json"
KEY_ENV = "SERPAPI_API_KEY"
TIMEOUT_S = 90


class SerpApiError(Exception):
    pass


class OutOfSearches(SerpApiError):
    pass


def get_key():
    return os.environ.get(KEY_ENV, "").strip() or None


def _ssl_context():
    """Verified HTTPS context. python.org builds of Python on macOS ship without root
    certificates, so fall back to certifi or the system bundle when none are loaded."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca"):
        return ctx
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    for path in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if os.path.exists(path):
            return ssl.create_default_context(cafile=path)
    return ctx


def _looks_out_of_searches(message):
    m = (message or "").lower()
    return "run out of searches" in m or "out of searches" in m or "plan searches" in m


def _get(url, params):
    full = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=_ssl_context()) as res:
            data = json.loads(res.read())
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("error") or e.reason
        except (ValueError, AttributeError):
            message = e.reason
        if e.code == 429 or _looks_out_of_searches(message):
            raise OutOfSearches(f"SerpApi: {message}") from None
        raise SerpApiError(f"SerpApi error {e.code}: {message}") from None
    except urllib.error.URLError as e:
        raise SerpApiError(f"Could not reach SerpApi: {e.reason}") from None

    if isinstance(data, dict) and data.get("error"):
        if _looks_out_of_searches(data["error"]):
            raise OutOfSearches(f"SerpApi: {data['error']}")
        raise SerpApiError(f"SerpApi: {data['error']}")
    return data


def searches_left(key):
    """Remaining searches this month. The Account API call is free."""
    data = _get(ACCOUNT_URL, {"api_key": key})
    left = data.get("total_searches_left")
    if left is None:
        left = data.get("plan_searches_left")
    return int(left) if left is not None else None


def _format_minutes(minutes):
    if not isinstance(minutes, (int, float)):
        return None
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m}m" if m else f"{h}h"


def _option(item):
    segs = item.get("flights") or []
    airlines = []
    for s in segs:
        if s.get("airline") and s["airline"] not in airlines:
            airlines.append(s["airline"])
    price = item.get("price")
    return {
        "name": ", ".join(airlines),
        "price": f"${price:,}" if isinstance(price, (int, float)) else price,
        "duration": _format_minutes(item.get("total_duration")),
        "departure": ((segs[0].get("departure_airport") or {}).get("time")) if segs else None,
        "arrival": ((segs[-1].get("arrival_airport") or {}).get("time")) if segs else None,
        "stops": max(len(segs) - 1, 0),
        "flights": [s.get("flight_number") for s in segs if s.get("flight_number")],
    }


def search_multi_city(legs, key, limit=None):
    """legs: (origin, destination, date) tuples. Returns first-leg options priced for the whole trip."""
    params = {
        "engine": "google_flights",
        "type": "3",
        "multi_city_json": json.dumps(
            [{"departure_id": o, "arrival_id": d, "date": date} for o, d, date in legs]
        ),
        "currency": "USD",
        "hl": "en",
        "api_key": key,
    }
    data = _get(SEARCH_URL, params)
    items = (data.get("best_flights") or []) + (data.get("other_flights") or [])
    options = [_option(i) for i in items]
    insights = data.get("price_insights") or {}
    return {
        "current_price": insights.get("price_level"),
        "first_leg_flights": options[:limit] if limit else options,
    }
