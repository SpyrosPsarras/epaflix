#!/usr/bin/env python3
"""The servarr roles and databases CNPG adopts must stay a live no-op: same owners, login kept, passwords left to servarr-postgres."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TIER = ROOT / "2-k3s/08.servarr"
POSTGRES = ROOT / "2-k3s/06.postgres"
ROLES = {'sonarr', 'radarr', 'prowlarr', 'bazarr', 'jellyseerr', 'lingarr'}
DATABASES = {
    'sonarr-main': 'sonarr', 'sonarr-log': 'sonarr',
    'radarr-main': 'radarr', 'radarr-log': 'radarr',
    'prowlarr-main': 'prowlarr', 'prowlarr-log': 'prowlarr',
    'bazarr-main': 'bazarr', 'jellyseerr': 'jellyseerr', 'lingarr-main': 'postgres',
}


def main():
    assert not (TIER / 'postgres-setup-job.yaml').exists()
    assert not (TIER / '_shared/scripts/01-setup-postgres.sh').exists()
    assert not (TIER / '_shared/secrets/postgres-secret-generated.yaml').exists()
    assert 'databases/servarr.yaml' in yaml.safe_load((POSTGRES / 'kustomization.yaml').read_text())['resources']
    docs = [d for d in yaml.safe_load_all((POSTGRES / 'databases/servarr.yaml').read_text()) if d]
    roles = {d['spec']['name']: d['spec'] for d in docs if d['kind'] == 'DatabaseRole'}
    assert set(roles) == ROLES and len(roles) == sum(d['kind'] == 'DatabaseRole' for d in docs)
    for spec in roles.values():
        assert set(spec) == {'cluster', 'name', 'ensure', 'login', 'databaseRoleReclaimPolicy'}, 'passwords stay in servarr-postgres'
        assert spec['cluster'] == {'name': 'postgres-cluster'} and spec['ensure'] == 'present' and spec['login'] is True
        assert spec['databaseRoleReclaimPolicy'] == 'retain'
    databases = {d['spec']['name']: d['spec'] for d in docs if d['kind'] == 'Database'}
    assert len(databases) == sum(d['kind'] == 'Database' for d in docs)
    assert {name: spec['owner'] for name, spec in databases.items()} == DATABASES
    for name, spec in databases.items():
        extra = {'schemas'} if name == 'lingarr-main' else set()
        assert set(spec) == {'cluster', 'name', 'owner', 'ensure', 'databaseReclaimPolicy'} | extra
        assert spec['cluster'] == {'name': 'postgres-cluster'} and spec['ensure'] == 'present'
        assert spec['databaseReclaimPolicy'] == 'retain'
    assert databases['lingarr-main']['schemas'] == [{'name': 'public', 'owner': 'lingarr', 'ensure': 'present'}]
    deploy = (TIER / '_shared/scripts/deploy.sh').read_text()
    assert 'set -o pipefail' in deploy
    assert 'sops decrypt "$SHARED_DIR/secrets/servarr-postgres.enc.yaml" | kubectl apply -f -' in deploy
    assert 'postgres-secret-generated.yaml' not in deploy
    assert not (TIER / '_shared/secrets/postgres-secret.yaml').exists()
    print('PASS servarr roles and databases match the pinned catalog values and leave passwords to servarr-postgres')


if __name__ == '__main__':
    main()
