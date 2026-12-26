#!/usr/bin/env python3
"""Allow/deny matrix for the t3-build ServiceAccounts."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT.parent / '11.argocd/apps'
BUILDERS = ('t3-build-homelab',)
ACCOUNT = 'builder'
VERBS = ('get', 'list', 'watch', 'create', 'update', 'patch', 'delete', 'deletecollection')
# Exactly what kubectl needs for t3-build (create, logs -f job/, get job, delete) and t3-run (run --rm -i).
EXPECTED = {(group, resource, verb) for group, resource, verbs in (
    ('', 'pods', ('create', 'get', 'list', 'watch', 'delete')),
    ('', 'pods/log', ('get',)),
    ('', 'pods/attach', ('create',)),
    ('', 'configmaps', ('create', 'get', 'delete')),
    ('', 'secrets', ('create', 'delete')),
    ('batch', 'jobs', ('create', 'get', 'delete'))) for verb in verbs}
RESOURCES = (('', 'pods'), ('', 'pods/log'), ('', 'pods/attach'), ('', 'pods/exec'), ('', 'pods/portforward'),
             ('', 'configmaps'), ('', 'secrets'), ('', 'serviceaccounts'), ('', 'serviceaccounts/token'),
             ('', 'services'), ('', 'events'), ('batch', 'jobs'), ('batch', 'cronjobs'), ('apps', 'deployments'),
             ('apps', 'deployments/scale'), ('rbac.authorization.k8s.io', 'roles'),
             ('rbac.authorization.k8s.io', 'rolebindings'), ('networking.k8s.io', 'networkpolicies'))
PSA = {f'pod-security.kubernetes.io/{mode}': 'baseline' for mode in ('enforce', 'warn', 'audit')}


def allowed(docs, home, verb, group, resource, namespace):
    identity = f'system:serviceaccount:{home}:{ACCOUNT}'
    groups = ('system:serviceaccounts', f'system:serviceaccounts:{home}', 'system:authenticated')
    for binding in docs:
        if binding['kind'] not in ('RoleBinding', 'ClusterRoleBinding'):
            continue
        if binding['kind'] == 'RoleBinding' and binding['metadata'].get('namespace') != namespace:
            continue
        if not any(subject == {'kind': 'ServiceAccount', 'name': ACCOUNT, 'namespace': home}
                   or subject.get('kind') == 'User' and subject.get('name') == identity
                   or subject.get('kind') == 'Group' and subject.get('name') in groups
                   for subject in binding.get('subjects', [])):
            continue
        ref = binding['roleRef']
        for role in docs:
            if role['kind'] != ref['kind'] or role['metadata']['name'] != ref['name']:
                continue
            if role['kind'] == 'Role' and role['metadata'].get('namespace') != binding['metadata'].get('namespace'):
                continue
            for rule in role.get('rules', []):
                if (verb in rule['verbs'] or '*' in rule['verbs']) and \
                        (group in rule['apiGroups'] or '*' in rule['apiGroups']) and \
                        (resource in rule['resources'] or '*' in rule['resources']) and 'resourceNames' not in rule:
                    return True
    return False


class BuilderRbacTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(['kustomize', 'build', str(ROOT)], capture_output=True, text=True, check=True)
        cls.docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def test_exact_matrix_in_own_namespace(self):
        for home, (group, resource), verb in product(BUILDERS, RESOURCES, VERBS):
            with self.subTest(home=home, resource=resource, verb=verb):
                self.assertEqual(allowed(self.docs, home, verb, group, resource, home),
                                 (group, resource, verb) in EXPECTED)

    def test_nothing_in_the_other_builder_namespace_or_anywhere_else(self):
        for home, namespace, (group, resource), verb in product(
                BUILDERS, (*BUILDERS, 't3code-homelab', 't3code-work', 'default', 'kube-system', 'argocd'),
                RESOURCES, VERBS):
            if namespace == home:
                continue
            with self.subTest(home=home, namespace=namespace, resource=resource, verb=verb):
                self.assertFalse(allowed(self.docs, home, verb, group, resource, namespace))
        for home, (group, resource), verb in product(
                BUILDERS, (('', 'nodes'), ('', 'namespaces'), ('', 'persistentvolumes'), ('', 'secrets'),
                           ('rbac.authorization.k8s.io', 'clusterroles')), VERBS):
            with self.subTest(home=home, resource=resource, verb=verb):
                self.assertFalse(allowed(self.docs, home, verb, group, resource, None))

    def test_shape(self):
        for namespace in BUILDERS:
            with self.subTest(namespace=namespace):
                docs = [doc for doc in self.docs if namespace in (doc['metadata'].get('namespace'),
                                                                  doc['metadata']['name'])]
                kinds = sorted((doc['kind'], doc['metadata']['name']) for doc in docs)
                self.assertEqual(kinds, [('ConfigMap', 'kaniko-job'), ('LimitRange', 'builder'),
                                         ('Namespace', namespace), ('NetworkPolicy', 'default-deny'),
                                         ('NetworkPolicy', 'public-egress'), ('ResourceQuota', 'builder'),
                                         ('Role', 'builder'), ('RoleBinding', 'builder'),
                                         ('ServiceAccount', ACCOUNT)])
                (account,) = (doc for doc in docs if doc['kind'] == 'ServiceAccount')
                self.assertIs(account['automountServiceAccountToken'], False)
        original = list(yaml.safe_load_all(subprocess.check_output(['kustomize', 'build', ROOT / 'homelab'])))
        self.assertEqual([d for d in self.docs if d['metadata'].get('namespace', d['metadata']['name'])
                          in BUILDERS], original)

    def test_private_operator_grant(self):
        role, = [d for d in self.docs if d['kind'] == 'Role' and d['metadata']['name'] == 'image-operator']
        binding, = [d for d in self.docs if d['kind'] == 'RoleBinding' and d['metadata']['name'] == 'image-operator']
        for doc in (role, binding):
            self.assertEqual(doc['metadata']['namespace'], 'private-build')
        self.assertEqual(binding['subjects'], [{'kind': 'ServiceAccount', 'name': 'operator',
                                               'namespace': 'private-build-control'}])
        self.assertEqual(binding['roleRef']['kind'], 'Role')
        self.assertEqual(binding['roleRef']['name'], role['metadata']['name'])
        rights = {(group, resource, verb, tuple(rule.get('resourceNames', []))) for rule in role['rules']
                  for group in rule['apiGroups'] for resource in rule['resources'] for verb in rule['verbs']}
        self.assertEqual(rights, {('batch', 'cronjobs', 'get', ('image-build',)),
                                  ('batch', 'jobs', 'get', ('image-build',)), ('batch', 'jobs', 'create', ()),
                                  ('', 'secrets', 'create', ()), ('', 'pods', 'get', ()), ('', 'pods', 'list', ()),
                                  ('', 'pods/portforward', 'get', ()), ('', 'pods/portforward', 'create', ())})

    def test_private_build_has_no_active_workload(self):
        private = [d for d in self.docs if d['metadata'].get('namespace') == 'private-build']
        self.assertEqual(sorted(d['kind'] for d in private), ['ConfigMap', 'CronJob', 'LimitRange',
                         'NetworkPolicy', 'NetworkPolicy', 'ResourceQuota', 'Role', 'Role', 'RoleBinding',
                         'RoleBinding', 'ServiceAccount'])
        self.assertFalse(any(d['kind'] in ('Job', 'Pod', 'Service', 'Ingress', 'IngressRoute')
                             for d in self.docs if d['metadata'].get('namespace') not in BUILDERS))
        cron, = [d for d in private if d['kind'] == 'CronJob']
        self.assertTrue(cron['spec']['suspend'])
        pod = cron['spec']['jobTemplate']['spec']['template']['spec']
        self.assertEqual(pod['serviceAccountName'], 'sandbox')
        self.assertFalse(pod['automountServiceAccountToken'])
        build, prepare = pod['initContainers']
        export, = pod['containers']
        self.assertEqual(prepare['image'], export['image'])
        self.assertEqual(prepare['command'], export['command'] + ['prepare'])
        self.assertEqual(prepare['securityContext']['capabilities'], {'drop': ['ALL']})
        self.assertEqual([m['name'] for m in prepare['volumeMounts'] if not m.get('readOnly')], ['image'])
        self.assertIn('--no-push', build['args'])
        self.assertIn('--oci-layout-path=/out', build['args'])
        self.assertTrue(export['securityContext']['runAsNonRoot'])
        self.assertTrue(all(m['readOnly'] for m in export['volumeMounts']))
        for c in (build, export):
            self.assertRegex(c['image'], r'@sha256:[0-9a-f]{64}$')
        for ns in ['private-build', 'private-build-control']:
            self.assertFalse(allowed(self.docs, BUILDERS[0], 'create', 'batch', 'jobs', ns))

    def rights(self, role):
        return {(group, resource, verb, tuple(rule.get('resourceNames', []))) for rule in role['rules']
                for group in rule['apiGroups'] for resource in rule['resources'] for verb in rule['verbs']}

    def test_release_runner_rights_are_exactly_what_the_tools_call(self):
        subject = [{'kind': 'ServiceAccount', 'name': 'runner', 'namespace': 'release-runner'}]
        named = [d for d in self.docs if d['metadata']['name'] == 'release-runner'
                 and d['kind'] in ('Role', 'RoleBinding', 'ClusterRole', 'ClusterRoleBinding')]
        self.assertEqual(sorted((d['kind'], d['metadata'].get('namespace')) for d in named),
                         [('ClusterRole', None), ('ClusterRoleBinding', None), ('Role', 'private-build'),
                          ('RoleBinding', 'private-build')])
        for binding in (d for d in named if d['kind'].endswith('Binding')):
            self.assertEqual(binding['subjects'], subject)
            self.assertEqual(binding['roleRef']['name'], 'release-runner')
        # No other binding anywhere names the runner.
        self.assertEqual([d['metadata']['name'] for d in self.docs if d['kind'].endswith('RoleBinding')
                          and subject[0] in d.get('subjects', [])], ['release-runner', 'release-runner'])
        role, = [d for d in named if d['kind'] == 'Role']
        expected = {('batch', 'jobs', v) for v in ('create', 'get', 'list')}
        expected |= {('', 'secrets', v) for v in ('create', 'list')} | {('', 'pods', v) for v in ('get', 'list')}
        expected |= {('', 'pods/portforward', v) for v in ('get', 'create')}
        expected |= {('networking.k8s.io', 'networkpolicies', v) for v in ('get', 'list')}
        expected |= {('batch', 'cronjobs', 'get'), ('', 'configmaps', 'get'), ('', 'services', 'list'),
                     ('rbac.authorization.k8s.io', 'roles', 'get'), ('rbac.authorization.k8s.io', 'rolebindings', 'get')}
        self.assertEqual(self.rights(role), {(*right, ()) for right in expected})
        cluster, = [d for d in named if d['kind'] == 'ClusterRole']
        policies = ('private-build-job', 'private-build-input')
        self.assertEqual(self.rights(cluster),
                         {('admissionregistration.k8s.io', kind, 'get', policies)
                          for kind in ('validatingadmissionpolicies', 'validatingadmissionpolicybindings')}
                         | {('', 'namespaces', 'get', ('forgejo-checks',))})

    def test_release_runner_is_single_and_confined(self):
        docs = [d for d in self.docs if d['metadata'].get('namespace') == 'release-runner']
        self.assertEqual(sorted(d['kind'] for d in docs),
                         ['ConfigMap', 'Deployment', 'NetworkPolicy', 'NetworkPolicy', 'ServiceAccount'])
        deployment, = [d for d in docs if d['kind'] == 'Deployment']
        self.assertEqual((deployment['spec']['replicas'], deployment['spec']['strategy']), (1, {'type': 'Recreate'}))
        pod = deployment['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertTrue(pod['securityContext']['runAsNonRoot'])
        runner, = pod['containers']
        mounts = {m['name']: m for m in runner['volumeMounts']}
        self.assertEqual({name for name, m in mounts.items() if not m.get('readOnly')}, {'work', 'tmp'})
        for init in pod['initContainers']:
            self.assertNotIn('api', [m['name'] for m in init['volumeMounts']])
            self.assertFalse({'source-reader', 'sync-source-reader', 'bread-source-reader', 'paperless-ingest-source-reader',
                              'proxy-runtime-source-reader', 'mcp-hub-source-reader', 'gpu-arbiter-source-reader', 'mt-translate-source-reader', 'registry-publisher', 'registry-consumer', 'registration'}
                             & {m['name'] for m in init['volumeMounts']})
        for container in (*pod['initContainers'], runner):
            self.assertRegex(container['image'], r'@sha256:[0-9a-f]{64}$')
            self.assertEqual(container['securityContext'], {'allowPrivilegeEscalation': False,
                             'readOnlyRootFilesystem': True, 'capabilities': {'drop': ['ALL']}})
        volumes = {v['name']: v for v in pod['volumes']}
        self.assertEqual({n for n, v in volumes.items() if 'secret' in v},
                         {'registration', 'tools-reader', 'source-reader', 'sync-source-reader', 'bread-source-reader',
                          'paperless-ingest-source-reader', 'proxy-runtime-source-reader', 'mcp-hub-source-reader', 'gpu-arbiter-source-reader', 'mt-translate-source-reader', 'registry-publisher', 'registry-consumer'})
        env = {e['name']: e['value'] for c in (*pod['initContainers'], runner) for e in c.get('env', [])}
        self.assertRegex(env['TOOLS_COMMIT'], r'^[0-9a-f]{40}$')
        self.assertNotIn('EPAFLIX_CHECKOUT', env)  # the tools then follow branch deployed
        self.assertEqual(env['RELEASE_IDENTITY'], 'system:serviceaccount:release-runner:runner')
        policies = {d['metadata']['name']: d['spec'] for d in docs if d['kind'] == 'NetworkPolicy'}
        self.assertEqual(policies['default-deny'], {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']})
        egress = policies['runner']['egress']
        self.assertEqual(policies['runner']['policyTypes'], ['Egress'])
        self.assertEqual([sorted({p['port'] for p in rule['ports']}) for rule in egress], [[53], [8443], [6443], [443]])
        self.assertEqual([peer['ipBlock']['cidr'] for peer in egress[2]['to']],
                         ['10.0.0.51/32', '10.0.0.52/32', '10.0.0.53/32'])
        self.assertTrue({'10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '100.64.0.0/10'}
                        <= set(egress[3]['to'][0]['ipBlock']['except']))
        script = (ROOT / 'runner/bootstrap.sh').read_text()
        self.assertEqual(subprocess.run(['bash', '-n', str(ROOT / 'runner/bootstrap.sh')]).returncode, 0)
        self.assertEqual(script.count('\nfetch http'), len(__import__('re').findall(r'\nfetch https://\S+ \\\n  [0-9a-f]{64} ', script)))
        self.assertEqual(script.count('\nfetch http'), 3)

    def test_runner_bootstrap_can_run_again_on_the_same_volume(self):
        import os, tempfile
        stubs = {
            'curl': 'while [[ $1 != -o ]]; do shift; done; echo data >"$2"',
            'sha256sum': 'cat >/dev/null',
            'tar': 'while [[ $1 != -C ]]; do shift; done; echo data >"$2/$3"',
            'python3': 'while [[ $1 != --target ]]; do shift; done; mkdir "$2"',
            'install': 'mkdir -p "$(dirname "${@: -1}")"; echo data >"${@: -1}"; chmod 0555 "${@: -1}"',
            'git': 'case " $* " in *" init "*) mkdir -p "${@: -1}/.git";; *" rev-parse "*) echo "$PIN";; esac',
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / 'bin').mkdir()
            for name, body in stubs.items():
                (tmp / 'bin' / name).write_text('#!/usr/bin/env bash\n' + body + '\n')
                (tmp / 'bin' / name).chmod(0o755)
            pin = 'a' * 40
            env = {'PATH': f"{tmp / 'bin'}:{os.environ['PATH']}", 'RUNNER_ROOT': str(tmp / 'root'), 'PIN': pin,
                   'TOOLS_COMMIT': pin}
            for attempt in (1, 2):
                result = subprocess.run(['bash', str(ROOT / 'runner/bootstrap.sh')], env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, (attempt, result.stderr.decode()[-300:]))
                self.assertEqual(sorted(p.name for p in (tmp / 'root/bin').iterdir()),
                                 ['crane', 'kubectl', 'kustomize', 'vault'])
                self.assertFalse((tmp / 'root/dl').exists())
                self.assertEqual((tmp / 'root/bin/kubectl').stat().st_mode & 0o777, 0o555)
            env['PIN'] = 'b' * 40
            self.assertNotEqual(subprocess.run(['bash', str(ROOT / 'runner/bootstrap.sh')], env=env,
                                               capture_output=True).returncode, 0)

    def test_admission_status_after_warning_clears(self):
        checked = runpy.run_path(str(ROOT / 'tools/check-admission.py'))['checked']
        status = {'observedGeneration': 2}
        metadata = {'generation': 2}
        policy = {'metadata': metadata, 'status': status}
        self.assertFalse(checked(policy))
        metadata['managedFields'] = [{'manager': 'validatingadmissionpolicy-status', 'subresource': 'status',
                                      'fieldsV1': {'f:status': {'f:observedGeneration': {}, 'f:typeChecking': {}}}}]
        self.assertTrue(checked(policy))
        status['typeChecking'] = {'expressionWarnings': [{'warning': 'type error'}]}
        self.assertFalse(checked(policy))
        status['typeChecking'] = {}
        self.assertTrue(checked(policy))
        metadata['generation'] = 3
        self.assertFalse(checked(policy))

    def test_admission_is_scoped_and_fails_closed(self):
        policies = {d['metadata']['name']: d['spec'] for d in self.docs if d['kind'] == 'ValidatingAdmissionPolicy'}
        bindings = {d['metadata']['name']: d['spec'] for d in self.docs if d['kind'] == 'ValidatingAdmissionPolicyBinding'}
        self.assertEqual(set(policies), {'private-build-job', 'private-build-input'})
        self.assertEqual(set(bindings), set(policies))
        selector = {'matchLabels': {'kubernetes.io/metadata.name': 'private-build'}}
        for name, policy in policies.items():
            self.assertEqual(policy['failurePolicy'], 'Fail')
            self.assertEqual(policy['matchConstraints']['namespaceSelector'], selector)
            self.assertEqual(bindings[name]['matchResources']['namespaceSelector'], selector)
            self.assertEqual(bindings[name]['validationActions'], ['Deny'])
            self.assertEqual(bindings[name]['policyName'], name)
        self.assertEqual(bindings['private-build-job']['paramRef']['parameterNotFoundAction'], 'Deny')

    def test_namespaces_enforce_baseline_pod_security(self):
        namespaces = {doc['metadata']['name']: doc['metadata'].get('labels', {})
                      for doc in self.docs if doc['kind'] == 'Namespace'}
        self.assertEqual(set(namespaces), {*BUILDERS, 'private-build', 'private-build-control', 'release-runner'})
        for name, labels in namespaces.items():
            with self.subTest(namespace=name):
                level = 'restricted' if name in ('private-build-control', 'release-runner') else 'baseline'
                self.assertTrue(all(labels[k] == level for k in PSA))

    def test_kaniko_template_is_pinned_and_baseline_compatible(self):
        for doc in (doc for doc in self.docs if doc['kind'] == 'ConfigMap' and doc['metadata']['namespace'] in BUILDERS):
            job = yaml.safe_load(doc['data']['kaniko-job.yaml'])
            spec = job['spec']['template']['spec']
            self.assertRegex(spec['containers'][0]['image'],
                             r'^gcr\.io/kaniko-project/executor:v[0-9.]+@sha256:[0-9a-f]{64}$')
            self.assertEqual(job['spec']['activeDeadlineSeconds'], 1800)
            # Baseline forbids host namespaces, hostPath, privileged and added capabilities.
            for key in ('hostNetwork', 'hostPID', 'hostIPC', 'securityContext'):
                self.assertNotIn(key, spec)
            self.assertNotIn('securityContext', spec['containers'][0])
            self.assertEqual({next(k for k in v if k != 'name') for v in spec['volumes']}, {'configMap', 'secret'})

    def test_network_policy_denies_lan_and_allows_public_egress(self):
        work = next(doc for doc in yaml.safe_load_all((ROOT.parent / '13.t3code-work/network-policy.yaml').read_text())
                    if doc['metadata']['name'] == 't3code-runtime')
        for namespace in (*BUILDERS, 'private-build'):
            with self.subTest(namespace=namespace):
                policies = {doc['metadata']['name']: doc['spec'] for doc in self.docs
                            if doc['kind'] == 'NetworkPolicy' and doc['metadata']['namespace'] == namespace}
                self.assertEqual(policies['default-deny'], {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'],
                                                            'ingress': [], 'egress': []})
                public = policies['public-egress']
                self.assertEqual(public['policyTypes'], ['Egress'])
                self.assertEqual(public['egress'][-1], work['spec']['egress'][-1])
                self.assertEqual(len(public['egress']), 2)
                self.assertEqual({p['port'] for p in public['egress'][0]['ports']}, {53})

    def test_argo_app_syncs_and_prunes(self):
        app = next(d for d in yaml.safe_load_all((APPS / 'resources.yaml').read_text()) if d['metadata']['name'] == 't3-build')
        self.assertEqual(app['spec']['source']['path'], '2-k3s/29.t3-build')
        self.assertNotIn('namespace', app['spec']['destination'])
        self.assertEqual(app['spec']['syncPolicy']['automated'], {'prune': True})


if __name__ == '__main__':
    unittest.main()
