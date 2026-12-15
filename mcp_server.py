import sys
import json
import logging
import os
import search

# Configure logging to file since stdout is used for protocol.
# Anchor to this script's directory so the log doesn't land in whatever
# project the MCP client happens to be running from.
logging.basicConfig(
    filename=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mcp_server.log'),
    level=logging.INFO,
)

# Ask Google Flights directly. When Google blocks or the search fails, search.py moves it to ITA
# Matrix. (fast-flights' "fallback" mode would first send the query to try.playwright.tech, which
# now refuses every request, and would hide Google's block page from search.py.)
FETCH_MODE = "common"
RESULT_LIMIT = 10

LEGS_SCHEMA = {
    "type": "array",
    "description": "Flights in travel order (at most 6).",
    "minItems": 1,
    "maxItems": search.MAX_LEGS,
    "items": {
        "type": "object",
        "properties": {
            "origin": { "type": "string", "description": "Origin Airport Code (e.g. SFO)" },
            "destination": { "type": "string", "description": "Destination Airport Code (e.g. LIS)" },
            "date": { "type": "string", "description": "Date in YYYY-MM-DD format" }
        },
        "required": ["origin", "destination", "date"]
    }
}

TOOLS = [
    {
        "name": "search_flights",
        "description": (
            "Search for one-way flights on Google Flights (real-time pricing). If Google is "
            "blocking automated searches, searches ITA Matrix instead (about 20-60 seconds) and "
            "says so in source and fallback_reason."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": { "type": "string", "description": "Origin Airport Code (e.g. SFO)" },
                "destination": { "type": "string", "description": "Destination Airport Code (e.g. JFK)" },
                "date": { "type": "string", "description": "Date in YYYY-MM-DD format" }
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
        "name": "search_round_trip",
        "description": (
            "Price a round trip as ONE ticket on Google Flights. Google returns outbound options "
            "only; each price is the total for the whole round trip. Use search_flights_per_leg "
            "to see return options too, priced as separate one-way tickets. If Google is blocking "
            "automated searches, uses ITA Matrix instead, whose options also list the return "
            "flights (later_legs)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": { "type": "string", "description": "Origin Airport Code (e.g. SFO)" },
                "destination": { "type": "string", "description": "Destination Airport Code (e.g. JFK)" },
                "depart_date": { "type": "string", "description": "Outbound date in YYYY-MM-DD format" },
                "return_date": { "type": "string", "description": "Return date in YYYY-MM-DD format" }
            },
            "required": ["origin", "destination", "depart_date", "return_date"]
        }
    },
    {
        "name": "search_multi_city",
        "description": (
            "Price a multi-city itinerary (2-6 flights) as ONE ticket on Google Flights. "
            "Returns options for the first flight only; each price is the total for the whole "
            "trip. Uses SerpApi while it has searches left, then Google Flights in a browser "
            "window; if Google is blocking (a CAPTCHA), uses ITA Matrix instead, whose options "
            "list every flight (later_legs). Compare with search_flights_per_leg, which prices "
            "each flight as a separate one-way ticket."
        ),
        "inputSchema": {
            "type": "object",
            "properties": { "legs": { **LEGS_SCHEMA, "minItems": 2 } },
            "required": ["legs"]
        }
    },
    {
        "name": "search_flights_per_leg",
        "description": (
            "Search each flight of an itinerary as its own one-way ticket and return the options "
            "for every leg plus the sum of the cheapest fare on each. Separate tickets are often "
            "priced differently from one multi-city ticket and are not protected against missed "
            "connections. Legs that Google blocks are searched on ITA Matrix instead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": { "legs": LEGS_SCHEMA },
            "required": ["legs"]
        }
    },
    {
        "name": "search_ita_matrix",
        "description": (
            "Search ITA Matrix (matrix.itasoftware.com) for one ticket covering the whole trip: "
            "one-way (1 leg), round trip (2 legs, the second the reverse of the first) or multi-city "
            "(2-6 legs). Unlike Google Flights results, every option lists all of its slices "
            "(outbound and return) with times and connection airports. Supports Matrix routing codes "
            "(e.g. 'AS+' = Alaska-marketed flights only, 'N' = nonstop) and extension codes per leg. "
            "Set details to open the cheapest N results for layover minutes, booking classes, fare "
            "basis codes, fare notes and a Google Flights link to that exact itinerary. Runs Matrix's "
            "own page in a browser, so it takes about 20-60 seconds, plus ~5 seconds per detail."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "legs": {
                    **LEGS_SCHEMA,
                    "items": {
                        **LEGS_SCHEMA["items"],
                        "properties": {
                            **LEGS_SCHEMA["items"]["properties"],
                            "routing": {"type": "string", "description": "Matrix routing codes for this leg (optional)"},
                            "extension": {"type": "string", "description": "Matrix extension codes for this leg (optional)"},
                        },
                    },
                },
                "trip": {
                    "type": "string", "enum": ["one-way", "round-trip", "multi-city"],
                    "description": "Defaults to one-way for 1 leg, round-trip for an out-and-back pair, else multi-city.",
                },
                "max_stops": {"type": "integer", "enum": [0, 1, 2], "description": "Stops per slice (default: no limit)."},
                "cabin": {"type": "string", "enum": ["economy", "premium", "business", "first"], "description": "Default economy."},
                "currency": {"type": "string", "description": "Currency code, default USD."},
                "sales_city": {"type": "string", "description": "Point-of-sale city code (default: the origin city)."},
                "details": {"type": "integer", "minimum": 0, "maximum": 10, "description": "Open this many of the cheapest results for segment details (default 0)."},
            },
            "required": ["legs"],
        },
    },
]


