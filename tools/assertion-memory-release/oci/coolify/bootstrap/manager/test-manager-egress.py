import sys
import unittest
from pathlib import Path
from ipaddress import IPv4Network
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent / 'gitops'))
import manager_egress as e

class ManagerEgressTests(unittest.TestCase):
    def config(self):
        return {'vless_outbound': {'protocol': 'vless', 'settings': {
            'vnext': [{'address':'example.com', 'port':443}]
        }}}

    def test_one_vless_endpoint(self):
        self.assertEqual(e.single_outbound(self.config())[2:], ('example.com',443))

    def test_reject_wrong_provider_or_envelope(self):
        for value in ({}, [], {'vless_outbound':{'protocol':'freedom'}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                e.single_outbound(value)

    def test_invalid_ports(self):
        for port in (-1, True, 0, 65536, '443'):
            c = self.config()
            c['vless_outbound']['settings']['vnext'][0]['port'] = port
            with self.subTest(port=port), self.assertRaises(ValueError):
                e.single_outbound(c)

    def test_reject_multiple_endpoints(self):
        c = self.config()
        c['vless_outbound']['settings']['vnext'].append({'address':'example.org','port':443})
        with self.assertRaises(ValueError):
            e.single_outbound(c)

    @mock.patch.object(e,'ip')
    @mock.patch.object(e,'routes',return_value=[{'dev':'eth0','gateway':'172.17.0.1'}])
    def test_pin_transport_via_existing_gateway(self, _, ip):
        self.assertEqual(e.pin('8.8.4.4','-4'),'eth0')
        ip.assert_called_once_with('-4','route','replace','8.8.4.4/32','via','172.17.0.1','dev','eth0')

    @mock.patch.object(e,'ip')
    @mock.patch.object(e,'routes',return_value=[{'dev':'docker0'}])
    def test_connected_network_stays_local(self, _, ip):
        self.assertEqual(e.pin('172.18.0.1','-4'),'docker0')
        ip.assert_not_called()

    @mock.patch.object(e,'ip')
    @mock.patch.object(e,'routes',return_value=[{'dev':'eth0','gateway':'fd00::1'}])
    def test_remove_direct_ipv6_default(self, _, ip):
        e.remove_defaults('-6')
        ip.assert_called_once_with('-6','route','del','default','via','fd00::1','dev','eth0')

    def test_return_subnets_are_opt_in_and_never_public(self):
        self.assertEqual(e.gateway_return_networks(self.config()), ())
        c = self.config()
        c["gateway_return_cidrs"] = ["198.19.0.0/16", "10.128.0.0/24"]
        self.assertEqual(e.single_outbound(c)[2:], ("example.com", 443))
        self.assertEqual(tuple(map(str, e.gateway_return_networks(c))), tuple(c["gateway_return_cidrs"]))
        for value in ("0.0.0.0/0", "8.8.8.0/24", "198.18.0.0/15", "10.0.0.0/8", "10.128.0.9/24",
                      "2001:4860::/32", ["10.128.0.0/24", "10.128.0.9/32"]):
            c["gateway_return_cidrs"] = value if type(value) is list else [value]
            with self.subTest(value=value), self.assertRaises(ValueError):
                e.gateway_return_networks(c)

    @mock.patch.object(e, "ip")
    @mock.patch.object(e, "routes", return_value=[{"dev":"eth0", "gateway":"192.168.80.1"}])
    def test_pin_gateway_return_at_container_bridge(self, run_route, ip):
        e.pin_gateway_return((IPv4Network("198.19.0.0/16"),),"192.168.80.1")
        run_route.assert_called_once_with("-4","get","198.19.0.1")
        ip.assert_called_once_with("-4","route","replace","198.19.0.0/16","via","192.168.80.1","dev","eth0")

    @mock.patch.object(e, "ip")
    @mock.patch.object(e, "routes", return_value=[{"dev":"docker0"}])
    def test_route_overlap_fails_before_mutation(self, _, ip):
        with self.assertRaises(ValueError):
            e.pin_gateway_return((IPv4Network("172.18.0.0/16"),),"192.168.80.1")
        ip.assert_not_called()


if __name__ == '__main__':
    unittest.main()
