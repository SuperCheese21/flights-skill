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

FETCH_MODE = "fallback"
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
        "description": "Search for one-way flights using Google Flights data (Real-time pricing).",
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
            "to see return options too, priced as separate one-way tickets."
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
            "trip. Uses SerpApi while it has searches left, then opens a browser window where "
            "the user may need to solve a CAPTCHA, which can take a few minutes. Compare with "
            "search_flights_per_leg, which prices each flight as a separate one-way ticket."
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
            "connections."
        ),
        "inputSchema": {
            "type": "object",
            "properties": { "legs": LEGS_SCHEMA },
            "required": ["legs"]
        }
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
