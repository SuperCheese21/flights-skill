import unittest
from unittest.mock import patch, MagicMock
import sys
import json
import logging
import os
import shutil
import tempfile
import time
import urllib.parse

# Add parent directory to path to import search.py
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import search
import google_block
import ita_matrix

_tmpdir = None
_patches = []


def setUpModule():
    """Keep block records out of the repo, and never open a real Matrix browser in tests."""
    global _tmpdir
    _tmpdir = tempfile.mkdtemp()
    _patches.append(patch.object(google_block, "STATE_FILE", os.path.join(_tmpdir, "block.json")))
    _patches.append(patch.object(
        ita_matrix, "_run", side_effect=AssertionError("tests must mock ITA Matrix")))
    for p in _patches:
        p.start()
    # search.py logs each move to Matrix; keep the test output clean.
    logging.getLogger("search").setLevel(logging.ERROR)


def tearDownModule():
    for p in _patches:
        p.stop()
    shutil.rmtree(_tmpdir, ignore_errors=True)

class TestFlightSearch(unittest.TestCase):

    @patch('search.get_flights')
    def test_search_output(self, mock_get_flights):
        # Mock the Result object
        mock_result = MagicMock()
        mock_result.current_price = "low"
        
        # Mock Flight object
        mock_flight = MagicMock()
        mock_flight.name = "Delta"
        mock_flight.price = "$100"
        mock_flight.duration = "5h"
        mock_flight.departure = "10:00 AM"
        mock_flight.arrival = "3:00 PM"
        mock_flight.stops = 0
        
        mock_result.flights = [mock_flight]
        mock_get_flights.return_value = mock_result
        
        # Capture stdout
        from io import StringIO
        captured_output = StringIO()
        sys.stdout = captured_output
        
        # Run main with args
        sys.argv = ['search.py', 'SFO', 'JFK', '2026-03-01']
        search.main()
        
        sys.stdout = sys.__stdout__
        
        # Verify JSON
        output = json.loads(captured_output.getvalue())
        self.assertEqual(output['current_price'], "low")
        self.assertEqual(output['flights'][0]['name'], "Delta")
        self.assertEqual(len(output['flights']), 1)

    def test_missing_args(self):
        sys.argv = ['search.py']
        from io import StringIO
        captured_output = StringIO()
        sys.stdout = captured_output
        
        search.main()
        sys.stdout = sys.__stdout__
        
        output = json.loads(captured_output.getvalue())
        self.assertIn("error", output)
        self.assertIn("Usage", output['error'])

def _flight(name, price):
    f = MagicMock()
    f.name = name
    f.price = price
    f.duration = "5h"
    f.departure = "10:00 AM"
    f.arrival = "3:00 PM"
    f.stops = 0
    return f


def _result(*flights, current_price="typical"):
    r = MagicMock()
    r.current_price = current_price
    r.flights = list(flights)
    return r


LEGS = [
    {"origin": "sfo", "destination": "LIS", "date": "2026-03-01"},
    {"origin": "LIS", "destination": "FCO", "date": "2026-03-06"},
    {"origin": "FCO", "destination": "SFO", "date": "2026-03-12"},
]


def _serp_item(price, airlines=("TAP Air Portugal",), minutes=665):
    return {
        "flights": [
            {"departure_airport": {"id": "SFO", "time": "2026-03-01 16:35"},
             "arrival_airport": {"id": "LIS", "time": "2026-03-02 11:40"},
             "airline": a, "flight_number": f"TP {238 + i}"}
            for i, a in enumerate(airlines)
        ],
        "total_duration": minutes,
        "price": price,
    }


def _http_response(payload):
    res = MagicMock()
    res.read.return_value = json.dumps(payload).encode()
    res.__enter__.return_value = res
    return res


def _route(search_payload, searches_left=100):
    """urlopen stand-in: Account API answers with the count, search answers with the payload."""
    calls = []

    def fake(req, **kwargs):
        calls.append(req.full_url)
        if "/account.json" in req.full_url:
            return _http_response({"total_searches_left": searches_left})
        if isinstance(search_payload, Exception):
            raise search_payload
        return _http_response(search_payload)
    return fake, calls


BROWSER_RESULT = {"current_price": "typical", "first_leg_flights": [{"name": "TAP", "price": "$900"}]}

# A one-way option as ita_matrix.search returns it.
MATRIX_ONE_WAY_OPTION = {
    "id": "sol1", "name": "American", "carriers": ["AA"], "price": "$743.79",
    "price_value": 743.79, "currency": "USD",
    "slices": [{"origin": "PDX", "destination": "HEL", "departure": "2027-03-05T07:31-08:00",
                "arrival": "2027-03-06T10:45+02:00", "duration": "17h 14m", "duration_min": 1034,
                "stops": ["DFW"], "flights": ["AA2037", "AA9018"], "warnings": ["OVERNIGHT"]}],
}
MATRIX_ROUND_TRIP_OPTION = {
    **MATRIX_ONE_WAY_OPTION,
    "slices": MATRIX_ONE_WAY_OPTION["slices"] + [
        {"origin": "HEL", "destination": "PDX", "departure": "2027-03-26T12:30+02:00",
         "arrival": "2027-03-26T20:46-07:00", "duration": "17h 16m", "duration_min": 1036,
         "stops": ["DFW"], "flights": ["AA9019", "AA2412"], "warnings": []},
    ],
}
BLOCK_PAGE = RuntimeError("No flights found:\n# Verifying your request...\n\nPlease wait while we verify your session.")


