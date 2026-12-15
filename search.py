import re
import sys
import json
import logging
from datetime import datetime
from fast_flights import FlightData, Passengers, get_flights
import serpapi
import google_browser
import google_block
import ita_matrix

log = logging.getLogger(__name__)

# Google Flights allows at most 6 flights in a multi-city itinerary.
MAX_LEGS = 6

USAGE = (
    "Usage: search.py ORIGIN DEST DATE (YYYY-MM-DD)\n"
    "       search.py --round-trip ORIGIN DEST DEPART_DATE RETURN_DATE\n"
    "       search.py --multi-city ORIGIN:DEST:DATE ORIGIN:DEST:DATE ...\n"
    "       search.py --per-leg ORIGIN:DEST:DATE ORIGIN:DEST:DATE ...\n"
    "       search.py --matrix [--trip=TRIP] [--max-stops=N] [--details=N] ORIGIN:DEST:DATE ..."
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


def _short(exc, n=160):
    """An error message on one line, cut short: fast-flights puts the whole page in some."""
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if len(text) <= n else text[: n - 1] + "…"


def _clock(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def _with_matrix_fallback(google_search, matrix_search, google_source="google-flights"):
    """Search Google Flights, or ITA Matrix when Google is blocking or the Google search fails.

    A block (see google_block) is remembered, so searches go straight to Matrix until the wait
    ends. Returns the result with "source" set, and with "fallback_reason" when Matrix was used.
    """
    blocked = google_block.active()
    if blocked:
        reason = (
            "Google Flights blocked a recent search, so searches use ITA Matrix until "
            f"{_clock(blocked['until'])}"
        )
    else:
        try:
            out = google_search()
        except Exception as e:
            if google_block.is_block(e):
                rec = google_block.record(_short(e))
                reason = (
                    f"Google Flights is blocking automated searches ({_short(e)}), so searches "
                    f"use ITA Matrix until {_clock(rec['until'])}"
                )
            else:
                reason = f"The Google Flights search failed ({_short(e)})"
        else:
            google_block.clear()
            return {"source": google_source, **out}

    log.warning("Using ITA Matrix: %s", reason)
    try:
        out = matrix_search()
    except Exception as e:
        raise RuntimeError(f"{reason}, and ITA Matrix failed too: {_short(e, 300)}") from e
    return {"source": "ita-matrix", "fallback_reason": reason, **out}


def _matrix_time(iso):
    """'2027-03-05T14:51-08:00' -> '2:51 PM on Fri, Mar 5', the way Google Flights shows times."""
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'} on {dt:%a}, {dt:%b} {dt.day}"


def _matrix_duration(minutes):
    if not isinstance(minutes, (int, float)):
        return None
    h, m = divmod(int(minutes), 60)
    return f"{h} hr {m} min" if m else f"{h} hr"


def _matrix_slice(sl):
    """One slice of a Matrix option, in the fields Google Flights results use plus flight numbers."""
    out = {
        "duration": _matrix_duration(sl.get("duration_min")),
        "departure": _matrix_time(sl.get("departure")),
        "arrival": _matrix_time(sl.get("arrival")),
        "stops": len(sl.get("stops") or []),
        "connections": sl.get("stops") or [],
        "flight_numbers": sl.get("flights") or [],
    }
    if sl.get("warnings"):
        out["warnings"] = sl["warnings"]
    return out


def _matrix_flights(options):
    """Matrix options as Google-style flights: the first slice, with any later slices attached."""
    flights = []
    for opt in options:
        if not opt.get("slices"):
            continue
        first, *later = opt["slices"]
        f = {"name": opt.get("name"), "price": opt.get("price"), **_matrix_slice(first)}
        if later:
            f["later_legs"] = [
                {"origin": s.get("origin"), "destination": s.get("destination"), **_matrix_slice(s)}
                for s in later
            ]
        flights.append(f)
    return flights


def _google_one_way(origin, dest, date, limit, fetch_mode):
    result = _run([FlightData(date=date, from_airport=origin, to_airport=dest)], "one-way", fetch_mode)
    flights = result.flights[:limit] if limit else result.flights
    return {
        "current_price": result.current_price,
        "flights": [_flight_to_dict(f) for f in flights],
    }


def _matrix_one_way(origin, dest, date, limit):
    result = ita_matrix.search([(origin, dest, date)], "one-way", limit=limit)
    # current_price is Google's low/typical/high label, which Matrix doesn't have.
    return {"current_price": None, "flights": _matrix_flights(result["options"])}


def search_one_way(origin, dest, date, limit=None, fetch_mode=None):
    """One-way search on Google Flights, or ITA Matrix when Google is blocking."""
    [(o, t, d)] = normalize_legs([{"origin": origin, "destination": dest, "date": date}])
    return _with_matrix_fallback(
        lambda: _google_one_way(o, t, d, limit, fetch_mode),
        lambda: _matrix_one_way(o, t, d, limit),
    )


def _legs_out(normalized):
    return [{"origin": o, "destination": t, "date": d} for o, t, d in normalized]


def _search_itinerary(normalized, trip, limit, fetch_mode):
    """One ticket covering several flights. Google only returns options for the first flight."""
    flight_data = [FlightData(date=d, from_airport=o, to_airport=t) for o, t, d in normalized]
    result = _run(flight_data, trip, fetch_mode)
    flights = result.flights[:limit] if limit else result.flights
    return {
        "type": trip,
        "legs": _legs_out(normalized),
        "note": (
            f"Flights listed are options for leg 1 only. Each price is the total for the whole "
            f"{trip} ticket, assuming the cheapest choices on the later legs."
        ),
        "current_price": result.current_price,
        "first_leg_flights": [_flight_to_dict(f) for f in flights],
    }


def _matrix_itinerary(normalized, trip, limit):
    """The same ticket on ITA Matrix, which returns every flight of each option."""
    result = ita_matrix.search(normalized, trip, limit=limit)
    return {
        "type": trip,
        "legs": _legs_out(normalized),
        "note": (
            f"Results are from ITA Matrix: each option is a whole {trip} ticket, with its leg 1 "
            "flight here and the flights it is sold with in later_legs. Each price is the total "
            "for the whole ticket."
        ),
        "current_price": None,
        "first_leg_flights": _matrix_flights(result["options"]),
    }


def search_multi_city(legs, limit=None, fetch_mode=None):
    """One multi-city ticket on Google Flights, or ITA Matrix when Google is blocking.

    Google shows a CAPTCHA to automated multi-city searches, so this goes through SerpApi while
    the account has searches left, then opens Google Flights in a browser. If Google is blocking
    (a CAPTCHA in that browser, or a recent block on any search), it uses ITA Matrix instead.
    Like Google Flights itself, results are the options for the first flight, each priced for the
    whole trip. fetch_mode is accepted for a uniform signature and ignored.
    """
    normalized = normalize_legs(legs, min_legs=2)
    key = serpapi.get_key()
    left = None
    result = None
    serpapi_reason = None

    if key:
        left = serpapi.searches_left(key)
        if left is not None and left <= 0:
            serpapi_reason = "SerpApi has no searches left this month"
        else:
            try:
                result = serpapi.search_multi_city(normalized, key, limit=limit)
            except serpapi.OutOfSearches:
                serpapi_reason = "SerpApi has no searches left this month"
    else:
        serpapi_reason = f"{serpapi.KEY_ENV} is not set"

    if result is not None:
        out = {
            "type": "multi-city",
            "source": "serpapi",
            "legs": _legs_out(normalized),
            "note": (
                "Flights listed are options for leg 1 only. Each price is the total for the whole "
                "multi-city ticket on Google Flights."
            ),
            **result,
        }
        if left is not None:
            # The Account API count was taken just before this search, which used one.
            out["serpapi_searches_left"] = max(left - 1, 0)
        return out

    out = _with_matrix_fallback(
        lambda: {
            "type": "multi-city",
            "legs": _legs_out(normalized),
            "note": (
                "Flights listed are options for leg 1 only. Each price is the total for the whole "
                "multi-city ticket on Google Flights."
            ),
            **google_browser.search_multi_city(normalized, limit=limit),
        },
        lambda: _matrix_itinerary(normalized, "multi-city", limit),
        google_source="google-browser",
    )
    out["fallback_reason"] = "; ".join(r for r in (serpapi_reason, out.get("fallback_reason")) if r)
    return out


def search_round_trip(origin, dest, depart_date, return_date, limit=None, fetch_mode=None):
    """One round-trip ticket on Google Flights (outbound options, priced for the whole round trip),
    or ITA Matrix when Google is blocking."""
    normalized = normalize_legs([
        {"origin": origin, "destination": dest, "date": depart_date},
        {"origin": dest, "destination": origin, "date": return_date},
    ])
    return _with_matrix_fallback(
        lambda: _search_itinerary(normalized, "round-trip", limit, fetch_mode),
        lambda: _matrix_itinerary(normalized, "round-trip", limit),
    )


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


MATRIX_TRIPS = ("one-way", "round-trip", "multi-city")


def _infer_matrix_trip(normalized):
    if len(normalized) == 1:
        return "one-way"
    (o1, d1, _), (o2, d2, _) = normalized[0], normalized[1]
    if len(normalized) == 2 and (o2, d2) == (d1, o1):
        return "round-trip"
    return "multi-city"


def search_ita_matrix(legs, trip=None, max_stops=None, cabin="economy", currency="USD",
                      sales_city=None, details=0, limit=None):
    """One ticket for the whole trip on ITA Matrix, with every slice of each option.

    legs: {origin, destination, date, routing?, extension?} dicts; routing/extension are Matrix
    routing and extension codes for that leg. trip defaults to one-way for 1 leg, round-trip for an
    out-and-back pair, otherwise multi-city. details opens that many of the cheapest results for
    layovers, booking classes and fare bases.
    """
    normalized = normalize_legs(legs, min_legs=1)
    trip = trip or _infer_matrix_trip(normalized)
    if trip not in MATRIX_TRIPS:
        raise ValueError(f"trip must be one of {', '.join(MATRIX_TRIPS)}")
    if trip == "one-way" and len(normalized) != 1:
        raise ValueError("a one-way search takes exactly 1 leg")
    if trip == "round-trip" and (len(normalized) != 2 or _infer_matrix_trip(normalized) != "round-trip"):
        raise ValueError("a round trip takes 2 legs, the second the reverse of the first")
    if trip == "multi-city" and len(normalized) < 2:
        raise ValueError("a multi-city search takes at least 2 legs")
    routing = [str(leg.get("routing") or "").strip() for leg in legs]
    ext = [str(leg.get("extension") or "").strip() for leg in legs]

    result = ita_matrix.search(
        normalized, trip, routing=routing, ext=ext, max_stops=max_stops, cabin=cabin,
        currency=currency, sales_city=sales_city, details=details, limit=limit,
    )
    return {
        "type": "ita-matrix",
        "trip": trip,
        "legs": [
            {"origin": o, "destination": t, "date": d, **({"routing": r} if r else {}),
             **({"extension": e} if e else {})}
            for (o, t, d), r, e in zip(normalized, routing, ext)
        ],
        "note": (
            "Each price is the total for the whole trip as one ticket on ITA Matrix, and each option "
            "lists every slice. Matrix doesn't sell tickets: book with the airline or an agency."
        ),
        **result,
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

        if args and args[0] == "--matrix":
            opts = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in args[1:] if a.startswith("--") and "=" in a}
            leg_args = [a for a in args[1:] if not a.startswith("--")]
            max_stops = opts.get("--max-stops")
            print(json.dumps(search_ita_matrix(
                _parse_cli_legs(leg_args),
                trip=opts.get("--trip"),
                max_stops=int(max_stops) if max_stops is not None else None,
                details=int(opts.get("--details", 0)),
            ), indent=2))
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
