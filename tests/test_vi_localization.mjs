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

  // Verify server message translation produces clean VI/EN without CJK, raw VM: UNKNOWN, or widget tags
  const samples = [
    '会话有效 \u00b7 自动保活 (VM: RUNNING)',
    '会话有效 \u00b7 自动保活 (VM: UNKNOWN)',
    '会话有效 \u00b7 免密续签30天 \u00b7 自动保活 (VM: UNKNOWN)',
    '会话有效，自动保活（VM 待机）',
    '会话正常 (VM: UNKNOWN)',
    '缺少核心 cookie：hatch_sess，该账号可能无法生成',
    '代理已修改，请重新测试',
    '代理配置已保存，账号浏览器状态待测试',
    '⏳ 视频额度冷却至 09:10（24h已出 0 条）: 账号视频/媒体额度已耗尽: 这次生成失败，没有产出视频文件：近 7 天的视频生成额度已达上限。[[hatch_widge',
    '视频额度冷却至 14:15（24h已出 2 条）: 近7天视频额度已达上限',
    '视频超时冷却至 16:00（24h已出 1 条）: 生成超时',
    '已手动解除视频冷却',
    '保活未确认（保留账号状态）: 账号代理请求失败 (ProxyError)；请检查代理连接或认证，未回退直连',
    '任务异常: 模型未生成媒体，仅返回文本: 正在按纯文本 brief 生成 5 秒视频，不参考任何历史图片。',
    '模型未生成媒体，仅返回文本: 地区不可用',
    '等待生成超时，未出现新的生成结果',
    '会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie',
    'Muse 媒体服务暂时不可用（上游过载/503），本次未生成媒体: overloaded',
    'Noise 轮询断连: ws handshake timed out',
    'ws handshake timed out',
    'proxy_err: TLS handshake timed out',
    '服务重启中断了任务，请重新提交',
    '全部视频账号均在额度冷却中，预计最早 14:10 恢复',
  ];
  for (const lang of ['vi', 'en']) {
    for (const s of samples) {
      const out = i18nMod.translateServerMessage(s, lang);
      assert.ok(!CJK_RE.test(out), `Server sample did not translate cleanly to ${lang}: ${s} -> ${out}`);
      assert.ok(!FORBIDDEN_PUNCT_RE.test(out), `Forbidden dash/middot in translated output (${lang}): ${out}`);
      assert.ok(!out.includes('VM: UNKNOWN'), `Raw VM: UNKNOWN leaked (${lang}): ${out}`);
      assert.ok(!out.includes('hatch_widge'), `Raw widget tag leaked (${lang}): ${out}`);
    }
  }
  assert.equal(
    i18nMod.translateServerMessage('会话有效 \u00b7 自动保活 (VM: UNKNOWN)', 'vi'),
    'Phiên hợp lệ, tự gia hạn (VM chờ)',
  );
  assert.equal(
    i18nMod.translateServerMessage('ProxyError: upstream dropped', 'vi'),
    'ProxyError: upstream dropped',
  );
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
