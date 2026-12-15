# Flight Search Skill

Search for flights using Google Flights (via `fast-flights` library), with ITA Matrix taking over
when Google blocks automated searches.

## When Google Flights blocks: ITA Matrix fallback
Every search tries Google Flights first. If Google answers with its "Verifying your request" or
"unusual traffic" page, a CAPTCHA, or a 403/429, the same search runs on ITA Matrix instead (about
20-60 seconds), and the block is remembered in `.google-block.json`: searches skip Google for 30 minutes,
doubling with each block in a row (up to 12 hours). After the wait the next search tries Google again,
and one that works clears the record. Delete the file to try Google straight away. A Google search that
fails for another reason also runs on Matrix, without the wait.

Results keep the Google Flights shape, with `source: "ita-matrix"` and a `fallback_reason`. Matrix
options also carry `connections`, `flight_numbers` and `warnings`, and on round trips and multi-city
tickets `later_legs` lists the flights each option is sold with (Google only shows leg 1).
`current_price` (Google's low/typical/high label) is `null`. Nothing here tries to get past Google's
block; it only stops asking Google while Google is refusing.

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

Google shows a CAPTCHA to automated multi-city searches, so this works in three stages:
1. **SerpApi** while the account has searches left (set `SERPAPI_API_KEY`; the free plan gives
   250 searches a month). Checking the remaining count is free, and repeating an identical
   search within an hour is served from SerpApi's cache for free.
2. **A browser window** once SerpApi runs out (or no key is set). A Chromium window opens on
   Google Flights, keeping its own profile in `.browser-profile/`. Needs Playwright:
   `pip install playwright && playwright install chromium`.
3. **ITA Matrix** if Google shows a CAPTCHA in that window, or blocked a recent search (see above).
   The window closes straight away instead of waiting for someone to solve the CAPTCHA.

The output's `source` says which was used (`serpapi`, `google-browser` or `ita-matrix`), plus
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

### ITA Matrix (`search.py --matrix` / MCP `search_ita_matrix`)
Searches [ITA Matrix](https://matrix.itasoftware.com) for **one ticket covering the whole trip**: one-way (1 leg),
round trip (2 legs, the second the reverse of the first) or multi-city (2-6 legs). Unlike the Google Flights
modes, every option lists **all of its slices** (outbound and return) with times, connection airports and
warnings (overnight, long layover, terminal change).

- Per-leg `routing` and `extension` take Matrix's own codes, e.g. routing `AS+` (Alaska-marketed flights
  only) or `N` (nonstop). Matrix reports invalid codes as an error.
- `max_stops` (0-2), `cabin` (economy/premium/business/first), `currency` (default USD), `sales_city`.
- `details: N` opens the N cheapest results and adds each segment's times, layover minutes, booking class,
  aircraft, the fare basis codes, fare notes (e.g. "No changes may be made") and a Google Flights link to
  that exact itinerary. Fare basis and notes are how to tell basic/Saver fares from standard ones.

Matrix only runs a search after its own page has checked the browser, so this drives the real page in a
headless Chromium (profile in `.matrix-profile/`): it fills in the form, presses Search and reads the results
the page receives. It never builds or replays Matrix's API requests. A search takes about 20-60 seconds, plus
about 5 seconds per detail. Set `MATRIX_HEADLESS=0` to watch the window. Needs Playwright (see below).

```bash
python search.py --matrix PDX:HEL:2027-03-05 HEL:PDX:2027-03-26
python search.py --matrix --details=3 --max-stops=1 PDX:LHR:2027-03-05 FCO:PDX:2027-03-26
```

**Implementation:**
The tool runs a Python script `search.py` in a virtual environment.

## Setup
Ensure `python3` is available.
Run `source venv/bin/activate && pip install fast-flights typing-extensions` to install dependencies.
