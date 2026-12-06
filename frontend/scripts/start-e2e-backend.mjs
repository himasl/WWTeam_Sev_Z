import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { join, resolve } from 'node:path';

const root = resolve(process.cwd(), '..');
const testDir = process.env.ZAVOZ_TEST_DIR;
if (!testDir) throw new Error('ZAVOZ_TEST_DIR is required');

const candidates = process.env.ZAVOZ_PYTHON
  ? [resolve(process.cwd(), process.env.ZAVOZ_PYTHON)]
  : [
      join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'),
      'python',
      'python3',
    ];
const python = candidates.find(value => value.includes('/') || value.includes('\\') ? existsSync(value) : !!value);
if (!python) throw new Error('Python interpreter not found');

const roles = join(testDir, 'roles.json');
const state = join(testDir, 'db');
const run = spawn(python, [
  '-m', 'zavoz.service', 'init-tenants',
  '--organization', 'lorp',
  '--organization', 'demo_river_b',
  '--tenant-tokens', roles,
], { cwd: root, stdio: 'inherit' });

run.on('exit', code => {
  if (code !== 0) process.exit(code ?? 1);
  const server = spawn(python, [
    '-m', 'zavoz.service', 'serve-tenants',
    '--port', '18765',
    '--tenant-tokens', roles,
    '--state-dir', state,
  ], { cwd: root, stdio: 'inherit' });
  const forward = signal => server.kill(signal);
  process.once('SIGINT', forward);
  process.once('SIGTERM', forward);
  server.on('exit', code => process.exit(code ?? 0));
});
