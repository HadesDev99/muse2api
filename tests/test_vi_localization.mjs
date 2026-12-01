import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CJK_RE = /[\u4e00-\u9fff]/;

// 1. Check admin.html script syntax, default lang, dictionary parity, and zero CJK in VI translations
{
  const html = fs.readFileSync(path.join(ROOT, 'admin.html'), 'utf8');
  assert.match(html, /<option value="vi">Tiếng Việt<\/option>/);
  assert.match(html, /HadesDev99\/muse2api/);

  const scriptStart = html.lastIndexOf('<script>') + 8;
  const scriptEnd = html.lastIndexOf('</script>');
  const script = html.slice(scriptStart, scriptEnd);
  new Function(script);

  const endMarker = script.indexOf('const HAN_RE');
  assert.notEqual(endMarker, -1, 'HAN_RE marker missing in admin.html');

  const ctx = {
    localStorage: { getItem: () => null },
    navigator: { language: 'en-US' },
  };
  vm.createContext(ctx);
  vm.runInContext(
    script.slice(0, endMarker) +
      '; this._out = {LANG, I18N_EN, I18N_VI, I18N_EN_HTML, I18N_VI_HTML, I18N_EN_PATTERNS, I18N_VI_PATTERNS};',
    ctx,
  );
  const { LANG, I18N_EN, I18N_VI, I18N_EN_HTML, I18N_VI_HTML, I18N_VI_PATTERNS } = ctx._out;
  assert.equal(LANG, 'vi', 'admin.html default LANG must be vi');

  for (const k of Object.keys(I18N_EN)) {
    assert.ok(Object.prototype.hasOwnProperty.call(I18N_VI, k), `Missing I18N_VI key: ${k}`);
  }
  for (const k of Object.keys(I18N_EN_HTML)) {
    assert.ok(Object.prototype.hasOwnProperty.call(I18N_VI_HTML, k), `Missing I18N_VI_HTML key: ${k}`);
  }
  for (const [k, v] of Object.entries(I18N_VI)) {
    assert.ok(!CJK_RE.test(v), `CJK leaked into I18N_VI[${k}]: ${v}`);
  }
  for (const [k, v] of Object.entries(I18N_VI_HTML)) {
    assert.ok(!CJK_RE.test(v), `CJK leaked into I18N_VI_HTML[${k}]`);
  }
  for (const [re, rep] of I18N_VI_PATTERNS) {
    assert.ok(!CJK_RE.test(rep), `CJK leaked into I18N_VI_PATTERNS[${re}]: ${rep}`);
  }

  // Test t() translation in vi mode for sample backend/UI strings
  const tCtx = {
    localStorage: { getItem: () => null },
    navigator: { language: 'en-US' },
  };
  vm.createContext(tCtx);
  const tEnd = script.indexOf('const I18N_ATTRS');
  vm.runInContext(script.slice(0, tEnd) + '; this._t = t;', tCtx);
  const samples = [
    '服务返回网关错误 (HTTP 502)，请稍后重试；持续失败请查看服务器日志',
    '服务暂时不可用 (HTTP 503)，可能正在重启或过载，请稍后重试',
    '会话有效 · 自动保活 (VM: RUNNING)',
    '缺少核心 cookie：hatch_sess，该账号可能无法生成',
    '排队时限已到，尚未开始生成；请稍后重试或调整独立排队时限',
    '确定从 https://github.com/HadesDev99/muse2api / main 更新并重启服务吗？',
  ];
  for (const s of samples) {
    const translated = tCtx._t(s);
    assert.ok(!CJK_RE.test(translated), `Sample did not translate cleanly to vi: ${s} -> ${translated}`);
  }
}

// 2. Check extension/popup.js syntax, default lang, dictionary parity, and zero CJK in VI translations
{
  const popupJs = fs.readFileSync(path.join(ROOT, 'extension/popup.js'), 'utf8');
  new Function(popupJs);

  const endMarker = popupJs.indexOf('function log(');
  const ctx = {
    $: () => ({ addEventListener() {}, value: '' }),
    localStorage: { getItem: () => null },
    navigator: { language: 'en-US' },
  };
  vm.createContext(ctx);
  vm.runInContext(
    popupJs.slice(0, endMarker) +
      '; this._out = {LANG, I18N_EN, I18N_VI, I18N_EN_HTML, I18N_VI_HTML, I18N_VI_PATTERNS};',
    ctx,
  );
  const { LANG, I18N_EN, I18N_VI, I18N_EN_HTML, I18N_VI_HTML, I18N_VI_PATTERNS } = ctx._out;
  assert.equal(LANG, 'vi', 'extension/popup.js default LANG must be vi');

  for (const k of Object.keys(I18N_EN)) {
    assert.ok(Object.prototype.hasOwnProperty.call(I18N_VI, k), `Missing extension I18N_VI key: ${k}`);
  }
  for (const k of Object.keys(I18N_EN_HTML)) {
    assert.ok(Object.prototype.hasOwnProperty.call(I18N_VI_HTML, k), `Missing extension I18N_VI_HTML key: ${k}`);
  }
  for (const [k, v] of Object.entries(I18N_VI)) {
    assert.ok(!CJK_RE.test(v), `CJK leaked into extension I18N_VI[${k}]: ${v}`);
  }
  for (const [k, v] of Object.entries(I18N_VI_HTML)) {
    assert.ok(!CJK_RE.test(v), `CJK leaked into extension I18N_VI_HTML[${k}]`);
  }
  for (const [, rep] of I18N_VI_PATTERNS) {
    assert.ok(!CJK_RE.test(rep), `CJK leaked into extension I18N_VI_PATTERNS: ${rep}`);
  }
}

// 3. Check userscript syntax & zero CJK
{
  const userJs = fs.readFileSync(path.join(ROOT, 'tools/muse2api_cookie_importer.user.js'), 'utf8');
  new Function(userJs);
  assert.ok(!CJK_RE.test(userJs), 'CJK found in tools/muse2api_cookie_importer.user.js');
  assert.match(userJs, /HadesDev99\/muse2api/);
}

// 4. Check docs, config, tools, and VI locale files have zero CJK characters (except upstream selector test line in verify_engine_selectors.py)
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
  'extension/README.md',
  'extension/HUONG_DAN_CAI_DAT.txt',
  'extension/_locales/vi/messages.json',
  'tools/get_muse_cookie.py',
  'tools/mailtm_otp.py',
  'login_muse.sh',
];

for (const rel of zeroCjkFiles) {
  const txt = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  assert.ok(!CJK_RE.test(txt), `CJK character found in ${rel}`);
}

// 5. Check guided_login.html inline script syntax & default vi
{
  const gHtml = fs.readFileSync(path.join(ROOT, 'guided_login.html'), 'utf8');
  const sStart = gHtml.lastIndexOf('<script>') + 8;
  const sEnd = gHtml.lastIndexOf('</script>');
  const gScript = gHtml.slice(sStart, sEnd);
  new Function(gScript);
  assert.match(gHtml, /<html lang="vi">/);
}

console.log('PASS: Vietnamese localization, parity, syntax, and zero-CJK checks all passed');
