import subprocess
import unittest
from pathlib import Path

import yaml


class Pilot(unittest.TestCase):
    def test_only_disposable_checks_can_reach_forgejo(self):
        here = Path(__file__).parent
        self.assertIn('checks', yaml.safe_load((here.parent / 'kustomization.yaml').read_text())['resources'])
        rendered = subprocess.check_output(['kustomize', 'build', str(here)])
        resources = {doc['kind']: doc for doc in yaml.safe_load_all(rendered)}
        self.assertEqual(set(resources), {'Namespace', 'ConfigMap', 'NetworkPolicy'})
        ns = resources['Namespace']['metadata']
        self.assertEqual(ns['labels']['pod-security.kubernetes.io/enforce'], 'restricted')
        policy = resources['NetworkPolicy']['spec']
        self.assertEqual(policy['podSelector'], {})
        self.assertEqual(policy['ingress'], [])
        dns, public, forgejo = policy['egress']
        self.assertEqual({p['port'] for p in dns['ports']}, {53})
        self.assertEqual(public['ports'], [{'protocol': 'TCP', 'port': 443}])
        self.assertTrue({'10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
                         '100.64.0.0/10'} <= set(public['to'][0]['ipBlock']['except']))
        self.assertEqual(forgejo['ports'], [{'protocol': 'TCP', 'port': 3000}])
        self.assertEqual(forgejo['to'][0]['podSelector']['matchLabels'], {'app': 'forgejo'})
        job = yaml.safe_load(resources['ConfigMap']['data']['job.yaml'])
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
