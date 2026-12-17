import unittest
from pathlib import Path

import yaml


class ForgejoIngress(unittest.TestCase):
    def test_machine_protocols_stay_internal_and_use_forgejo_auth(self):
        here = Path(__file__).parent
        routes = {doc['metadata']['name']: doc['spec'] for doc in
                  yaml.safe_load_all((here / 'ingress.yaml').read_text())}
        browser = routes['forgejo-https']['routes'][0]
        self.assertIn('authentik-forwardauth', [m['name'] for m in browser['middlewares']])
        machine = routes['forgejo-token-https']
        self.assertEqual(machine['entryPoints'], ['internal'])
        self.assertEqual(len(machine['routes']), 2)
        token = machine['routes'][0]
        self.assertEqual(token['match'], browser['match'] +
                         ' && (PathRegexp(`^/[^/]+/[^/]+/(info/refs|git-upload-pack|git-receive-pack)$`) || '
                         '(PathPrefix(`/api/v1/`) && HeaderRegexp(`Authorization`, `^(token|[Bb]earer) `)))')
        self.assertGreater(token['priority'], browser['priority'])
        self.assertEqual(token['middlewares'], [{'name': 'security-headers', 'namespace': 'traefik-system'}])
        protocol = machine['routes'][1]
        self.assertEqual(protocol['match'], browser['match'] +
                         ' && (Path(`/v2`) || PathPrefix(`/v2/`) || '
                         '(Method(`POST`) && PathPrefix(`/api/actions/`)))')
        self.assertGreater(protocol['priority'], browser['priority'])
        self.assertEqual(protocol['services'], browser['services'])
        self.assertEqual(protocol['middlewares'], [{'name': 'security-headers',
                                                    'namespace': 'traefik-system'}])
        deploy = yaml.safe_load((here / 'deployment.yaml').read_text())
        env = deploy['spec']['template']['spec']['containers'][0]['env']
        self.assertIn({'name': 'FORGEJO__service__REQUIRE_SIGNIN_VIEW', 'value': 'true'}, env)


if __name__ == '__main__':
    unittest.main()
