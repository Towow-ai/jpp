import { readFileSync, writeFileSync, mkdirSync, existsSync } from 'node:fs';
import { dirname, resolve, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';

const HERE = dirname(fileURLToPath(import.meta.url));
const [inputArg, outputArg] = process.argv.slice(2);

if (!inputArg || !outputArg) {
  console.error('用法：node build.mjs <frames.json> <输出.html>');
  process.exit(2);
}

const inputPath = resolve(inputArg);
const outputPath = resolve(outputArg);
const data = JSON.parse(readFileSync(inputPath, 'utf8'));
if (data.schema_version !== 'shared-world/1' || !Array.isArray(data.frames)) {
  throw new Error('Expected a shared-world/1 trace with a frames array');
}

const localModules = resolve(HERE, '../../web/node_modules');
const candidates = [process.env.JPP_WEB_NODE_MODULES, localModules].filter(Boolean);
// Reuse dependencies installed in the main checkout when running in a linked worktree.
try {
  const gitPath = flag => execFileSync('git', ['rev-parse', '--path-format=absolute', flag],
    { cwd: HERE, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  candidates.push(join(dirname(gitPath('--git-common-dir')), relative(gitPath('--show-toplevel'), localModules)));
} catch { /* A source archive can use the local dependencies instead. */ }
const modules = candidates.find(dir => existsSync(join(dir, 'three/LICENSE')) && existsSync(join(dir, 'esbuild/package.json')));
if (!modules) throw new Error('Run npm ci in ../../web or supply JPP_WEB_NODE_MODULES');
const requireWeb = createRequire(join(resolve(modules), '../package.json'));
const { build } = requireWeb('esbuild');

const escapedData = JSON.stringify(data).replace(/</g, '\\u003c');
const result = await build({
  entryPoints: [join(HERE, 'src/app.js')],
  bundle: true,
  write: false,
  format: 'iife',
  platform: 'browser',
  target: ['es2020'],
  minify: true,
  nodePaths: [resolve(modules)],
  legalComments: 'inline',
});

const shell = readFileSync(join(HERE, 'src/shell.html'), 'utf8');
const css = readFileSync(join(HERE, 'src/style.css'), 'utf8');
const js = result.outputFiles[0].text.replace(/<\/script/gi, '<\\/script');
const license = readFileSync(join(modules, 'three/LICENSE'), 'utf8');
const html = shell
  .replace('/*__CSS__*/', () => css)
  .replace('/*__DATA__*/', () => 'window.__WORLD_DATA__=JSON.parse(' + JSON.stringify(escapedData) + ');')
  .replace('/*__JS__*/', () => '/* three.js\n' + license + '\n*/\n' + js);

mkdirSync(dirname(outputPath), { recursive: true });
writeFileSync(outputPath, html, 'utf8');
const totalActions = data.frames.reduce((sum, frame) => sum + ((frame.actions || []).length), 0);
console.log('已生成 ' + outputPath + '\n帧 ' + data.frames.length + ' · 动作 ' + totalActions + ' · 输入 ' + inputPath);
