# Flight Search Skill

Search for flights using Google Flights (via `fast-flights` library).

## Tools

### `flights_search`
Search for one-way flights between two airports on a specific date.

**Parameters:**
- `from`: Origin airport code (e.g. "SFO", "LHR").
- `to`: Destination airport code (e.g. "JFK", "DXB").
- `date`: Date in YYYY-MM-DD format.

**Usage:**
```javascript
// Search flights from SF to NY
flights_search({ from: "SFO", to: "JFK", date: "2026-03-01" })
```

### Round trips (`search.py --round-trip` / MCP `search_round_trip`)
Prices an out-and-back trip as **one round-trip ticket**. Google only returns the outbound
options; each price is the total for the whole round trip. The return date may be the same
day as departure but not earlier.

```bash
python search.py --round-trip SFO LIS 2026-03-01 2026-03-08
```

### Multi-city itineraries (`search.py --multi-city` / MCP `search_multi_city`)
Prices 2–6 flights as **one multi-city ticket** on Google Flights. Like Google Flights itself,
results are the options for the first flight, each priced for the whole trip.

Google shows a CAPTCHA to automated multi-city searches, so this works in two stages:
1. **SerpApi** while the account has searches left (set `SERPAPI_API_KEY`; the free plan gives
   250 searches a month). Checking the remaining count is free, and repeating an identical
   search within an hour is served from SerpApi's cache for free.
2. **A visible browser** once SerpApi runs out (or no key is set). A Chromium window opens on
   Google Flights; if Google shows a CAPTCHA, the person at the computer solves it and the search
   continues (it waits up to 5 minutes). The window keeps its own profile in `.browser-profile/`,
   so a solved CAPTCHA usually carries over to later searches. Needs Playwright:
   `pip install playwright && playwright install chromium`.

The output's `source` says which was used (`serpapi` or `google-browser`), plus
`serpapi_searches_left` or `fallback_reason`.

```bash
SERPAPI_API_KEY=... python search.py --multi-city SFO:LIS:2026-03-01 LIS:FCO:2026-03-06 FCO:SFO:2026-03-12
```

### Separate one-way tickets per leg (`search.py --per-leg` / MCP `search_flights_per_leg`)
Runs a Google Flights one-way search for each flight (up to 6) and returns the options for every leg, the
cheapest fare on each, and `cheapest_total`, their sum (`null` if any leg failed or had no price).
Separate tickets are often priced differently from one multi-city ticket and are not
protected if a delay makes you miss a later flight.

```bash
python search.py --per-leg SFO:LIS:2026-03-01 LIS:FCO:2026-03-06 FCO:SFO:2026-03-12
```

For either mode, legs must use 3-letter airport codes, `YYYY-MM-DD` dates and be in
chronological order. Run both to compare a single ticket against separate ones.

**Implementation:**
The tool runs a Python script `search.py` in a virtual environment.

## Setup
Ensure `python3` is available.
Run `source venv/bin/activate && pip install fast-flights typing-extensions` to install dependencies.