@patch.dict(os.environ, {"SERPAPI_API_KEY": "serp_key"})
class TestMultiCity(unittest.TestCase):

    def tearDown(self):
        google_block.clear()

    @patch('search.google_browser.search_multi_city')
    @patch('serpapi.urllib.request.urlopen')
    def test_uses_serpapi_with_all_legs(self, mock_urlopen, mock_browser):
        fake, calls = _route({
            "best_flights": [_serp_item(1450, ("TAP Air Portugal", "ITA Airways"))],
            "other_flights": [_serp_item(980)],
            "price_insights": {"price_level": "low"},
        }, searches_left=42)
        mock_urlopen.side_effect = fake

        out = search.search_multi_city(LEGS)

        mock_browser.assert_not_called()
        self.assertEqual(len(calls), 2)
        self.assertIn("/account.json", calls[0])
        q = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1]).query)
        self.assertEqual(q["engine"], ["google_flights"])
        self.assertEqual(q["type"], ["3"])
        self.assertEqual(q["api_key"], ["serp_key"])
        self.assertEqual(json.loads(q["multi_city_json"][0]), [
            {"departure_id": "SFO", "arrival_id": "LIS", "date": "2026-03-01"},
            {"departure_id": "LIS", "arrival_id": "FCO", "date": "2026-03-06"},
            {"departure_id": "FCO", "arrival_id": "SFO", "date": "2026-03-12"},
        ])

        self.assertEqual(out["source"], "serpapi")
        self.assertEqual(out["serpapi_searches_left"], 41)
        self.assertNotIn("fallback_reason", out)
        self.assertEqual(out["current_price"], "low")
        first = out["first_leg_flights"][0]
        self.assertEqual(first["name"], "TAP Air Portugal, ITA Airways")
        self.assertEqual(first["price"], "$1,450")
        self.assertEqual(first["duration"], "11h 5m")
        self.assertEqual(first["stops"], 1)
        self.assertEqual(first["flights"], ["TP 238", "TP 239"])
        self.assertEqual(out["first_leg_flights"][1]["price"], "$980")

    @patch('search.google_browser.search_multi_city', return_value=BROWSER_RESULT)
    @patch('serpapi.urllib.request.urlopen')
    def test_falls_back_to_browser_when_no_searches_left(self, mock_urlopen, mock_browser):
        fake, calls = _route({"best_flights": []}, searches_left=0)
        mock_urlopen.side_effect = fake

        out = search.search_multi_city(LEGS, limit=5)

        self.assertEqual(len(calls), 1)  # only the free Account API call
        mock_browser.assert_called_once()
        self.assertEqual(mock_browser.call_args.args[0][0], ("SFO", "LIS", "2026-03-01"))
        self.assertEqual(out["source"], "google-browser")
        self.assertIn("no searches left", out["fallback_reason"])
        self.assertEqual(out["first_leg_flights"][0]["price"], "$900")

    @patch('search.google_browser.search_multi_city', return_value=BROWSER_RESULT)
    @patch('serpapi.urllib.request.urlopen')
    def test_falls_back_when_search_reports_out_of_searches(self, mock_urlopen, mock_browser):
        fake, _ = _route({"error": "Your account has run out of searches."}, searches_left=1)
        mock_urlopen.side_effect = fake
        out = search.search_multi_city(LEGS)
        self.assertEqual(out["source"], "google-browser")

    @patch('search.google_browser.search_multi_city')
    @patch('serpapi.urllib.request.urlopen')
    def test_other_serpapi_errors_do_not_open_browser(self, mock_urlopen, mock_browser):
        fake, _ = _route({"error": "Invalid API key."})
        mock_urlopen.side_effect = fake
        with self.assertRaisesRegex(Exception, "Invalid API key"):
            search.search_multi_city(LEGS)
        mock_browser.assert_not_called()

    @patch('search.google_browser.search_multi_city', return_value=BROWSER_RESULT)
    def test_no_key_uses_browser(self, mock_browser):
        with patch.dict(os.environ, {"SERPAPI_API_KEY": ""}):
            out = search.search_multi_city(LEGS)
        self.assertEqual(out["source"], "google-browser")
        self.assertIn("SERPAPI_API_KEY", out["fallback_reason"])

    def test_browser_url_encodes_multi_city(self):
        import google_browser
        from fast_flights import flights_pb2 as PB
        import base64
        url = google_browser.flights_url([("SFO", "LIS", "2026-03-01"), ("LIS", "SFO", "2026-03-08")])
        tfs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["tfs"][0]
        info = PB.Info()
        info.ParseFromString(base64.b64decode(tfs))
        self.assertEqual(info.trip, PB.Trip.MULTI_CITY)
        self.assertEqual([(d.from_flight.airport, d.to_flight.airport) for d in info.data],
                         [("SFO", "LIS"), ("LIS", "SFO")])

    def test_requires_two_legs(self):
        with self.assertRaises(ValueError):
            search.search_multi_city(LEGS[:1])

    def test_rejects_too_many_legs(self):
        with self.assertRaises(ValueError):
            search.search_multi_city(LEGS * 3)

    def test_rejects_out_of_order_dates(self):
        with self.assertRaises(ValueError):
            search.search_multi_city(list(reversed(LEGS)))

    def test_rejects_bad_airport_and_date(self):
        with self.assertRaises(ValueError):
            search.search_multi_city([{"origin": "San Francisco", "destination": "LIS", "date": "2026-03-01"}, LEGS[1]])
        with self.assertRaises(ValueError):
            search.search_multi_city([{"origin": "SFO", "destination": "LIS", "date": "March 1"}, LEGS[1]])


