"""Pods that take their scripts or pages from a code image (busybox with files under /code, entrypoint cp -R).

The image release checks the image; this checks the GitOps side: the copy runs before every other
container, as a user the consumers can read, into an emptyDir that every consumer mounts read-only,
from an image pinned by digest and pulled with the listed Secret. Spec: repository isolation P3, Part C.
"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
# (manifest, kind, name, repo, copy args, mount volume, pull secret, kustomization)
CONSUMERS = [
    ('2-k3s/20.bread/deployment.yaml', 'Deployment', 'bread', 'bread', ['/code/.', '/html/'], 'html',
     'bread-registry-pull', '2-k3s/20.bread/kustomization.yaml'),
    ('2-k3s/33.paperless/paperless.yaml', 'Deployment', 'paperless', 'paperless-ingest', ['/code/.', '/ingest/'], 'thread-sync',
     'paperless-registry-pull', '2-k3s/33.paperless/kustomization.yaml'),
    ('2-k3s/17.remote-pi/cliproxy/deployment.yaml', 'Deployment', 'cliproxy', 'proxy-runtime', ['/code/cliproxy/.', '/scripts/'], 'scripts',
     'proxy-runtime-registry-pull', '2-k3s/17.remote-pi/kustomization.yaml'),
    ('2-k3s/17.remote-pi/cliproxy/heartbeat-cronjob.yaml', 'CronJob', 'cliproxy-heartbeat', 'proxy-runtime', ['/code/cliproxy/.', '/scripts/'], 'scripts',
     'proxy-runtime-registry-pull', '2-k3s/17.remote-pi/kustomization.yaml'),
    ('2-k3s/17.remote-pi/search-guard/deployment.yaml', 'Deployment', 'search-guard', 'proxy-runtime', ['/code/search-guard/.', '/scripts/'], 'scripts',
     'proxy-runtime-registry-pull', '2-k3s/17.remote-pi/kustomization.yaml'),
]


def resource(path, kind, name):
    docs = [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]
    [doc] = [d for d in docs if d['kind'] == kind and d['metadata']['name'] == name]
    spec = doc['spec']
    return (spec.get('jobTemplate', {}).get('spec', spec))['template']['spec']


class CodeImages(unittest.TestCase):
    def test_consumers(self):
        for path, kind, name, repo, args, volume, secret, kustomization in CONSUMERS:
            with self.subTest(name):
                pod = resource(path, kind, name)
                image = 'git.epaflix.com/homelab/' + repo
                copy = pod['initContainers'][0]
                self.assertEqual((copy['image'], copy['args']), (image, args))
                self.assertNotIn('command', copy)
                self.assertEqual([m['name'] for m in copy['volumeMounts']], [volume])
                sc = copy['securityContext']
                self.assertTrue(sc['readOnlyRootFilesystem'])
                self.assertFalse(sc['allowPrivilegeEscalation'])
                self.assertEqual(sc['capabilities'], {'drop': ['ALL']})
                [vol] = [v for v in pod['volumes'] if v['name'] == volume]
                self.assertIn('emptyDir', vol)
                self.assertIn({'name': secret}, pod['imagePullSecrets'])
                pod_sc = pod.get('securityContext', {})
                copy_uid = sc.get('runAsUser', pod_sc.get('runAsUser'))
                # cp keeps the image's 0644/0755 modes (umask 022), so any consumer UID can read the copy.
                self.assertNotIn(copy_uid, (None, 0))
                consumers = [c for c in pod.get('initContainers', [])[1:] + pod['containers']
                             if any(m['name'] == volume for m in c.get('volumeMounts', []))]
                self.assertTrue(consumers)
                for c in consumers:
                    [mount] = [m for m in c['volumeMounts'] if m['name'] == volume]
                    self.assertTrue(mount.get('readOnly'), c['name'])
                images = yaml.safe_load((ROOT / kustomization).read_text())['images']
                [pin] = [i for i in images if i['name'] == image]
                self.assertRegex(pin['digest'], r'^sha256:[0-9a-f]{64}$')


if __name__ == '__main__':
    unittest.main()
