"""Multi-city Google Flights search in a browser window.

Used when SerpApi has no searches left. Opens Google Flights in a Chromium window that keeps
its own profile (cookies) between runs. If Google shows its "unusual traffic" CAPTCHA, this
stops and raises GoogleBlocked, and the search moves to ITA Matrix (see search.py); nothing
here tries to solve or avoid the CAPTCHA.

Needs Playwright: pip install playwright && playwright install chromium
"""
import os

from fast_flights import FlightData, Passengers
from fast_flights.core import parse_response
from fast_flights.filter import TFSData

from google_block import GoogleBlocked

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".browser-profile")
# How long to wait for results.
RESULTS_TIMEOUT_MS = 45 * 1000
# A flight row in the results lists that fast-flights parses. (fast-flights' own wait target,
# .eQ35Ce, exists on one-way result pages but not on multi-city ones.)
RESULTS_SELECTOR = "ul.Rk10dc li"


class BrowserSearchError(Exception):
    pass


def flights_url(legs, trip="multi-city"):
    tfs = TFSData.from_interface(
        flight_data=[FlightData(date=d, from_airport=o, to_airport=t) for o, t, d in legs],
        trip=trip,
        passengers=Passengers(adults=1),
        seat="economy",
    ).as_b64().decode()
    return f"https://www.google.com/travel/flights?tfs={tfs}&hl=en&tfu=EgQIABABIgA&curr=USD"


def _on_captcha(page):
    return "/sorry/" in page.url


class _Html:
    """The shape fast_flights.parse_response expects."""

    def __init__(self, html):
        self.text = html
        self.text_markdown = html


def fetch_results_html(url):
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout
    except ImportError:
        raise BrowserSearchError(
            "Browser fallback needs Playwright: venv/bin/pip install playwright && "
            "venv/bin/playwright install chromium"
        ) from None

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE_DIR, headless=False)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url)
            if page.url.startswith("https://consent.google.com"):
                page.click('text="Accept all"')

            if _on_captcha(page):
                raise GoogleBlocked("Google showed its unusual-traffic CAPTCHA in the browser.")

            try:
                page.locator(RESULTS_SELECTOR).first.wait_for(timeout=RESULTS_TIMEOUT_MS)
            except PwTimeout:
                if _on_captcha(page):
                    raise GoogleBlocked("Google showed its unusual-traffic CAPTCHA in the browser.") from None
                raise BrowserSearchError("Google Flights didn't show any results.") from None

            # Results can keep streaming in after the first rows appear.
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PwTimeout:
                pass

            return page.evaluate("() => document.querySelector('[role=\"main\"]').innerHTML")
        finally:
            ctx.close()


def search_multi_city(legs, limit=None):
    """legs: (origin, destination, date) tuples. Returns first-leg options priced for the whole trip."""
    result = parse_response(_Html(fetch_results_html(flights_url(legs))))
    flights = result.flights[:limit] if limit else result.flights
    return {
        # Google doesn't show its low/typical/high label on multi-city pages.
        "current_price": result.current_price or None,
        "first_leg_flights": [
            {
                "name": f.name,
                "price": f.price,
                "duration": f.duration,
                "departure": f.departure,
                "arrival": f.arrival,
                "stops": f.stops,
            }
            for f in flights
        ],
    }