class TestRoundTrip(unittest.TestCase):

    @patch('search.get_flights')
    def test_sends_outbound_and_return_as_round_trip(self, mock_get_flights):
        mock_get_flights.return_value = _result(_flight("TAP", "$980"))

        out = search.search_round_trip("sfo", "lis", "2026-03-01", "2026-03-08")

        kwargs = mock_get_flights.call_args.kwargs
        self.assertEqual(kwargs["trip"], "round-trip")
        sent = [(fd.from_airport, fd.to_airport, fd.date) for fd in kwargs["flight_data"]]
        self.assertEqual(sent, [("SFO", "LIS", "2026-03-01"), ("LIS", "SFO", "2026-03-08")])
        self.assertEqual(out["type"], "round-trip")
        self.assertEqual(out["first_leg_flights"][0]["price"], "$980")

    def test_same_day_return_allowed(self):
        with patch('search.get_flights', return_value=_result()):
            search.search_round_trip("SFO", "LAX", "2026-03-01", "2026-03-01")

    def test_rejects_return_before_departure(self):
        with self.assertRaises(ValueError):
            search.search_round_trip("SFO", "LIS", "2026-03-08", "2026-03-01")


class TestPerLeg(unittest.TestCase):

    @patch('search.get_flights')
    def test_one_way_search_per_leg_with_cheapest_total(self, mock_get_flights):
        mock_get_flights.side_effect = [
            _result(_flight("United", "$800"), _flight("TAP", "$650")),
            _result(_flight("ITA", "$90")),
            _result(_flight("Delta", "$1,020"), _flight("Price unavailable", "Price unavailable")),
        ]

        out = search.search_per_leg(LEGS)

        self.assertEqual(mock_get_flights.call_count, 3)
        for c in mock_get_flights.call_args_list:
            self.assertEqual(c.kwargs["trip"], "one-way")
            self.assertEqual(len(c.kwargs["flight_data"]), 1)
        self.assertEqual([l["cheapest"]["name"] for l in out["legs"]], ["TAP", "ITA", "Delta"])
        self.assertEqual(out["cheapest_total"], 1760)

    def tearDown(self):
        google_block.clear()

    @patch('search.ita_matrix.search', side_effect=Exception("Matrix didn't return results in time."))
    @patch('search.get_flights')
    def test_failed_leg_reports_error_and_no_total(self, mock_get_flights, mock_matrix):
        mock_get_flights.side_effect = [
            _result(_flight("TAP", "$650")),
            RuntimeError("No flights found"),
            _result(_flight("Delta", "$1,020")),
        ]

        out = search.search_per_leg(LEGS)

        self.assertIn("No flights found", out["legs"][1]["error"])
        self.assertIn("ITA Matrix failed too", out["legs"][1]["error"])
        self.assertEqual(out["legs"][2]["cheapest"]["name"], "Delta")
        self.assertEqual(out["legs"][2]["source"], "google-flights")
        self.assertIsNone(out["cheapest_total"])
        # Not a block, so the third leg still went to Google.
        self.assertEqual(mock_get_flights.call_count, 3)

    @patch('search.ita_matrix.search')
    @patch('search.get_flights')
    def test_blocked_leg_moves_later_legs_to_matrix(self, mock_get_flights, mock_matrix):
        mock_get_flights.side_effect = [
            _result(_flight("TAP", "$650")),
            RuntimeError("No flights found:\n# Verifying your request...\n\nPlease wait"),
        ]
        mock_matrix.side_effect = [
            {"options": [MATRIX_ONE_WAY_OPTION]},
            {"options": [{**MATRIX_ONE_WAY_OPTION, "price": "$1,020.00"}]},
        ]

        out = search.search_per_leg(LEGS)

        self.assertEqual(mock_get_flights.call_count, 2)
        self.assertEqual([l["source"] for l in out["legs"]], ["google-flights", "ita-matrix", "ita-matrix"])
        self.assertIn("blocked a recent search", out["legs"][2]["fallback_reason"])
        self.assertEqual(out["cheapest_total"], 650 + 743.79 + 1020)

    def test_parse_price(self):
        self.assertEqual(search.parse_price("$1,234"), 1234)
        self.assertEqual(search.parse_price("€99"), 99)
        self.assertIsNone(search.parse_price("Price unavailable"))
        self.assertIsNone(search.parse_price(None))


