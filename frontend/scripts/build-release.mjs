import { execFileSync } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = path.resolve(fileURLToPath(new URL('../', import.meta.url)));
const staging = path.resolve(await mkdtemp(path.join(frontend, '.r52-web-build-')));
const run = (...args) => execFileSync(process.execPath, args, { cwd: frontend, stdio: 'inherit' });

try {
  run('scripts/verify-release.mjs');
  run('node_modules/vue-tsc/bin/vue-tsc.js', '--noEmit');
  run('node_modules/vite/bin/vite.js', 'build', '--configLoader', 'runner', '--outDir', staging);
  run('scripts/publish-entry.mjs', staging);
} finally {
  if (path.dirname(staging) === frontend && path.basename(staging).startsWith('.r52-web-build-')) {
    await rm(staging, { recursive: true, force: true });
  }
}
