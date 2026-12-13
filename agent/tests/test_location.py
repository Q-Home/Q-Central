import unittest
from unittest.mock import Mock, patch
from qbox_agent import location


class AgentLocationTests(unittest.TestCase):
    def setUp(self):
        location._cache, location._next_lookup = None, 0
        self.data = dict(success=True,ip="8.8.8.8",city="Gent",country="Belgium",latitude=51.05,longitude=3.72)

    def tearDown(self):
        location._cache, location._next_lookup = None, 0

    def test_egress_lookup_is_cached_and_never_uses_overlay_ip(self):
        response = Mock(); response.json.return_value = self.data
        with patch.object(location.requests,"get",return_value=response) as get:
            first = location.location_suggestion()
            second = location.location_suggestion()
        self.assertEqual(first,second)
        self.assertEqual(first["source"],"public_ip")
        self.assertEqual(first["ip"],"8.8.8.8")
        get.assert_called_once_with("https://ipwho.is/",timeout=(2,3),allow_redirects=False)
        self.assertNotIn("customer",first)
        self.assertNotIn("site",first)

    def test_disabled_provider_failure_and_invalid_results_are_non_fatal(self):
        with patch.object(location.requests,"get",side_effect=TimeoutError) as get:
            self.assertIsNone(location.location_suggestion(enabled=False))
            get.assert_not_called()
            self.assertIsNone(location.location_suggestion())
            self.assertIsNone(location.location_suggestion())
            get.assert_called_once()
        for fields in ({"success":False},{"ip":"10.0.0.1"},{"latitude":float("nan")},
                       {"longitude":181},{"latitude":None},{"latitude":True}):
            with self.subTest(fields=fields), self.assertRaises((ValueError,TypeError)):
                location.parse_response({**self.data,**fields})

    def test_refresh_can_follow_a_device_moved_to_another_network(self):
        response = Mock(); response.json.return_value = self.data
        with patch.object(location.requests,"get",return_value=response) as get:
            self.assertEqual(location.location_suggestion()["city"],"Gent")
            location._next_lookup = 0
            response.json.return_value = {**self.data,"ip":"1.1.1.1","city":"Brugge"}
            self.assertEqual(location.location_suggestion()["city"],"Brugge")
            self.assertEqual(get.call_count,2)