class TestCli(unittest.TestCase):

    def _run(self, argv):
        from io import StringIO
        captured = StringIO()
        sys.stdout = captured
        try:
            sys.argv = argv
            search.main()
        finally:
            sys.stdout = sys.__stdout__
        return json.loads(captured.getvalue())

    @patch('search.get_flights')
    def test_round_trip_flag(self, mock_get_flights):
        mock_get_flights.return_value = _result(_flight("TAP", "$980"))
        out = self._run(['search.py', '--round-trip', 'SFO', 'LIS', '2026-03-01', '2026-03-08'])
        self.assertEqual(out["type"], "round-trip")

    def test_round_trip_flag_missing_return(self):
        out = self._run(['search.py', '--round-trip', 'SFO', 'LIS', '2026-03-01'])
        self.assertIn("Usage", out["error"])

    @patch.dict(os.environ, {"SERPAPI_API_KEY": "serp_key"})
    @patch('serpapi.urllib.request.urlopen')
    def test_multi_city_flag(self, mock_urlopen):
        mock_urlopen.side_effect = _route({"best_flights": [_serp_item(700)]})[0]
        out = self._run(['search.py', '--multi-city', 'SFO:LIS:2026-03-01', 'LIS:SFO:2026-03-08'])
        self.assertEqual(out["type"], "multi-city")

    @patch('search.get_flights')
    def test_per_leg_flag(self, mock_get_flights):
        mock_get_flights.return_value = _result(_flight("TAP", "$650"))
        out = self._run(['search.py', '--per-leg', 'SFO:LIS:2026-03-01', 'LIS:SFO:2026-03-08'])
        self.assertEqual(out["cheapest_total"], 1300)

    def test_bad_leg_format(self):
        out = self._run(['search.py', '--per-leg', 'SFO-LIS-2026-03-01'])
        self.assertIn("error", out)


class TestMcpServer(unittest.TestCase):

    def setUp(self):
        import mcp_server
        self.server = mcp_server

    def test_lists_all_tools(self):
        res = self.server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = [t["name"] for t in res["result"]["tools"]]
        self.assertEqual(names, ["search_flights", "search_round_trip", "search_multi_city",
                                 "search_flights_per_leg", "search_ita_matrix"])

    @patch('search.get_flights')
    def test_calls_round_trip_tool(self, mock_get_flights):
        mock_get_flights.return_value = _result(_flight("TAP", "$980"))
        res = self.server.handle_request({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "search_round_trip", "arguments": {
                "origin": "SFO", "destination": "LIS",
                "depart_date": "2026-03-01", "return_date": "2026-03-08",
            }},
        })
        data = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(data["type"], "round-trip")
        self.assertEqual(mock_get_flights.call_args.kwargs["trip"], "round-trip")

    @patch.dict(os.environ, {"SERPAPI_API_KEY": "serp_key"})
    @patch('serpapi.urllib.request.urlopen')
    def test_calls_multi_city_tool(self, mock_urlopen):
        mock_urlopen.side_effect = _route({"best_flights": [_serp_item(700)]})[0]
        res = self.server.handle_request({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "search_multi_city", "arguments": {"legs": LEGS}},
        })
        data = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "serpapi")
        self.assertEqual(data["first_leg_flights"][0]["price"], "$700")

    @patch('search.ita_matrix.search', side_effect=Exception("Matrix didn't return results in time."))
    @patch('search.google_browser.search_multi_city',
           side_effect=google_block.GoogleBlocked("Google showed its unusual-traffic CAPTCHA in the browser."))
    def test_captcha_and_matrix_failure_returns_error(self, mock_browser, mock_matrix):
        self.addCleanup(google_block.clear)
        with patch.dict(os.environ, {"SERPAPI_API_KEY": ""}):
            res = self.server.handle_request({
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {"name": "search_multi_city", "arguments": {"legs": LEGS}},
            })
        self.assertIn("CAPTCHA", res["error"]["message"])
        self.assertIn("ITA Matrix failed too", res["error"]["message"])

    @patch('search.get_flights')
    def test_calls_per_leg_tool(self, mock_get_flights):
        mock_get_flights.return_value = _result(_flight("TAP", "$100"))
        res = self.server.handle_request({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "search_flights_per_leg", "arguments": {"legs": LEGS}},
        })
        data = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(data["cheapest_total"], 300)

    def test_invalid_legs_return_error(self):
        res = self.server.handle_request({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "search_multi_city", "arguments": {"legs": LEGS[:1]}},
        })
        self.assertIn("error", res)


