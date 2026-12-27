# Free Google Flights API (MCP Server & OpenClaw Skill) ✈️

**The only free, real-time Google Flights API wrapper for AI Agents, Claude, and Python.**

> ⭐️ **Star this repo** if you hate enterprise API pricing.

This tool wraps the [fast-flights](https://github.com/AWeirdDev/flights) library to provide a clean **JSON API** for flight data. No API keys, no Selenium bloat, just raw Protobuf decoding.

## 🚀 Features
- **Real-time Google Flights Data**: Scrapes live prices via Protobuf reverse-engineering.
- **One-way, Round-trip, Multi-city & Per-leg Searches**: Price a whole itinerary as one ticket, or search each flight separately and compare.
- **Structured Output**: Returns clean JSON for AI consumption.
- **Fast**: No browser automation required for Google Flights searches.
- **ITA Matrix fallback**: When Google blocks automated searches, the same search runs on [ITA Matrix](https://matrix.itasoftware.com) and Google is left alone for a while (30 minutes, doubling with each block in a row).
- **Unit Tested**: Includes comprehensive test suite.

## 📦 Installation

1.  **Clone the repo:**
    ```bash
    git clone https://github.com/Anmoldureha/flights-skill.git
    cd flights-skill
    ```

2.  **Set up Python environment:**
    ```bash
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    playwright install chromium
    ```
    On Windows, activate with `venv\Scripts\activate` instead.

## 🛠️ Usage

Run the script directly from the command line:

```bash
# Syntax: python search.py ORIGIN DEST DATE
python search.py SFO JFK 2026-03-01

# Round trip: one ticket (options shown are outbound flights, priced for the round trip)
python search.py --round-trip SFO LIS 2026-03-01 2026-03-08

# Multi-city: one ticket for the whole trip, searched on ITA Matrix.
python search.py --multi-city SFO:LIS:2026-03-01 LIS:FCO:2026-03-06 FCO:SFO:2026-03-12

# Per-leg: a separate one-way search for each flight, plus the cheapest total
python search.py --per-leg SFO:LIS:2026-03-01 LIS:FCO:2026-03-06 FCO:SFO:2026-03-12

# ITA Matrix: one ticket for the whole trip, with every slice of each option.
# --details=N adds layovers, booking classes and fare bases for the N cheapest results.
python search.py --matrix --details=3 SFO:LIS:2026-03-01 LIS:SFO:2026-03-08
```

**Output** (one-way):
```json
{
  "current_price": "typical",
  "flights": [
    {
      "name": "Delta",
      "price": "$120",
      "duration": "5h 30m",
      ...
    }
  ]
}
```

## 🧪 Testing

Run the unit tests to verify logic:

```bash
python3 tests/test_search.py
```

## 🤖 Agent Integration

### Claude Code (skill + MCP)
1.  Register the MCP server for all your projects (on Windows, use `venv/Scripts/python.exe`):
    ```bash
    claude mcp add --scope user flights -- "/absolute/path/to/flights-skill/venv/bin/python" "/absolute/path/to/flights-skill/mcp_server.py"
    ```
2.  Link or copy this repo to `~/.claude/skills/flights` so Claude loads `SKILL.md`.
3.  Start a new session and ask: "Find me cheap flights to Tokyo".

### Claude Desktop (MCP)
This repo includes a native **MCP Server** implementation.

1.  Add to your `claude_desktop_config.json`:
    ```json
    {
      "mcpServers": {
        "flights": {
          "command": "/absolute/path/to/skills/flights/venv/bin/python3",
          "args": ["/absolute/path/to/skills/flights/mcp_server.py"]
        }
      }
    }
    ```
2.  Restart Claude Desktop. You can now ask: "Find me cheap flights to Tokyo".

The server exposes five tools. The Google Flights tools (one-way, round trip and per-leg) move a search to ITA Matrix when Google blocks it (`"source": "ita-matrix"` plus a `fallback_reason` in the result), and skip Google for a while afterwards; delete `.google-block.json` to try Google again straight away.
- `search_flights`: one-way search (`origin`, `destination`, `date`).
- `search_round_trip`: prices a round trip as one ticket (`origin`, `destination`, `depart_date`, `return_date`). Results are outbound options, priced for the whole round trip.
- `search_multi_city`: prices `legs` (2–6 `{origin, destination, date}` objects) as one ticket on ITA Matrix. Each option's leg 1 flight is listed with the flights it is sold with (`later_legs`), priced for the whole trip. Needs Playwright (`pip install playwright && playwright install chromium`); a search takes 20-60 seconds.
- `search_flights_per_leg`: searches each of `legs` (up to 6) as its own one-way ticket and returns every leg's options plus `cheapest_total`.
- `search_ita_matrix`: searches [ITA Matrix](https://matrix.itasoftware.com) for one ticket covering `legs` (one-way, round trip or multi-city). Each option lists all of its slices. Takes per-leg Matrix `routing`/`extension` codes (e.g. `AS+` for Alaska-marketed flights only), `max_stops`, `cabin`, `currency`, `sales_city`, and `details` (open the N cheapest results for layover minutes, booking classes, fare basis codes and a Google Flights link). It drives Matrix's own page in a headless browser (needs Playwright; `MATRIX_HEADLESS=0` shows the window), so a search takes 20-60 seconds.

### OpenClaw
Add this repo to your skills directory and map `flight_search` to:
`venv/bin/python3 search.py {{from}} {{to}} {{date}}`

## 🌟 Why is this great? (The Advantage)

Most flight search APIs are broken, expensive, or stale. This tool solves the "Google Flights Data Problem":

### 1. 🧠 AI-Native Design
Most scrapers return messy HTML. This tool outputs **clean, structured JSON** specifically optimized for LLM consumption.
*   **Lower Token Cost**: No fluff, just data.
*   **Higher Accuracy**: Agents don't have to hallucinate parsing logic.

### 2. ⚡ The "Impossible" API
Google discontinued their public Flights API in 2018. Developers have been forced to use:
*   **Expensive Aggregators** (Amadeus/Duffel): Cost $0.002+ per request and require KYC.
*   **Slow Selenium Bots**: Break easily and take 10s+ to load.
*   **Stale Data**: Most APIs cache prices for 24 hours.

**This tool hacks the matrix.** It reverse-engineers the Protobuf data stream used by Google's own frontend, giving you **Enterprise-grade speed (ms)** without the Enterprise price tag.

### 3. 🛡️ Local & Private
Runs 100% on your machine (or your agent's container). No third-party server logging your travel plans or selling your search intent data to airlines.

## 🙏 Credits

This skill is a wrapper around the brilliant **[fast-flights](https://github.com/AWeirdDev/flights)** library by **AWeirdDev**.
They did the heavy lifting of reverse-engineering Google's Protobuf format. Go star their repo! ⭐

