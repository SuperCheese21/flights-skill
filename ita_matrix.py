"""Flight search on ITA Matrix (https://matrix.itasoftware.com) in a browser.

Matrix only runs a search after its own page has checked the browser, so this module drives the real
page the way a person would: it fills in the search form, presses Search, and reads the results that
the page itself receives from Matrix. It never builds or replays Matrix's API requests or tokens.

Matrix prices the whole trip as one ticket and returns every slice of each solution (outbound and
return), not just the first flight. Opening a result ("details") also gives each segment's times,
layover length, booking class and fare basis, which is how to tell a basic/Saver fare from Main.

Needs Playwright: pip install playwright && playwright install chromium
The window is headless unless MATRIX_HEADLESS=0 is set.
"""
import os
import re

SEARCH_PAGE = "https://matrix.itasoftware.com/search"
PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".matrix-profile")
PAGE_TIMEOUT_MS = 60 * 1000
# Matrix can take a while on multi-city or wide searches.
SEARCH_TIMEOUT_MS = 120 * 1000
DETAILS_TIMEOUT_MS = 45 * 1000

AIRPORT_INPUT = "input[placeholder='Add airport']"
PRICE_BUTTON = ".price-button-container a"
TRIP_TABS = {"one-way": "One Way", "round-trip": "Round Trip", "multi-city": "Multi City"}
STOPS_OPTIONS = {None: "No limit", 0: "Nonstop only", 1: "Up to 1 stop", 2: "Up to 2 stops"}
CABIN_OPTIONS = {
    "economy": "Cheapest available",
    "premium": "Premium Economy",
    "business": "Business class or higher",
    "first": "First class",
}


class MatrixError(Exception):
    pass


# ---------------------------------------------------------------- parsing (pure functions)

def parse_money(value):
    """'USD743.79' -> ('USD', 743.79). Returns (None, None) when there is no amount."""
    m = re.match(r"^([A-Z]{3})\s*([\d,]+(?:\.\d+)?)$", str(value or "").strip())
    if not m:
        return None, None
    return m.group(1), float(m.group(2).replace(",", ""))


def format_money(currency, amount):
    if amount is None:
        return None
    if currency == "USD":
        return f"${amount:,.2f}"
    return f"{amount:,.2f} {currency}"


def format_minutes(minutes):
    if not isinstance(minutes, (int, float)):
        return None
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m}m" if m else f"{h}h"


def _codes(items):
    return [i.get("code") for i in items or [] if isinstance(i, dict) and i.get("code")]


def _warnings(container):
    """Slice warnings come as {"types": [...]} in search results and as "A,B" in details."""
    w = (container or {}).get("ext", {}).get("warnings") if isinstance(container, dict) else None
    if isinstance(w, dict):
        w = w.get("types")
    if isinstance(w, str):
        w = w.split(",")
    return [x.strip() for x in w or [] if isinstance(x, str) and x.strip()]


def _solution(sol):
    itin = sol.get("itinerary") or {}
    currency, total = parse_money(sol.get("displayTotal"))
    slices = []
    for s in itin.get("slices") or []:
        slices.append({
            "origin": (s.get("origin") or {}).get("code"),
            "destination": (s.get("destination") or {}).get("code"),
            "departure": s.get("departure"),
            "arrival": s.get("arrival"),
            "duration": format_minutes(s.get("duration")),
            "duration_min": s.get("duration"),
            "stops": _codes(s.get("stops")),
            "flights": s.get("flights") or [],
            "warnings": _warnings(s),
        })
    carriers = itin.get("carriers") or []
    return {
        "id": sol.get("id"),
        "name": ", ".join(c.get("shortName") or c.get("code") or "" for c in carriers),
        "carriers": _codes(carriers),
        "price": format_money(currency, total),
        "price_value": total,
        "currency": currency,
        "slices": slices,
    }


def parse_search_response(data, limit=None):
    """Turn Matrix's search response into a list of priced trips."""
    if not isinstance(data, dict):
        raise MatrixError("Matrix returned an unexpected response.")
    if data.get("error"):
        err = data["error"]
        raise MatrixError(f"Matrix: {err.get('message') if isinstance(err, dict) else err}")
    sl = data.get("solutionList") or {}
    options = [_solution(s) for s in sl.get("solutions") or []]
    currency, min_price = parse_money(sl.get("minPrice"))
    return {
        "solution_count": sl.get("solutionCount", len(options)),
        "min_price": format_money(currency, min_price),
        "options": options[:limit] if limit else options,
    }