MATRIX_SEARCH = {
    "solutionList": {
        "minPrice": "USD744.00",
        "solutionCount": 2,
        "solutions": [
            {
                "id": "sol1",
                "displayTotal": "USD743.79",
                "itinerary": {
                    "carriers": [{"code": "AA", "shortName": "American"}],
                    "slices": [
                        {"origin": {"code": "PDX"}, "destination": {"code": "HEL"},
                         "departure": "2027-03-05T07:31-08:00", "arrival": "2027-03-06T10:45+02:00",
                         "duration": 1034, "flights": ["AA2037", "AA9018"], "stops": [{"code": "DFW"}],
                         "ext": {"warnings": {"types": ["LONG_LAYOVER", "OVERNIGHT"]}}},
                        {"origin": {"code": "HEL"}, "destination": {"code": "PDX"},
                         "departure": "2027-03-26T12:30+02:00", "arrival": "2027-03-26T20:46-07:00",
                         "duration": 1036, "flights": ["AA9019", "AA2412"], "stops": [{"code": "DFW"}]},
                    ],
                },
            },
            {
                "id": "sol2",
                "displayTotal": "USD1008.29",
                "itinerary": {
                    "carriers": [{"code": "AS", "shortName": "Alaska"}, {"code": "AY", "shortName": "Finnair"}],
                    "slices": [{"origin": {"code": "PDX"}, "destination": {"code": "HEL"},
                                "departure": "2027-03-05T14:51-08:00", "arrival": "2027-03-06T15:20+02:00",
                                "duration": 869, "flights": ["AS1538", "AY2"], "stops": [{"code": "LAX"}]}],
                },
            },
        ],
    },
}

MATRIX_DETAILS = {
    "bookingDetails": {
        "id": "sol1",
        "displayTotal": "USD743.79",
        "itinerary": {"slices": [{
            "origin": {"code": "PDX"}, "destination": {"code": "HEL"},
            "ext": {"warnings": "LONG_LAYOVER,CHANGE_OF_TERMINAL"},
            "segments": [
                {"carrier": {"code": "AA", "shortName": "American"}, "flight": {"number": 2037},
                 "origin": {"code": "PDX"}, "destination": {"code": "DFW"},
                 "departure": "2027-03-05T07:31-08:00", "arrival": "2027-03-05T13:15-06:00", "duration": 224,
                 "bookingInfos": [{"bookingCode": "B", "cabin": "COACH"}],
                 "legs": [{"aircraft": {"shortName": "Airbus A321"}}],
                 "connection": {"duration": 220, "changeOfTerminal": True}},
                {"carrier": {"code": "AA", "shortName": "American"}, "flight": {"number": 9018},
                 "origin": {"code": "DFW"}, "destination": {"code": "HEL"},
                 "departure": "2027-03-05T16:55-06:00", "arrival": "2027-03-06T10:45+02:00", "duration": 590,
                 "bookingInfos": [{"bookingCode": "Q", "cabin": "COACH"}]},
            ],
        }]},
        "tickets": [{"pricings": [{
            "fares": [{"carrier": "AA", "code": "QLN0C0BV", "originCity": "PDX", "destinationCity": "HEL",
                       "bookingInfos": [{"bookingCode": "B"}, {"bookingCode": "Q"}]}],
            "notes": ["No changes may be made to this ticket after purchase."],
        }]}],
    },
}