def search_logic(origin, dest, date):
    logging.info(f"Searching: {origin} -> {dest} on {date}")
    try:
        return search.search_one_way(origin, dest, date, limit=RESULT_LIMIT, fetch_mode=FETCH_MODE)
    except Exception as e:
        logging.error(f"Search failed: {e}")
        raise e


def round_trip_logic(origin, dest, depart_date, return_date):
    logging.info(f"Round-trip search: {origin} <-> {dest} {depart_date} / {return_date}")
    try:
        return search.search_round_trip(
            origin, dest, depart_date, return_date, limit=RESULT_LIMIT, fetch_mode=FETCH_MODE
        )
    except Exception as e:
        logging.error(f"Round-trip search failed: {e}")
        raise e


def multi_city_logic(legs):
    logging.info(f"Multi-city search: {legs}")
    try:
        return search.search_multi_city(legs, limit=RESULT_LIMIT, fetch_mode=FETCH_MODE)
    except Exception as e:
        logging.error(f"Multi-city search failed: {e}")
        raise e


def matrix_logic(args):
    logging.info(f"ITA Matrix search: {args}")
    return search.search_ita_matrix(
        args.get("legs"),
        trip=args.get("trip"),
        max_stops=args.get("max_stops"),
        cabin=args.get("cabin") or "economy",
        currency=args.get("currency") or "USD",
        sales_city=args.get("sales_city"),
        details=args.get("details") or 0,
        limit=RESULT_LIMIT,
    )


def per_leg_logic(legs):
    logging.info(f"Per-leg search: {legs}")
    return search.search_per_leg(legs, limit=RESULT_LIMIT, fetch_mode=FETCH_MODE)


TOOL_HANDLERS = {
    "search_flights": lambda a: search_logic(a.get("origin"), a.get("destination"), a.get("date")),
    "search_round_trip": lambda a: round_trip_logic(
        a.get("origin"), a.get("destination"), a.get("depart_date"), a.get("return_date")
    ),
    "search_multi_city": lambda a: multi_city_logic(a.get("legs")),
    "search_flights_per_leg": lambda a: per_leg_logic(a.get("legs")),
    "search_ita_matrix": matrix_logic,
}

def handle_request(req):
    method = req.get("method")
    msg_id = req.get("id")
    
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": { "tools": {} },
                "serverInfo": { "name": "flights-skill", "version": "1.0.0" }
            }
        }
    
    if method == "notifications/initialized":
        # Client confirming initialization. No response needed.
        return None
        
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "tools": TOOLS
            }
        }
        
    if method == "tools/call":
        params = req.get("params", {})
        handler = TOOL_HANDLERS.get(params.get("name"))
        if handler:
            args = params.get("arguments", {})
            try:
                data = handler(args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{ "type": "text", "text": json.dumps(data, indent=2) }]
                    }
                }
            except Exception as e:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": { "code": -32000, "message": str(e) }
                }
        else:
             return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": { "code": -32601, "message": "Method not found" }
            }

    # Default for unknown methods (ping etc)
    # MCP requires ignoring notifications, but replying error to requests
    if msg_id is not None:
         return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": { "code": -32601, "message": "Method not found or not implemented" }
        }
    return None

def main():
    while True:
        try:
            line = sys.stdin.readline()
            if not line: break
            
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue
                
            res = handle_request(req)
            if res:
                print(json.dumps(res))
                sys.stdout.flush()
                
        except Exception as e:
            logging.critical(f"Critical Loop Error: {e}")

if __name__ == "__main__":
    main()
