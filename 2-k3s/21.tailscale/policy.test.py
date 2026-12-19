import json
from pathlib import Path
import unittest

POLICY = json.loads((Path(__file__).parent / 'policy.json').read_text())
T3_PORT = 'tcp:3773'


def allowed(src, dst, port):
    return any(src in grant['src'] and dst in grant['dst'] and port in grant['ip']
               for grant in POLICY['grants'])


class T3LinkPolicy(unittest.TestCase):
    def test_homelab_reaches_work_t3_only(self):
        self.assertTrue(allowed('t3code-homelab', 't3code-work', T3_PORT))
        self.assertFalse(allowed('t3code-homelab', 't3code-work', 'tcp:22'))

    def test_work_cannot_reach_homelab(self):
        self.assertFalse(allowed('t3code-work', 't3code-homelab', T3_PORT))

    def test_pods_reach_laptop_t3(self):
        self.assertTrue(allowed('tag:t3code', 'spylinux', T3_PORT))

    def test_owner_devices_have_silent_disco(self):
        # The phone and the Pi-hole subnet router both send heartbeats, so both need it.
        self.assertTrue(any('spypsarras@gmail.com' in a['target'] and 'silent-disco' in a.get('attr', [])
                            for a in POLICY.get('nodeAttrs', [])))

    def test_pod_hosts_match_pihole_names(self):
        dns = json.loads((Path(__file__).parents[2] / 'inputs/infra/dns.json').read_text())['address']
        for name in ('t3code-homelab', 't3code-work'):
            self.assertEqual(dns.get(f'{name}.tailea078a.ts.net'), POLICY['hosts'][name])


if __name__ == '__main__':
    unittest.main()