class TestItaMatrixParsing(unittest.TestCase):

    def test_parse_search_response(self):
        import ita_matrix
        out = ita_matrix.parse_search_response(MATRIX_SEARCH)
        self.assertEqual(out["solution_count"], 2)
        self.assertEqual(out["min_price"], "$744.00")
        first = out["options"][0]
        self.assertEqual(first["price"], "$743.79")
        self.assertEqual(first["price_value"], 743.79)
        self.assertEqual(first["name"], "American")
        self.assertEqual(len(first["slices"]), 2)
        self.assertEqual(first["slices"][0]["stops"], ["DFW"])
        self.assertEqual(first["slices"][0]["duration"], "17h 14m")
        self.assertEqual(first["slices"][0]["warnings"], ["LONG_LAYOVER", "OVERNIGHT"])
        self.assertEqual(first["slices"][1]["warnings"], [])
        self.assertEqual(out["options"][1]["name"], "Alaska, Finnair")

    def test_limit(self):
        import ita_matrix
        self.assertEqual(len(ita_matrix.parse_search_response(MATRIX_SEARCH, limit=1)["options"]), 1)

    def test_error_response_raises(self):
        import ita_matrix
        with self.assertRaises(ita_matrix.MatrixError) as ctx:
            ita_matrix.parse_search_response({"error": {"message": "Illegal COMMAND-LINE prefix", "type": "input"}})
        self.assertIn("Illegal COMMAND-LINE", str(ctx.exception))

    def test_parse_details(self):
        import ita_matrix
        d = ita_matrix.parse_details(MATRIX_DETAILS)
        self.assertEqual(d["id"], "sol1")
        segs = d["slices"][0]["segments"]
        self.assertEqual([s["flight"] for s in segs], ["AA2037", "AA9018"])
        self.assertEqual(segs[0]["layover_min"], 220)
        self.assertTrue(segs[0]["change_of_terminal"])
        self.assertIsNone(segs[1]["layover_min"])
        self.assertEqual(segs[0]["booking_code"], "B")
        self.assertEqual(segs[0]["aircraft"], "Airbus A321")
        self.assertEqual(d["slices"][0]["warnings"], ["LONG_LAYOVER", "CHANGE_OF_TERMINAL"])
        self.assertEqual(d["fares"][0]["fare_basis"], "QLN0C0BV")
        self.assertEqual(d["fares"][0]["booking_codes"], ["B", "Q"])
        self.assertEqual(d["notes"], ["No changes may be made to this ticket after purchase."])

    def test_money_and_dates(self):
        import ita_matrix
        self.assertEqual(ita_matrix.parse_money("USD1,008.29"), ("USD", 1008.29))
        self.assertEqual(ita_matrix.parse_money(None), (None, None))
        self.assertEqual(ita_matrix.format_money("EUR", 12.5), "12.50 EUR")
        self.assertEqual(ita_matrix._date("2027-03-05"), "03/05/2027")

    def test_rejects_bad_options(self):
        import ita_matrix
        with self.assertRaises(ita_matrix.MatrixError):
            ita_matrix.search([("PDX", "LHR", "2027-03-05")], "one-way", max_stops=5)
        with self.assertRaises(ita_matrix.MatrixError):
            ita_matrix.search([("PDX", "LHR", "2027-03-05")], "one-way", cabin="steerage")


MATRIX_RESULT = {"solution_count": 1, "min_price": "$744.00", "options": []}


class TestItaMatrixSearch(unittest.TestCase):

    @patch('search.ita_matrix.search', return_value=MATRIX_RESULT)
    def test_infers_trip_type(self, mock_search):
        search.search_ita_matrix([{"origin": "PDX", "destination": "HEL", "date": "2027-03-05"}])
        self.assertEqual(mock_search.call_args.args[1], "one-way")
        out = search.search_ita_matrix([
            {"origin": "PDX", "destination": "HEL", "date": "2027-03-05"},
            {"origin": "HEL", "destination": "PDX", "date": "2027-03-26"},
        ])
        self.assertEqual(out["trip"], "round-trip")
        self.assertEqual(out["type"], "ita-matrix")
        search.search_ita_matrix([
            {"origin": "PDX", "destination": "LHR", "date": "2027-03-05"},
            {"origin": "FCO", "destination": "PDX", "date": "2027-03-26"},
        ])
        self.assertEqual(mock_search.call_args.args[1], "multi-city")

    @patch('search.ita_matrix.search', return_value=MATRIX_RESULT)
    def test_passes_routing_extension_and_options(self, mock_search):
        out = search.search_ita_matrix(
            [{"origin": "pdx", "destination": "lhr", "date": "2027-03-05", "routing": " AS+ "},
             {"origin": "LHR", "destination": "PDX", "date": "2027-03-26", "extension": "-CODESHARE"}],
            max_stops=1, details=2, limit=5,
        )
        args, kwargs = mock_search.call_args
        self.assertEqual(args[0], [("PDX", "LHR", "2027-03-05"), ("LHR", "PDX", "2027-03-26")])
        self.assertEqual(kwargs["routing"], ["AS+", ""])
        self.assertEqual(kwargs["ext"], ["", "-CODESHARE"])
        self.assertEqual(kwargs["max_stops"], 1)
        self.assertEqual(kwargs["details"], 2)
        self.assertEqual(kwargs["currency"], "USD")
        self.assertEqual(out["legs"][0]["routing"], "AS+")
        self.assertNotIn("routing", out["legs"][1])

    def test_rejects_mismatched_trip(self):
        legs = [{"origin": "PDX", "destination": "LHR", "date": "2027-03-05"},
                {"origin": "FCO", "destination": "PDX", "date": "2027-03-26"}]
        with self.assertRaises(ValueError):
            search.search_ita_matrix(legs, trip="round-trip")
        with self.assertRaises(ValueError):
            search.search_ita_matrix(legs, trip="one-way")
        with self.assertRaises(ValueError):
            search.search_ita_matrix(legs[:1], trip="multi-city")
        with self.assertRaises(ValueError):
            search.search_ita_matrix(legs, trip="open-jaw")

    @patch('search.ita_matrix.search', return_value=MATRIX_RESULT)
    def test_cli_flag(self, mock_search):
        from io import StringIO
        captured = StringIO()
        sys.stdout = captured
        sys.argv = ['search.py', '--matrix', '--details=2', '--max-stops=1',
                    'PDX:HEL:2027-03-05', 'HEL:PDX:2027-03-26']
        search.main()
        sys.stdout = sys.__stdout__
        out = json.loads(captured.getvalue())
        self.assertEqual(out["trip"], "round-trip")
        self.assertEqual(mock_search.call_args.kwargs["details"], 2)
        self.assertEqual(mock_search.call_args.kwargs["max_stops"], 1)

    @patch('search.ita_matrix.search', return_value=MATRIX_RESULT)
    def test_mcp_tool(self, mock_search):
        import mcp_server
        res = mcp_server.handle_request({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "search_ita_matrix", "arguments": {
                "legs": [{"origin": "PDX", "destination": "HEL", "date": "2027-03-05", "routing": "AS+"}],
                "details": 1,
            }},
        })
        data = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(data["trip"], "one-way")
        self.assertEqual(mock_search.call_args.kwargs["routing"], ["AS+"])
        self.assertEqual(mock_search.call_args.kwargs["limit"], mcp_server.RESULT_LIMIT)

    @patch('search.ita_matrix.search', side_effect=Exception("Matrix didn't return results in time."))
    def test_mcp_tool_error(self, mock_search):
        import mcp_server
        res = mcp_server.handle_request({
            "jsonrpc": "2.0", "id": 8, "method": "tools/call",
            "params": {"name": "search_ita_matrix", "arguments": {
                "legs": [{"origin": "PDX", "destination": "HEL", "date": "2027-03-05"}]}},
        })
        self.assertIn("in time", res["error"]["message"])


