import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const frontend = await readFile(fileURLToPath(new URL('../src/build.ts', import.meta.url)), 'utf8');
const backend = await readFile(fileURLToPath(new URL('../../backend/build_info.py', import.meta.url)), 'utf8');
const ui = frontend.match(/\bBUILD_ID\s*=\s*['"]([^'"]+)['"]/)?.[1];
const api = backend.match(/^BUILD_ID\s*=\s*['"]([^'"]+)['"]/m)?.[1];
if (!ui || !api || ui !== api) {
  console.error(`网页与后台构建标识不一致：网页=${ui || '缺失'}，后台=${api || '缺失'}`);
  process.exit(1);
}
console.log(`网页与后台构建标识一致：${ui}`);
export { api as buildId };
