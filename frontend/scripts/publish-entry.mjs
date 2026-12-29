import { mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { buildId } from './verify-release.mjs';

const web = fileURLToPath(new URL('../../web/', import.meta.url));
const published = path.join(web, 'flow');
const staged = path.resolve(process.argv[2] || published);
const entry = await readFile(path.join(staged, 'index.html'), 'utf8');
const referenced = [...entry.matchAll(/(?:src|href)="\/flow\/assets\/([^"?#]+)"/g)]
  .map(([, name]) => name);
const bundles = await Promise.all(referenced.map(async (name) => {
  const location = path.resolve(staged, 'assets', name);
  const relative = path.relative(path.join(staged, 'assets'), location);
  if (!relative || path.isAbsolute(relative) || relative.split(path.sep).includes('..')) {
    throw new Error(`构建资源路径无效：${name}`);
  }
  return { name, content: await readFile(location) };
}));
if (!bundles.some(({ name, content }) => name.endsWith('.js') && content.includes(buildId))) {
  throw new Error(`网页入口的脚本未包含当前构建标识 ${buildId}。`);
}

async function writeAtomic(destination, content) {
  const temporary = path.join(path.dirname(destination), `.${path.basename(destination)}-${randomUUID()}.tmp`);
  await mkdir(path.dirname(destination), { recursive: true });
  try {
    await writeFile(temporary, content, { flag: 'wx' });
    await rename(temporary, destination);
  } finally {
    await rm(temporary, { force: true });
  }
}

if (staged !== published) {
  const assets = path.join(staged, 'assets');
  const files = await readdir(assets, { recursive: true, withFileTypes: true });
  for (const file of files.filter(item => item.isFile())) {
    const source = path.join(file.parentPath, file.name);
    const destination = path.join(published, 'assets', path.relative(assets, source));
    const content = await readFile(source);
    const existing = await readFile(destination).catch(error => {
      if (error.code !== 'ENOENT') throw error;
      return null;
    });
    if (existing) {
      if (!existing.equals(content)) throw new Error(`同名网页资源的内容发生变化：${file.name}`);
    } else {
      await writeAtomic(destination, content);
    }
  }
}

await writeAtomic(path.join(published, 'index.html'), entry);
await writeAtomic(path.join(web, 'index.html'), entry);
console.log(`R52 网页入口已发布 ${buildId}`);
