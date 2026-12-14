import re
import sys
import json
from fast_flights import FlightData, Passengers, get_flights
import serpapi
import google_browser

# Google Flights allows at most 6 flights in a multi-city itinerary.
MAX_LEGS = 6

USAGE = (
    "Usage: search.py ORIGIN DEST DATE (YYYY-MM-DD)\n"
    "       search.py --round-trip ORIGIN DEST DEPART_DATE RETURN_DATE\n"
    "       search.py --multi-city ORIGIN:DEST:DATE ORIGIN:DEST:DATE ...\n"
    "       search.py --per-leg ORIGIN:DEST:DATE ORIGIN:DEST:DATE ..."
)

_AIRPORT_RE = re.compile(r"^[A-Z]{3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _flight_to_dict(f):
    return {
        "name": f.name,
        "price": f.price,
        "duration": f.duration,
        "departure": f.departure,
        "arrival": f.arrival,
        "stops": f.stops,
    }


def parse_price(price):
    """Turn a display price like '$1,234' into a number. Returns None if it has no digits."""
    if not isinstance(price, str):
        return None
    digits = re.sub(r"[^\d.]", "", price)
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def normalize_legs(legs, min_legs=1):
    """Validate a list of {origin, destination, date} dicts and return (origin, dest, date) tuples."""
    if not isinstance(legs, list) or not legs:
        raise ValueError("legs must be a non-empty list of {origin, destination, date}")
    if len(legs) < min_legs:
        raise ValueError(f"at least {min_legs} legs are required")
    if len(legs) > MAX_LEGS:
        raise ValueError(f"at most {MAX_LEGS} legs are supported")

    out = []
    for i, leg in enumerate(legs, start=1):
        if not isinstance(leg, dict):
            raise ValueError(f"leg {i} must be an object with origin, destination and date")
        origin = str(leg.get("origin") or "").strip().upper()
        dest = str(leg.get("destination") or "").strip().upper()
        date = str(leg.get("date") or "").strip()
        if not _AIRPORT_RE.match(origin):
            raise ValueError(f"leg {i}: origin must be a 3-letter airport code")
        if not _AIRPORT_RE.match(dest):
            raise ValueError(f"leg {i}: destination must be a 3-letter airport code")
        if not _DATE_RE.match(date):
            raise ValueError(f"leg {i}: date must be YYYY-MM-DD")
        out.append((origin, dest, date))

    dates = [d for _, _, d in out]
    if dates != sorted(dates):
        raise ValueError("leg dates must be in chronological order")
    return out


def _run(flight_data, trip, fetch_mode):
    kwargs = {}
    if fetch_mode:
        kwargs["fetch_mode"] = fetch_mode
    return get_flights(
        flight_data=flight_data,
        trip=trip,
        seat="economy",
        passengers=Passengers(adults=1, children=0, infants_in_seat=0, infants_on_lap=0),
        **kwargs,
    )


def search_one_way(origin, dest, date, limit=None, fetch_mode=None):
    result = _run([FlightData(date=date, from_airport=origin, to_airport=dest)], "one-way", fetch_mode)
    flights = result.flights[:limit] if limit else result.flights
    return {
        "current_price": result.current_price,
        "flights": [_flight_to_dict(f) for f in flights],
    }


def _search_itinerary(normalized, trip, limit, fetch_mode):
    """One ticket covering several flights. Google only returns options for the first flight."""
    flight_data = [FlightData(date=d, from_airport=o, to_airport=t) for o, t, d in normalized]
    result = _run(flight_data, trip, fetch_mode)
    flights = result.flights[:limit] if limit else result.flights
    return {
        "type": trip,
        "legs": [{"origin": o, "destination": t, "date": d} for o, t, d in normalized],
        "note": (
            f"Flights listed are options for leg 1 only. Each price is the total for the whole "
            f"{trip} ticket, assuming the cheapest choices on the later legs."
        ),
        "current_price": result.current_price,
        "first_leg_flights": [_flight_to_dict(f) for f in flights],
    }


def search_multi_city(legs, limit=None, fetch_mode=None):
    """One multi-city ticket on Google Flights.

    Google shows a CAPTCHA to automated multi-city searches, so this goes through SerpApi while
    the account has searches left, then falls back to a visible browser in which the person at
    the computer solves any CAPTCHA. Like Google Flights itself, results are the options for the
    first flight, each priced for the whole trip. fetch_mode is accepted for a uniform signature
    and ignored.
    """
    normalized = normalize_legs(legs, min_legs=2)
    key = serpapi.get_key()
    left = None
    result = None
    fallback_reason = None

    if key:
        left = serpapi.searches_left(key)
        if left is not None and left <= 0:
            fallback_reason = "SerpApi has no searches left this month"
        else:
            try:
                result = serpapi.search_multi_city(normalized, key, limit=limit)
                source = "serpapi"
            except serpapi.OutOfSearches:
                fallback_reason = "SerpApi has no searches left this month"
    else:
        fallback_reason = f"{serpapi.KEY_ENV} is not set"

    if result is None:
        result = google_browser.search_multi_city(normalized, limit=limit)
        source = "google-browser"

    out = {
        "type": "multi-city",
        "source": source,
        "legs": [{"origin": o, "destination": t, "date": d} for o, t, d in normalized],
        "note": (
            "Flights listed are options for leg 1 only. Each price is the total for the whole "
            "multi-city ticket on Google Flights."
        ),
        **result,
    }
    if source == "serpapi" and left is not None:
        # The Account API count was taken just before this search, which used one.
        out["serpapi_searches_left"] = max(left - 1, 0)
    if fallback_reason:
        out["fallback_reason"] = fallback_reason
    return out


def search_round_trip(origin, dest, depart_date, return_date, limit=None, fetch_mode=None):
    """One round-trip ticket. Google only returns outbound options, priced for the whole round trip."""
    normalized = normalize_legs([
        {"origin": origin, "destination": dest, "date": depart_date},
        {"origin": dest, "destination": origin, "date": return_date},
    ])
    return _search_itinerary(normalized, "round-trip", limit, fetch_mode)


def search_per_leg(legs, limit=None, fetch_mode=None):
    """A separate one-way search for each leg, plus the sum of the cheapest fare on each."""
    normalized = normalize_legs(legs, min_legs=1)
    leg_results = []
    cheapest_total = 0.0
    total_complete = True

    for o, t, d in normalized:
        entry = {"origin": o, "destination": t, "date": d}
        try:
            entry.update(search_one_way(o, t, d, limit=limit, fetch_mode=fetch_mode))
        except Exception as e:
            entry["error"] = str(e)
            total_complete = False
            leg_results.append(entry)
            continue

        priced = [(parse_price(f["price"]), f) for f in entry["flights"]]
        priced = [(p, f) for p, f in priced if p is not None]
        if priced:
            p, f = min(priced, key=lambda pf: pf[0])
            entry["cheapest"] = f
            cheapest_total += p
        else:
            total_complete = False
        leg_results.append(entry)

    return {
        "type": "per-leg",
        "note": (
            "Each leg was searched as its own one-way ticket. Separate tickets are not protected "
            "if a delay makes you miss a later flight."
        ),
        "legs": leg_results,
        # Only report a total when every leg returned a usable price.
        "cheapest_total": round(cheapest_total, 2) if total_complete else None,
    }


def _parse_cli_legs(args):
    legs = []
    for a in args:
        parts = a.split(":")
        if len(parts) != 3:
            raise ValueError(f"bad leg '{a}', expected ORIGIN:DEST:YYYY-MM-DD")
        legs.append({"origin": parts[0], "destination": parts[1], "date": parts[2]})
    return legs


def main():
    try:
        args = sys.argv[1:]
        if args and args[0] == "--round-trip":
            if len(args) != 5:
                print(json.dumps({"error": USAGE}))
                return
            print(json.dumps(search_round_trip(*args[1:]), indent=2))
            return

        if args and args[0] in ("--multi-city", "--per-leg"):
            legs = _parse_cli_legs(args[1:])
            fn = search_multi_city if args[0] == "--multi-city" else search_per_leg
            print(json.dumps(fn(legs), indent=2))
            return

        if len(args) < 3:
            print(json.dumps({"error": USAGE}))
            return

        print(json.dumps(search_one_way(args[0], args[1], args[2]), indent=2))

    except Exception as e:
        print(json.dumps({"error": str(e)}))


if __name__ == "__main__":
    main()
