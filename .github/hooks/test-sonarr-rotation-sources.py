#!/usr/bin/env python3
"""Offline guards against replaying stale bootstrap Sonarr credentials."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TIER = ROOT / "2-k3s/08.servarr"
SERVARR_DBS = ROOT / "2-k3s/06.postgres/databases/servarr.yaml"


def main():
    assert not (TIER / 'postgres-setup-job.yaml').exists()
    assert not (TIER / '_shared/scripts/01-setup-postgres.sh').exists()
    docs = [d for d in yaml.safe_load_all(SERVARR_DBS.read_text()) if d]
    roles = {d['spec']['name']: d['spec'] for d in docs if d['kind'] == 'DatabaseRole'}
    assert set(roles) == {'sonarr', 'radarr', 'prowlarr', 'bazarr', 'jellyseerr', 'lingarr'}
    for spec in roles.values():
        assert 'passwordSecret' not in spec and not spec.get('disablePassword'), 'servarr-postgres owns the passwords'
        assert spec['databaseRoleReclaimPolicy'] == 'retain'
    for d in docs:
        if d['kind'] == 'Database':
            assert d['spec']['databaseReclaimPolicy'] == 'retain'
    deploy = (TIER / '_shared/scripts/deploy.sh').read_text()
    assert 'set -o pipefail' in deploy
    assert 'sops decrypt "$SHARED_DIR/secrets/servarr-postgres.enc.yaml" | kubectl apply -f -' in deploy
    assert 'postgres-secret-generated.yaml' not in deploy
    assert not (TIER / '_shared/secrets/postgres-secret.yaml').exists()
    print('PASS servarr roles are declared without passwords and deploy.sh applies only the encrypted Secret')


if __name__ == '__main__':
    main()
