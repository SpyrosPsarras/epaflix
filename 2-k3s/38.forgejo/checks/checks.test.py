import hashlib
import subprocess
import tempfile
import zipfile
import unittest
from pathlib import Path

import yaml

from unpack import unpack, verify, WHEEL_SHA


class Pilot(unittest.TestCase):
    def test_verified_regular_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.zip'
            for name, mode in [('dir/test', 0o100755), ('../escape', 0o100644),
                               ('/absolute', 0o100644), ('link', 0o120777), ('.git/config', 0o100644)]:
                entry = zipfile.ZipInfo(name)
                entry.external_attr = mode << 16
                with zipfile.ZipFile(source, 'w') as archive:
                    archive.writestr(entry, b'test')
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                if name == 'dir/test':
                    with self.assertRaises(ValueError):
                        unpack(source, 'wrong', root)
                    unpack(source, digest, root)
                    self.assertEqual((root / name).read_bytes(), b'test')
                    self.assertTrue((root / name).stat().st_mode & 0o111)
                else:
                    with self.assertRaises(ValueError):
                        unpack(source, digest, root)
            with self.assertRaises(ValueError):
                verify(source, WHEEL_SHA)
            source.write_bytes(bytes(850 * 1024 + 1))
            with self.assertRaises(ValueError):
                verify(source, hashlib.sha256(source.read_bytes()).hexdigest())

    def test_only_disposable_checks_can_reach_forgejo(self):
        here = Path(__file__).parent
        self.assertIn('checks', yaml.safe_load((here.parent / 'kustomization.yaml').read_text())['resources'])
        rendered = subprocess.check_output(['kustomize', 'build', str(here)])
        docs = list(yaml.safe_load_all(rendered))
        resources = {doc['kind']: doc for doc in docs}
        policies = {d['metadata']['name']: d['spec'] for d in docs if d['kind'] == 'NetworkPolicy'}
        self.assertEqual(set(policies), {'default-deny', 'checks'})
        self.assertEqual(policies['default-deny'], {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']})
        self.assertEqual(set(resources), {'Namespace', 'ConfigMap', 'NetworkPolicy', 'Role', 'RoleBinding'})
        role, binding = resources['Role'], resources['RoleBinding']
        self.assertEqual(binding['subjects'], [{'kind': 'ServiceAccount', 'name': 'runner', 'namespace': 'release-runner'}])
        self.assertEqual((binding['roleRef']['kind'], binding['roleRef']['name']), ('Role', role['metadata']['name']))
        rights = {(g, r, v) for rule in role['rules'] for g in rule['apiGroups'] for r in rule['resources']
                  for v in rule['verbs'] if 'resourceNames' not in rule}
        self.assertEqual(rights, {('batch', 'jobs', 'create'), ('batch', 'jobs', 'get'), ('batch', 'jobs', 'list'),
                                  ('', 'secrets', 'create'), ('', 'secrets', 'get'), ('', 'pods', 'get'),
                                  ('', 'pods', 'list'), ('', 'pods/log', 'get'), ('', 'configmaps', 'get'),
                                  ('networking.k8s.io', 'networkpolicies', 'list')})
        ns = resources['Namespace']['metadata']
        self.assertEqual(ns['labels']['pod-security.kubernetes.io/enforce'], 'restricted')
        policy = policies['checks']
        self.assertEqual(policy['podSelector'], {'matchLabels': {'app': 'forgejo-check'}})
        self.assertEqual(policy['ingress'], [])
        dns, public, forgejo = policy['egress']
        self.assertEqual({p['port'] for p in dns['ports']}, {53})
        self.assertEqual(public['ports'], [{'protocol': 'TCP', 'port': 443}])
        self.assertTrue({'10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
                         '100.64.0.0/10'} <= set(public['to'][0]['ipBlock']['except']))
        self.assertEqual(forgejo['ports'], [{'protocol': 'TCP', 'port': 3000}])
        self.assertEqual(forgejo['to'][0]['podSelector']['matchLabels'], {'app': 'forgejo'})
        job = yaml.safe_load(resources['ConfigMap']['data']['job.yaml'])
        offline = yaml.safe_load(resources['ConfigMap']['data']['offline-job.yaml'])
        template = offline['spec']['template']
        self.assertEqual(template['metadata']['labels'], {'app': 'offline-check'})
        sandbox = template['spec']
        self.assertFalse(sandbox['automountServiceAccountToken'])
        self.assertFalse(sandbox['enableServiceLinks'])
        self.assertEqual(offline['spec']['backoffLimit'], 0)
        self.assertLessEqual(offline['spec']['ttlSecondsAfterFinished'], 3600)
        init, = sandbox['initContainers']
        test, = sandbox['containers']
        self.assertEqual({m['name'] for m in test['volumeMounts']}, {'work', 'tmp'})
        self.assertNotIn('pilot-registration', str(sandbox))
        for c in (init, test):
            self.assertEqual(c['image'], job['spec']['template']['spec']['containers'][0]['image'])
            self.assertTrue(c['securityContext']['readOnlyRootFilesystem'])
            self.assertEqual(c['securityContext']['capabilities']['drop'], ['ALL'])
            self.assertFalse(c['securityContext']['allowPrivilegeEscalation'])
        self.assertEqual(job['metadata']['namespace'], ns['name'])
        self.assertEqual(job['spec']['backoffLimit'], 0)
        pod = job['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['restartPolicy'], 'Never')
        self.assertTrue(pod['securityContext']['runAsNonRoot'])
        self.assertFalse(any('hostPath' in v for v in pod['volumes']))
        for c in pod['initContainers'] + pod['containers']:
            self.assertRegex(c['image'], r'@sha256:[a-f0-9]{64}$')
            self.assertFalse(c['securityContext']['allowPrivilegeEscalation'])
            self.assertEqual(c['securityContext']['capabilities']['drop'], ['ALL'])
        runner, = pod['containers']
        self.assertIn('one-job', runner['args'])
        self.assertIn('--wait', runner['args'])
        ingress = next(yaml.safe_load_all((here.parent / 'network-policy.yaml').read_text()))
        peers = ingress['spec']['ingress'][0]['from']
        self.assertIn({'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': ns['name']}},
                       'podSelector': {'matchLabels': job['spec']['template']['metadata']['labels']}}, peers)


if __name__ == '__main__':
    unittest.main()
