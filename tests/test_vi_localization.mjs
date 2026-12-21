import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CJK_RE = /[\u4e00-\u9fff]/;
const FORBIDDEN_PUNCT_RE = /[\u00b7\u2014\u2013]/;

// 1. Verify rebuilt shadcn admin.html exists, defaults to vi, and has zero raw middots/dashes in web/src
{
  const html = fs.readFileSync(path.join(ROOT, 'admin.html'), 'utf8');
  assert.match(html, /<html lang="vi"/, 'admin.html must default to lang="vi"');
  assert.match(html, /HadesDev99\/muse2api/, 'admin.html must reference repo');

  const i18nMod = await import(path.join(ROOT, 'web', 'src', 'lib', 'i18n.ts'));
  assert.equal(i18nMod.loadInitialLang(), 'vi', 'default language must be vi');

  // Verify VI dictionary has zero CJK and zero middots/dashes
  const i18nSrc = fs.readFileSync(path.join(ROOT, 'web', 'src', 'lib', 'i18n.ts'), 'utf8');
  const viBlockStart = i18nSrc.indexOf('const VI = {');
  const viBlockEnd = i18nSrc.indexOf('} as const', viBlockStart);
  assert.ok(viBlockStart !== -1 && viBlockEnd !== -1, 'VI dictionary block missing');
  const viBlock = i18nSrc.slice(viBlockStart, viBlockEnd);
  assert.ok(!CJK_RE.test(viBlock), 'CJK leaked into VI dictionary');
  assert.ok(!FORBIDDEN_PUNCT_RE.test(i18nSrc), 'middots or em/en dashes found in i18n.ts');

  // Verify server message translation produces clean VI without CJK or middots/dashes
  const samples = [
    '会话有效 · 自动保活 (VM: RUNNING)',
    '缺少核心 cookie：hatch_sess，该账号可能无法生成',
    '代理已修改，请重新测试',
    '代理配置已保存，账号浏览器状态待测试',
  ];
  for (const s of samples) {
    const out = i18nMod.translateServerMessage(s, 'vi');
    assert.ok(!CJK_RE.test(out), `Server sample did not translate cleanly to vi: ${s} -> ${out}`);
    assert.ok(!FORBIDDEN_PUNCT_RE.test(out), `Forbidden dash/middot in translated output: ${out}`);
  }
}

// 2. Check docs, config, and tools have zero CJK characters
const zeroCjkFiles = [
  '.env.example',
  '.gitignore',
  'Dockerfile',
  'GENERATION_QUEUE.md',
  'README.md',
  'VERSION_REPORTING.md',
  'data/accounts.example.json',
  'deploy/nginx.example.conf',
  'docker-compose.yml',
  'tools/mailtm_otp.py',
];

for (const rel of zeroCjkFiles) {
  const txt = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  assert.ok(!CJK_RE.test(txt), `CJK character found in ${rel}`);
}

// 3. Check guided_login.html inline script syntax, default vi, and zero middots/dashes
{
  const gHtml = fs.readFileSync(path.join(ROOT, 'guided_login.html'), 'utf8');
  const sStart = gHtml.lastIndexOf('<script>') + 8;
  const sEnd = gHtml.lastIndexOf('</script>');
  const gScript = gHtml.slice(sStart, sEnd);
  new Function(gScript);
  assert.match(gHtml, /<html lang="vi">/);
  assert.ok(!FORBIDDEN_PUNCT_RE.test(gHtml), 'Forbidden dash/middot found in guided_login.html');
}

console.log('PASS: Vietnamese localization, zero-dash/middot, syntax, and zero-CJK checks all passed');
