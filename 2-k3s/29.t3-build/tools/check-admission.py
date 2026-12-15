#!/usr/bin/env python3
"""Test live admission without creating any Jobs or Secrets."""
import base64
from copy import deepcopy
import json
import subprocess
import sys


NS = 'private-build'


def get(kind, name):
    return json.loads(subprocess.check_output(['kubectl', '-n', NS, 'get', kind, name, '--show-managed-fields', '-o', 'json']))


def probe(doc, case, denial=None):
    result = subprocess.run(['kubectl', 'create', '--dry-run=server', '-f', '-', '-o', 'name'],
                            input=json.dumps(doc).encode(), capture_output=True, timeout=30)
    if denial:
        if not result.returncode or denial.encode() not in result.stderr:
            sys.exit(f'{case}: expected denial by {denial}')
    elif result.returncode:
        sys.exit(f'{case}: expected admission')
    print(f'{case}: {"denied" if denial else "accepted"}')


def checked(policy):
    metadata = policy['metadata']
    status = policy.get('status', {})
    if status.get('observedGeneration') != metadata['generation']:
        return False
    if 'typeChecking' in status:
        return not status['typeChecking'].get('expressionWarnings')
    # Kubernetes 1.36 can drop the empty object when the last warning clears.
    return any(entry.get('manager') == 'validatingadmissionpolicy-status'
               and entry.get('subresource') == 'status'
               and {'f:observedGeneration', 'f:typeChecking'} <= entry.get('fieldsV1', {}).get('f:status', {}).keys()
               for entry in metadata.get('managedFields', []))


def main():
    for name in ['private-build-job', 'private-build-input']:
        policy = get('validatingadmissionpolicy', name)
        if not checked(policy):
            sys.exit(f'{name}: missing or stale type checks, or expression warnings')
    spec = get('cronjob', 'image-build')['spec']['jobTemplate']['spec']
    job = {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'namespace': NS, 'name': 'image-build'},
           'spec': spec}
    probe(job, 'reviewed template')
    for key, value in [('automountServiceAccountToken', True), ('serviceAccountName', 'default'),
                       ('enableServiceLinks', True), ('activeDeadlineSeconds', 3600)]:
        other = deepcopy(job)
        pod = other['spec']['template']['spec']
        if key == 'serviceAccountName':
            pod.pop('serviceAccount', None)
        pod[key] = value
        probe(other, key, 'private-build-job')
    other = deepcopy(job)
    other['spec']['template']['spec']['initContainers'][0]['args'].append('--cache=true')
    probe(other, 'changed builder args', 'private-build-job')
    other = deepcopy(job)
    other['spec']['template']['spec']['volumes'][0]['secret']['secretName'] = 'other'
    probe(other, 'alternate input', 'private-build-job')
    other = deepcopy(job)
    other['spec']['ttlSecondsAfterFinished'] = 600
    probe(other, 'extended retention', 'private-build-job')
    secret = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'namespace': NS, 'name': 'image-context'},
              'type': 'Opaque', 'immutable': True, 'data': {'context.tar.gz': 'YQ=='}}
    probe(secret, 'immutable context')
    probe(dict(secret, immutable=False), 'mutable context', 'private-build-input')
    probe(dict(secret, data={'other': 'YQ=='}), 'wrong key', 'private-build-input')
    # The limit and the next two lengths encode to the same number of characters.
    for size in (870399, 870400, 870401, 870402, 870403):
        data = {'context.tar.gz': base64.b64encode(bytes(size)).decode()}
        probe(dict(secret, data=data), f'context {size}', 'private-build-input' if size > 870400 else None)
    control = deepcopy(secret)
    control['metadata'] = {'namespace': 't3-build-homelab', 'generateName': 'admission-control-'}
    probe(dict(control, immutable=False), 'unrelated namespace')


if __name__ == '__main__':
    main()