def parse_details(data):
    """Turn Matrix's itinerary details into segments (with layovers) and fares."""
    bd = (data or {}).get("bookingDetails") or {}
    slices = []
    for s in (bd.get("itinerary") or {}).get("slices") or []:
        segments = []
        for seg in s.get("segments") or []:
            carrier = seg.get("carrier") or {}
            booking = (seg.get("bookingInfos") or [{}])[0]
            legs = seg.get("legs") or [{}]
            conn = seg.get("connection")
            segments.append({
                "flight": f"{carrier.get('code', '')}{(seg.get('flight') or {}).get('number', '')}",
                "carrier": carrier.get("shortName") or carrier.get("code"),
                "origin": (seg.get("origin") or {}).get("code"),
                "destination": (seg.get("destination") or {}).get("code"),
                "departure": seg.get("departure"),
                "arrival": seg.get("arrival"),
                "duration_min": seg.get("duration"),
                "booking_code": booking.get("bookingCode"),
                "cabin": booking.get("cabin"),
                "aircraft": ((legs[0] or {}).get("aircraft") or {}).get("shortName"),
                # Time on the ground after this segment, before the next one (None on the last segment).
                "layover_min": conn.get("duration") if conn else None,
                "change_of_terminal": bool(conn and conn.get("changeOfTerminal")),
                "change_of_airport": bool(conn and conn.get("changeOfAirport")),
            })
        slices.append({
            "origin": (s.get("origin") or {}).get("code"),
            "destination": (s.get("destination") or {}).get("code"),
            "warnings": _warnings(s),
            "segments": segments,
        })
    fares, notes = [], []
    for ticket in bd.get("tickets") or []:
        for pricing in ticket.get("pricings") or []:
            for f in pricing.get("fares") or []:
                fares.append({
                    "carrier": f.get("carrier"),
                    "fare_basis": f.get("code"),
                    "origin": f.get("originCity"),
                    "destination": f.get("destinationCity"),
                    "booking_codes": [b.get("bookingCode") for b in f.get("bookingInfos") or []],
                })
            for n in pricing.get("notes") or []:
                if n not in notes:
                    notes.append(n)
    currency, total = parse_money(bd.get("displayTotal"))
    return {
        "id": bd.get("id"),
        "price": format_money(currency, total),
        "slices": slices,
        "fares": fares,
        "notes": notes,
    }


# ---------------------------------------------------------------- browser

def _headless():
    return os.environ.get("MATRIX_HEADLESS", "1") != "0"


def _close_overlays(page):
    backdrop = page.locator(".cdk-overlay-backdrop")
    if backdrop.count():
        backdrop.first.click(force=True)
    else:
        page.locator("body").click(position={"x": 5, "y": 5})


def _pick_airport(page, index, code):
    from playwright.sync_api import TimeoutError as PwTimeout
    field = page.locator(AIRPORT_INPUT).nth(index)
    field.click()
    field.type(code, delay=60)
    option = page.locator("mat-option", has_text=f"({code})").first
    try:
        option.wait_for(timeout=15000)
    except PwTimeout:
        raise MatrixError(f"Matrix didn't offer airport or city code {code}.") from None
    option.click()


def _pick_select(page, control, label):
    page.locator(f"mat-select[formcontrolname='{control}']").click()
    page.locator("mat-option", has_text=label).first.click()


def _fill_autocomplete(page, control, code):
    """Currency and sales city: type the code and take the suggestion that contains it, if any."""
    from playwright.sync_api import TimeoutError as PwTimeout
    field = page.locator(f"input[formcontrolname='{control}']")
    field.click()
    field.fill("")
    field.type(code, delay=60)
    option = page.locator("mat-option", has_text=code).first
    try:
        option.wait_for(timeout=5000)
        option.click()
    except PwTimeout:
        field.press("Tab")


def _date(d):
    """'2027-03-05' -> '03/05/2027' (Matrix reads typed ISO dates in UTC and can shift them a day)."""
    y, m, day = d.split("-")
    return f"{m}/{day}/{y}"


