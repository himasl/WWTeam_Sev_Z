import {defineConfig,devices} from '@playwright/test';
import {mkdtempSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const external=process.env.ZAVOZ_EXTERNAL_TEST==='1';
const dir=process.env.ZAVOZ_TEST_DIR??mkdtempSync(join(tmpdir(),'zavoz-frontend-test-'));
process.env.ZAVOZ_TEST_DIR=dir;
const port=process.env.ZAVOZ_TEST_PORT??'14173';

export default defineConfig({
  testDir:'e2e',
  fullyParallel:false,
  workers:1,
  timeout:90_000,
  use:{
    baseURL:'http://127.0.0.1:'+port,
    viewport:{width:1440,height:900},
    contextOptions:{reducedMotion:'reduce'},
    video:process.env.ZAVOZ_RECORD_DEMO==='1'?'on':'off',
    trace:'off',
    screenshot:'off',
    serviceWorkers:'block',
  },
  projects:[{name:'chromium',use:{...devices['Desktop Chrome'],viewport:{width:1440,height:900},
    launchOptions:{executablePath:process.env.ZAVOZ_CHROMIUM||undefined,
      args:['--no-sandbox','--enable-unsafe-swiftshader','--use-angle=swiftshader']}}}],
  webServer:external?undefined:[
    {command:[
      '${ZAVOZ_PYTHON:-python} -m zavoz.service init-tenants --organization lorp --organization demo_river_b --tenant-tokens "$ZAVOZ_TEST_DIR/roles.json"',
      '${ZAVOZ_PYTHON:-python} -m zavoz.service serve-tenants --port 18765 --tenant-tokens "$ZAVOZ_TEST_DIR/roles.json" --state-dir "$ZAVOZ_TEST_DIR/db"',
    ].join(' && '),cwd:'..',url:'http://127.0.0.1:18765/health',timeout:45000,
      env:{OPENBLAS_NUM_THREADS:'1',OMP_NUM_THREADS:'1',PYTHONDONTWRITEBYTECODE:'1',ZAVOZ_TEST_DIR:dir}},
    {command:'npm run preview -- --port '+port,url:'http://127.0.0.1:'+port,timeout:45000,
      env:{ZAVOZ_BACKEND_PORT:'18765'}},
  ],
});
