import unittest
from unittest.mock import patch, MagicMock
import sys
import json
import os
import urllib.parse

# Add parent directory to path to import search.py
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import search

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


@patch.dict(os.environ, {"SERPAPI_API_KEY": "serp_key"})
class TestMultiCity(unittest.TestCase):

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

    @patch('search.get_flights')
    def test_failed_leg_reports_error_and_no_total(self, mock_get_flights):
        mock_get_flights.side_effect = [
            _result(_flight("TAP", "$650")),
            RuntimeError("No flights found"),
            _result(_flight("Delta", "$1,020")),
        ]

        out = search.search_per_leg(LEGS)

        self.assertEqual(out["legs"][1]["error"], "No flights found")
        self.assertEqual(out["legs"][2]["cheapest"]["name"], "Delta")
        self.assertIsNone(out["cheapest_total"])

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
        self.assertEqual(names, ["search_flights", "search_round_trip", "search_multi_city", "search_flights_per_leg"])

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

    @patch('search.google_browser.search_multi_city',
           side_effect=Exception("Google showed a CAPTCHA in the browser window and it wasn't solved within 5 minutes."))
    def test_browser_timeout_returns_error(self, mock_browser):
        with patch.dict(os.environ, {"SERPAPI_API_KEY": ""}):
            res = self.server.handle_request({
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {"name": "search_multi_city", "arguments": {"legs": LEGS}},
            })
        self.assertIn("CAPTCHA", res["error"]["message"])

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


if __name__ == '__main__':
    unittest.main()