def _fill_form(page, legs, trip, routing, ext, max_stops, cabin, currency, sales_city):
    page.locator("button", has_text=TRIP_TABS[trip]).first.click()
    if trip == "multi-city":
        for _ in range(len(legs) - 1):
            page.locator("button", has_text="Add Flight").first.click()

    slices = legs[:1] if trip == "round-trip" else legs
    for i, (origin, dest, _) in enumerate(slices):
        _pick_airport(page, 2 * i, origin)
        _pick_airport(page, 2 * i + 1, dest)

    if trip == "round-trip":
        start = page.locator("input[placeholder='Start date']").first
        start.click()
        start.type(_date(legs[0][2]), delay=30)
        page.keyboard.press("Tab")
        page.keyboard.type(_date(legs[1][2]), delay=30)
    else:
        for i, (_, _, d) in enumerate(legs):
            field = page.locator("input[placeholder='Date']").nth(i)
            field.click()
            field.type(_date(d), delay=30)
            # Tab commits the typed date. Without it Matrix can keep the slice's date blank and send
            # it as 2000-01-01, which moves that slice first and fails the search.
            field.press("Tab")
            _close_overlays(page)
    _close_overlays(page)

    for i in range(len(legs)):
        if trip == "round-trip" and i == 1:
            r_ctl, e_ctl, nth = "routingRet", "extRet", 0
        else:
            r_ctl, e_ctl, nth = "routing", "ext", i
        if routing and routing[i]:
            page.locator(f"input[formcontrolname='{r_ctl}']").nth(nth).fill(routing[i])
        if ext and ext[i]:
            page.locator(f"input[formcontrolname='{e_ctl}']").nth(nth).fill(ext[i])

    if max_stops is not None:
        _pick_select(page, "stops", STOPS_OPTIONS[max_stops])
    if cabin and cabin != "economy":
        _pick_select(page, "cabin", CABIN_OPTIONS[cabin])
    if currency:
        _fill_autocomplete(page, "currency", currency)
    if sales_city:
        _fill_autocomplete(page, "salesCity", sales_city)
    _close_overlays(page)


def _form_errors(page):
    texts = page.locator("mat-error").all_inner_texts()
    return "; ".join(t.strip() for t in texts if t.strip())


def _is_search(response):
    return response.request.method == "POST" and "/v1/search" in response.url


def _is_details(response):
    return response.request.method == "POST" and "/v1/summarize" in response.url


def _run(legs, trip, routing, ext, max_stops, cabin, currency, sales_city, details, limit):
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout
    except ImportError:
        raise MatrixError(
            "ITA Matrix search needs Playwright: venv/bin/pip install playwright && "
            "venv/bin/playwright install chromium"
        ) from None

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE_DIR, headless=_headless(), viewport={"width": 1400, "height": 1200}
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(SEARCH_PAGE, timeout=PAGE_TIMEOUT_MS)
            page.wait_for_load_state("networkidle", timeout=PAGE_TIMEOUT_MS)
            _fill_form(page, legs, trip, routing, ext, max_stops, cabin, currency, sales_city)

            submit = page.locator("button[type=submit]").first
            if submit.get_attribute("disabled") is not None:
                raise MatrixError(f"Matrix didn't accept the search form. {_form_errors(page)}".strip())
            try:
                with page.expect_response(_is_search, timeout=SEARCH_TIMEOUT_MS) as info:
                    submit.click()
            except PwTimeout:
                raise MatrixError(
                    "Matrix didn't return results in time. It may be busy or refusing automated "
                    "browsers right now; try again later, or with MATRIX_HEADLESS=0 to watch the window."
                ) from None
            result = parse_search_response(info.value.json(), limit=limit)

            by_id = {o["id"]: o for o in result["options"]}
            for i in range(min(details, len(result["options"]))):
                page.locator(PRICE_BUTTON).first.wait_for(timeout=DETAILS_TIMEOUT_MS)
                try:
                    with page.expect_response(_is_details, timeout=DETAILS_TIMEOUT_MS) as info:
                        page.locator(PRICE_BUTTON).nth(i).click()
                except PwTimeout:
                    result.setdefault("details_errors", []).append(f"no details for result {i + 1}")
                    break
                d = parse_details(info.value.json())
                link = page.locator("a", has_text="Open in Google Flights").first
                try:
                    link.wait_for(timeout=10000)
                    d["google_flights_url"] = link.get_attribute("href")
                except PwTimeout:
                    pass
                target = by_id.get(d["id"]) or result["options"][i]
                target["details"] = d
                # Back to the results inside the app: reloading the results URL makes Matrix search again.
                page.locator("mat-step-header", has_text="Flights").first.click()
            return result
        finally:
            ctx.close()


def search(legs, trip, routing=None, ext=None, max_stops=None, cabin="economy", currency="USD",
           sales_city=None, details=0, limit=None):
    """legs: (origin, destination, date) tuples, already validated.

    trip: 'one-way' (1 leg), 'round-trip' (2 legs, the second the reverse of the first) or
    'multi-city' (2-6 legs). routing / ext: optional per-leg Matrix routing and extension codes.
    details: open this many of the cheapest results for segment-level details.
    """
    if trip not in TRIP_TABS:
        raise MatrixError(f"trip must be one of {', '.join(TRIP_TABS)}")
    if max_stops not in STOPS_OPTIONS:
        raise MatrixError("max_stops must be 0, 1, 2 or omitted")
    if cabin not in CABIN_OPTIONS:
        raise MatrixError(f"cabin must be one of {', '.join(CABIN_OPTIONS)}")
    return _run(list(legs), trip, routing, ext, max_stops, cabin, currency, sales_city,
                max(0, int(details or 0)), limit)
