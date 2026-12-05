"""Verify adoption of a database generated with a trusted unpacked Stage 5.1 build."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from contextlib import closing
from time import monotonic, sleep

from fastapi.testclient import TestClient
from zavoz.service.api import create_app

ROLES = ('dispatcher', 'approver', 'analyst', 'admin')
ORGS = ('lorp', 'demo_river_b')


def token(org, role):
    return f'legacy-source-check-local-only-{org}-{role}'


def auth(org='lorp', role='analyst'):
    return {'Authorization': f'Bearer {token(org, role)}'}


def request(api, method, url, *, role='analyst', expect=200, org='lorp', **options):
    res = api.request(method, url, headers=auth(org, role), **options)
    assert res.status_code == expect, (method, url, res.status_code, res.text[:250])
    return res.json()


def state(db):
    with closing(sqlite3.connect(db)) as connection:
        schema_version = connection.execute('PRAGMA user_version').fetchone()[0]
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        hashes = {}
        for table in sorted(tables - {'sqlite_sequence', 'organization_owner'}):
            stable_rows = connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            hashes[table] = (len(stable_rows), hashlib.sha256(json.dumps(stable_rows, default=str).encode()).hexdigest())
    return schema_version, hashes


def generate(root):
    original = root / 'stage51.sqlite'
    temp_copy = root / 'stage51-copy.sqlite'
    credentials = {token('lorp', role): (f'actor-{role}', role) for role in ROLES}
    prefix = '/api/v1'
    with TestClient(create_app(db_path=original, tokens=credentials)) as api:
        case = request(api, 'GET', prefix+'/corridor/early')
        snap, forecast = case['snapshot_id'], case['forecast_id']
        accepted = request(api, 'POST', prefix+'/runs', role='dispatcher', expect=202, json={'snapshot_id': snap})
        run = accepted['id']
        until = monotonic() + 15
        while monotonic() < until:
            row = request(api, 'GET', prefix+'/runs/'+run)
            if row['status'] != 'running' and row['status'] != 'queued':
                break
            sleep(.025)
        assert row['status'] == 'verified'
        draft = request(api, 'POST', prefix+'/drafts', role='dispatcher', expect=201,
                        json={'run_id': run, 'alternative_id': 'milp'})['id']
        request(api, 'POST', prefix+f'/drafts/{draft}/submit', role='dispatcher')
        decision = request(api, 'POST', prefix+f'/drafts/{draft}/decisions', role='approver',
                           json={'decision': 'approve'})
        assert decision['status'] == 'prototype_approved'
        endpoints = {f'/snapshots/{snap}': 'analyst', f'/forecasts/{forecast}': 'analyst',
                     f'/runs/{run}': 'analyst', f'/runs/{run}/result': 'analyst', f'/runs/{run}/original': 'analyst',
                     f'/runs/{run}/alternatives': 'analyst', f'/runs/{run}/alternatives/milp/verification': 'analyst',
                     f'/drafts/{draft}': 'analyst', '/audit': 'admin'}
        responses = {path: request(api, 'GET', prefix+path, role=role) for path, role in endpoints.items()}
    before = state(original)
    with closing(sqlite3.connect(original)) as src, closing(sqlite3.connect(temp_copy)) as dst:
        assert src.execute("SELECT 1 FROM sqlite_master WHERE name='organization_owner'").fetchone() is None
        src.backup(dst)
    assert state(temp_copy) == before
    (root/'transfer.json').write_text(json.dumps({'endpoints': endpoints, 'responses': responses, 'db_state': before}))


def upgrade(root):
    from zavoz.service.profiles import load_profile
    from zavoz.service.tenancy import create_tenant_app

    original = root / 'stage51.sqlite'
    temp_copy = root / 'stage51-copy.sqlite'
    archive = json.loads((root/'transfer.json').read_text())
    credentials = {token(org, role): (org, f'actor-{role}', role) for org in ORGS for role in ROLES}
    profiles = {org: load_profile(Path('data'), org) for org in ORGS}
    before = state(original)
    lorp = '/organizations/lorp/api/v1'
    other = '/organizations/demo_river_b/api/v1'
    with TestClient(create_tenant_app(profiles, state_dir=root/'organizations', credentials=credentials,
                                      legacy_db=temp_copy)) as api:
        for path, role in archive['endpoints'].items():
            now = request(api, 'GET', lorp+path, role=role)
            assert now == archive['responses'][path], path
            if path != '/audit':
                request(api, 'GET', other+path, role=role, org='demo_river_b', expect=404)
        audit_a = request(api, 'GET', lorp+'/audit', role='admin')['items']
        audit_b = request(api, 'GET', other+'/audit', role='admin', org='demo_river_b')['items']
        assert audit_a and not ({r['ref'] for r in audit_a} & {r['ref'] for r in audit_b})
    after = state(temp_copy)
    assert before == state(original)
    expected_tables = ('runs', 'drafts', 'audit')
    for table in expected_tables:
        assert before[1][table] == after[1][table], table
    report = {'old_code': 'stage5-1/zavoz', 'new_code': 'stage5-2/zavoz-stage5-1',
              'unchanged_api_responses': len(archive['endpoints']),
              'foreign_history_404': len(archive['endpoints']) - 1,
              'old_user_version': before[0], 'adopted_user_version': after[0],
              'old_database_unchanged': True, 'same_rows': {table: after[1][table][0] for table in expected_tables},
              'snapshots_old_and_adopted': [holder[1]['snapshots'][0] for holder in (before, after)],
              'forecasts_old_and_adopted': [holder[1]['forecast_versions'][0] for holder in (before, after)]}
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage51-root", type=Path)
    parser.add_argument("--generate-in", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.generate_in is not None:
        generate(args.generate_in)
    elif args.stage51_root is not None:
        old_root = args.stage51_root.resolve(strict=True)
        if not (old_root / "docs/STAGE5_1_SUMMARY.md").is_file() or (old_root / "zavoz/service/tenancy.py").exists():
            parser.error("use the trusted Stage 5.1 project directory")
        with TemporaryDirectory(prefix="zavoz-legacy-upgrade-") as directory:
            subprocess.run([sys.executable, "-c",
                            "import runpy,sys; sys.argv=[sys.argv[1],'--generate-in',sys.argv[2]];"
                            "runpy.run_path(sys.argv[0],run_name='__main__')",
                            str(Path(__file__).resolve()), directory], cwd=old_root, check=True)
            upgrade(Path(directory))
    else:
        parser.error("--stage51-root is required")