class TestGoogleFallback(unittest.TestCase):

    def tearDown(self):
        google_block.clear()

    @patch('search.ita_matrix.search', return_value={"options": [MATRIX_ONE_WAY_OPTION]})
    @patch('search.get_flights', side_effect=BLOCK_PAGE)
    def test_block_page_uses_matrix_and_is_remembered(self, mock_get_flights, mock_matrix):
        out = search.search_one_way("pdx", "HEL", "2027-03-05", limit=5)

        self.assertEqual(out["source"], "ita-matrix")
        self.assertIn("blocking automated searches", out["fallback_reason"])
        self.assertIn("Verifying your request", out["fallback_reason"])
        self.assertEqual(mock_matrix.call_args.args, ([("PDX", "HEL", "2027-03-05")], "one-way"))
        self.assertEqual(mock_matrix.call_args.kwargs["limit"], 5)
        f = out["flights"][0]
        self.assertEqual(f["name"], "American")
        self.assertEqual(f["price"], "$743.79")
        self.assertEqual(f["departure"], "7:31 AM on Fri, Mar 5")
        self.assertEqual(f["arrival"], "10:45 AM on Sat, Mar 6")
        self.assertEqual(f["duration"], "17 hr 14 min")
        self.assertEqual(f["stops"], 1)
        self.assertEqual(f["connections"], ["DFW"])
        self.assertEqual(f["flight_numbers"], ["AA2037", "AA9018"])
        self.assertEqual(f["warnings"], ["OVERNIGHT"])
        self.assertIsNotNone(google_block.active())

        # While the block is remembered, Google isn't asked again.
        out = search.search_one_way("PDX", "HEL", "2027-03-06")
        self.assertEqual(mock_get_flights.call_count, 1)
        self.assertEqual(out["source"], "ita-matrix")
        self.assertIn("blocked a recent search", out["fallback_reason"])

    @patch('search.ita_matrix.search')
    @patch('search.get_flights', return_value=_result(_flight("Delta", "$700")))
    def test_google_tried_again_after_wait(self, mock_get_flights, mock_matrix):
        google_block.record("earlier block", now=time.time() - 2 * 60 * 60)
        self.assertIsNone(google_block.active())

        out = search.search_one_way("PDX", "HEL", "2027-03-05")

        self.assertEqual(out["source"], "google-flights")
        self.assertNotIn("fallback_reason", out)
        mock_matrix.assert_not_called()
        self.assertFalse(os.path.exists(google_block.STATE_FILE))

    @patch('search.ita_matrix.search', return_value={"options": [MATRIX_ONE_WAY_OPTION]})
    @patch('search.get_flights', side_effect=RuntimeError("No flights found:\n# Some other page"))
    def test_other_failure_uses_matrix_without_remembering(self, mock_get_flights, mock_matrix):
        out = search.search_one_way("PDX", "HEL", "2027-03-05")
        self.assertEqual(out["source"], "ita-matrix")
        self.assertIn("search failed", out["fallback_reason"])
        self.assertIsNone(google_block.active())

    @patch('search.ita_matrix.search', return_value={"options": [MATRIX_ROUND_TRIP_OPTION]})
    @patch('search.get_flights', side_effect=AssertionError("429 Result: Too Many Requests"))
    def test_round_trip_matrix_lists_return(self, mock_get_flights, mock_matrix):
        out = search.search_round_trip("PDX", "HEL", "2027-03-05", "2027-03-26")

        self.assertEqual(out["type"], "round-trip")
        self.assertEqual(out["source"], "ita-matrix")
        self.assertEqual(mock_matrix.call_args.args[1], "round-trip")
        self.assertEqual(mock_matrix.call_args.args[0][1], ("HEL", "PDX", "2027-03-26"))
        ret = out["first_leg_flights"][0]["later_legs"][0]
        self.assertEqual((ret["origin"], ret["destination"]), ("HEL", "PDX"))
        self.assertEqual(ret["departure"], "12:30 PM on Fri, Mar 26")
        self.assertEqual(ret["flight_numbers"], ["AA9019", "AA2412"])
        self.assertNotIn("warnings", ret)
        self.assertIn("later_legs", out["note"])
        self.assertIsNotNone(google_block.active())

    @patch('search.ita_matrix.search', return_value={"options": [MATRIX_ROUND_TRIP_OPTION]})
    @patch('search.google_browser.search_multi_city',
           side_effect=google_block.GoogleBlocked("Google showed its unusual-traffic CAPTCHA in the browser."))
    def test_multi_city_captcha_uses_matrix(self, mock_browser, mock_matrix):
        with patch.dict(os.environ, {"SERPAPI_API_KEY": ""}):
            out = search.search_multi_city(LEGS)
            self.assertEqual(out["source"], "ita-matrix")
            self.assertIn("SERPAPI_API_KEY", out["fallback_reason"])
            self.assertIn("CAPTCHA", out["fallback_reason"])
            self.assertEqual(mock_matrix.call_args.args[1], "multi-city")
            self.assertEqual(len(mock_matrix.call_args.args[0]), 3)

            # The next multi-city search doesn't open the browser while the block is remembered.
            search.search_multi_city(LEGS)
        mock_browser.assert_called_once()
        self.assertEqual(mock_matrix.call_count, 2)

    @patch('search.ita_matrix.search')
    @patch('search.get_flights')
    def test_bad_input_searches_neither(self, mock_get_flights, mock_matrix):
        with self.assertRaises(ValueError):
            search.search_one_way("SF", "HEL", "2027-03-05")
        mock_get_flights.assert_not_called()
        mock_matrix.assert_not_called()

    @patch('search.ita_matrix.search', return_value={"options": [MATRIX_ONE_WAY_OPTION]})
    @patch('search.get_flights', side_effect=BLOCK_PAGE)
    def test_mcp_search_flights_falls_back(self, mock_get_flights, mock_matrix):
        import mcp_server
        res = mcp_server.handle_request({
            "jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "search_flights", "arguments": {
                "origin": "PDX", "destination": "HEL", "date": "2027-03-05"}},
        })
        data = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "ita-matrix")
        self.assertEqual(data["flights"][0]["price"], "$743.79")
        self.assertEqual(mock_get_flights.call_args.kwargs["fetch_mode"], "common")

    def test_is_block(self):
        self.assertTrue(google_block.is_block(BLOCK_PAGE))
        self.assertTrue(google_block.is_block(AssertionError("429 Result: Too Many Requests")))
        self.assertTrue(google_block.is_block(AssertionError("403 Result: Forbidden")))
        self.assertTrue(google_block.is_block(RuntimeError("Our systems have detected unusual traffic")))
        self.assertTrue(google_block.is_block(google_block.GoogleBlocked("x")))
        self.assertFalse(google_block.is_block(RuntimeError("No flights found:\n# Flights")))
        self.assertFalse(google_block.is_block(AssertionError("500 Result: Server Error")))

    def test_wait_doubles_and_resets(self):
        t0 = 1_800_000_000
        first = google_block.record("a", now=t0)
        self.assertEqual(first["until"], t0 + 30 * 60)
        second = google_block.record("b", now=first["until"] + 1)
        self.assertEqual(second["strikes"], 2)
        self.assertEqual(second["until"] - (first["until"] + 1), 60 * 60)
        self.assertIsNotNone(google_block.active(now=second["until"] - 1))
        self.assertIsNone(google_block.active(now=second["until"]))
        later = google_block.record("c", now=second["until"] + 3 * 24 * 60 * 60)
        self.assertEqual(later["strikes"], 1)
        many = None
        for i in range(10):
            many = google_block.record("d", now=later["until"] + i)
        self.assertEqual(many["until"] - (later["until"] + 9), google_block.MAX_COOLDOWN_MIN * 60)

    def test_unreadable_record_counts_as_no_block(self):
        with open(google_block.STATE_FILE, "w") as f:
            f.write("not json")
        self.assertIsNone(google_block.active())


if __name__ == '__main__':
    unittest.main()
