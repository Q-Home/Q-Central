import unittest
from qbox_agent.agent import overlay_heartbeat


class Overlay(unittest.TestCase):
    def test_selection(self):
        net = {"id":"1234567890abcdef","status":"OK","assigned_addresses":["10.121.15.193/16","fd00::2/64"]}
        status = {"node_id":"ABCD123456","networks":[net]}
        self.assertEqual(overlay_heartbeat(status), {"zerotier_network_id":net["id"],
            "zerotier_node_id":"abcd123456","ip_address":"10.121.15.193"})
        status["networks"].append(dict(net,id="0123456789abcdef"))
        self.assertEqual(overlay_heartbeat(status), {})
        self.assertEqual(overlay_heartbeat(status,net["id"])["ip_address"],"10.121.15.193")
        net["status"]="ACCESS_DENIED"
        self.assertEqual(overlay_heartbeat(status,net["id"]), {})
