import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CJK_RE = /[\u3400-\u9fff]/;
const FORBIDDEN_PUNCT_RE = /[\u00b7\u2014\u2013]/;

// 1. Verify rebuilt shadcn admin.html exists, defaults to vi, removes zh language completely, and has zero CJK leaks
{
  const html = fs.readFileSync(path.join(ROOT, 'src', 'muse2api', 'static', 'admin.html'), 'utf8');
  assert.match(html, /<html lang="vi"/, 'admin.html must default to lang="vi"');
  assert.match(html, /HadesDev99\/muse2api/, 'admin.html must reference repo');

  // Ensure Chinese language option and dictionary are completely removed from frontend source
  const noZhFiles = [
    'web/src/lib/types.ts',
    'web/src/lib/api.ts',
    'web/src/App.tsx',
    'web/src/components/AdminAuthScreen.tsx',
    'web/src/components/dialogs/UpdateDialog.tsx',
    'src/muse2api/static/guided_login.html',
  ];
  for (const rel of noZhFiles) {
    const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
    assert.ok(!/["']zh["']/.test(src), `Removed language "zh" still referenced in ${rel}`);
    assert.ok(!CJK_RE.test(src), `CJK character leaked into ${rel}`);
  }

  // Ensure version.json has zero CJK across all highlight lists
  const versionSrc = fs.readFileSync(path.join(ROOT, 'version.json'), 'utf8');
  assert.ok(!CJK_RE.test(versionSrc), 'CJK character found in version.json');

  const i18nMod = await import(path.join(ROOT, 'web', 'src', 'lib', 'i18n.ts'));
  assert.equal(i18nMod.loadInitialLang(), 'vi', 'default language must be vi');

  // Verify i18n.ts has no ZH dictionary, no "zh" option, zero CJK in VI/EN, and zero middots/dashes
  const i18nSrc = fs.readFileSync(path.join(ROOT, 'web', 'src', 'lib', 'i18n.ts'), 'utf8');
  assert.ok(!/const ZH\b/.test(i18nSrc), 'ZH dictionary must be removed from i18n.ts');
  assert.ok(!/["']zh["']/.test(i18nSrc), 'Language "zh" must not appear in i18n.ts');
  const viBlockStart = i18nSrc.indexOf('const VI = {');
  const enBlockEnd = i18nSrc.indexOf('const DICTS:', viBlockStart);
  assert.ok(viBlockStart !== -1 && enBlockEnd !== -1, 'VI/EN dictionary blocks missing');
  const dictBlocks = i18nSrc.slice(viBlockStart, enBlockEnd);
  assert.ok(!CJK_RE.test(dictBlocks), 'CJK leaked into VI or EN dictionary');
  assert.ok(!FORBIDDEN_PUNCT_RE.test(i18nSrc), 'middots or em/en dashes found in i18n.ts');

  // Verify server message translation produces clean VI/EN without CJK, raw VM: UNKNOWN, or widget tags
  const samples = [
    // New canonical English backend messages
    'Session valid, auto keep-alive',
    'Session valid, auto keep-alive (VM standby)',
    'Session valid, One-Tap 30d renewed, auto keep-alive (VM standby)',
    'Session valid (VM disabled)',
    'Missing required cookie: hatch_sess',
    'Proxy changed, retest required',
    'Proxy saved, browser check pending',
    'Video cooldown until 14:15 (24h: 2): 7-day video limit reached',
    'Video cooldown until 12-24 13:35 (24h: 0): 7-day video limit reached',
    'Timeout cooldown until 16:00 (24h: 1): Generation timed out',
    'Region cooldown until 17:30 (24h: 0): Region or IP not supported by Muse',
    'Unsupported country (VN) for Muse',
    'Geo mismatch (RU not supported by Muse)',
    'Proxy IP blocked by Muse region check',
    'Could not determine proxy country',
    'Invalid age-verification response before reset',
    'Age verification check failed (HTTP 503), reset aborted',
    'muse.ai unreachable (HTTP 403)',
    'muse.ai unreachable through proxy',
    'Selected pool proxy failed IP quality check or is disabled',
    'Account requires Meta age verification, reset aborted to protect workspace',
    'Account requires Meta checkpoint verification',
    'Account suspended or disabled by Meta',
    'Account requires Meta age verification',
    'Muse VM is disabled on this account, cannot generate or chat',
    'Account is on Muse waitlist, cannot generate',
    'Account blocked by Muse (checkpointRequired)',
    'Proxy reachable, account blocked: Account requires Meta checkpoint verification',
    'Keep-alive auth failed: Muse VM is disabled on this account, cannot generate or chat',
    'No available accounts, all enabled accounts are blocked or expired',
    'Confidential VM cannot be reset via HTTP, use Open Browser',
    'Switch to a healthy supported-region proxy before resetting VM',
    'New VM lease rejected (HTTP 403): proxy IP blocked by Muse region check',
    'New VM lease rejected (HTTP 403): Meta age verification required',
    'VM reset (a1b2c3d4)',
    'Auto-switched from blocked proxy us-wg-16',
    'Auto-restored on recovered proxy ss-uk-lon',
    'Auto-restored on proxy ss-us-ash',
    'Disabled: proxy us-wg-16 failed IP check, no healthy fallback',
    'Disabled: proxy us-wg-16 unavailable, auto-switch off',
    'Disabled: proxy us-wg-16 removed, auto-switch off',
    'Disabled: VPN account Surfshark 1 removed, auto-switch off',
    '7-day video limit reached',
    '24h video limit reached',
    'Video quota reached',
    'Generation timed out',
    'Video cooldown cleared',
    'Keep-alive unconfirmed (status kept): Proxy request failed (ProxyError), check proxy or auth',
    'Task error: Muse acknowledged without returning media',
    'Region or IP not supported by Muse',
    'Prompt rejected by Muse content policy',
    'Muse media service overloaded (503)',
    'Muse returned text only without media',
    'Generation timed out with no output media',
    'Session expired (HTTP 401), sign in again or update cookies',
    'Lost connection to Muse VM session: ws handshake timed out',
    'ws handshake timed out',
    'proxy_err: TLS handshake timed out',
    'Interrupted by server restart, please resubmit',
    'All video accounts are cooling down, earliest recovery in ~45m (14:10)',
    'Proxy http://127.0.0.1:18801 is at capacity (5/5)',
    // Legacy Chinese DB rows (backward compatibility)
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
    '近7天视频额度已达上限',
    '24h视频额度已达上限',
    '视频额度已达上限',
    '生成超时',
    'TimeoutError；额度缓存未更新',
    '已手动解除视频冷却',
    '保活未确认（保留账号状态）: 账号代理请求失败 (ProxyError)；请检查代理连接或认证，未回退直连',
    '任务异常: 模型未生成媒体，仅返回文本: 正在按纯文本 brief 生成 5 秒视频，不参考任何历史图片。',
    '模型未生成媒体，仅返回文本: 地区不可用',
    '等待生成超时，未出现新的生成结果',
    '会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie',
    'Muse 媒体服务暂时不可用（上游过载/503），本次未生成媒体: overloaded',
    'Noise 轮询断连: ws handshake timed out',
    '服务重启中断了任务，请重新提交',
    '全部视频账号均在额度冷却中，预计最早 14:10 恢复',
    // Chinese Muse quota labels
    '免費計劃',
    '免费计划',
    '10月30日',
    '剩餘 20 億個憑證',
    '剩余 20 亿令牌',
    // Arbitrary unseen Chinese strings (must be blocked by hard zero-CJK guard)
    '这是一段未见过的中文错误 (HTTP 502)',
    '完全未知的错误内容',
  ];
  for (const lang of ['vi', 'en']) {
    for (const s of samples) {
      const out = i18nMod.translateServerMessage(s, lang);
      assert.ok(out.length > 0, `Empty translation (${lang}) for: ${s}`);
      assert.ok(!CJK_RE.test(out), `Server sample leaked CJK in ${lang}: ${s} -> ${out}`);
      assert.ok(!FORBIDDEN_PUNCT_RE.test(out), `Forbidden dash/middot in translated output (${lang}): ${out}`);
      assert.ok(!out.includes('VM: UNKNOWN'), `Raw VM: UNKNOWN leaked (${lang}): ${out}`);
      assert.ok(!out.includes('hatch_widge'), `Raw widget tag leaked (${lang}): ${out}`);
    }
  }
  assert.equal(
    i18nMod.translateServerMessage('Session valid, auto keep-alive (VM standby)', 'vi'),
    'Phiên hợp lệ, tự gia hạn (VM chờ)',
  );
  assert.equal(
    i18nMod.translateServerMessage('会话有效 \u00b7 自动保活 (VM: UNKNOWN)', 'vi'),
    'Phiên hợp lệ, tự gia hạn (VM chờ)',
  );
  assert.equal(
    i18nMod.translateServerMessage('7-day video limit reached', 'vi'),
    'Hết hạn mức video 7 ngày',
  );
  assert.equal(
    i18nMod.translateServerMessage('免費計劃', 'vi'),
    'Gói miễn phí',
  );
  assert.equal(
    i18nMod.translateServerMessage('10月30日', 'vi'),
    '30/10',
  );
  assert.equal(
    i18nMod.translateServerMessage('ProxyError: upstream dropped', 'vi'),
    'ProxyError: upstream dropped',
  );
  // Multilingual Muse text-only replies stored in existing DB rows
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: Mình đã thử tạo ngay bằng kênh tích hợp nhưng tài khoản đã hết hạn mức video trong 7 ngày qua.',
      'vi',
    ),
    'Hết hạn mức video 7 ngày',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: Mình đã thử tạo ngay bằng kênh tích hợp nhưng khu vực của bạn hiện không hỗ trợ tạo video.',
      'vi',
    ),
    'IP/khu vực không được hỗ trợ',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: Kuota pembuatan video 24 jam Anda sudah habis.',
      'en',
    ),
    '24h video limit reached',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Task error: download failed: timeout downloading /fs/raw/workspace/video-projects/abc/clip.mp4',
      'vi',
    ),
    'Đã tạo xong nhưng tải file bị quá thời gian',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Task error: download failed: timeout downloading /fs/raw/workspace/video-projects/abc/clip.mp4',
      'en',
    ),
    'Media generated, download timed out',
  );
  assert.equal(
    i18nMod.translateServerMessage('Media generated, download timed out', 'vi'),
    'Đã tạo xong nhưng tải file bị quá thời gian',
  );
  assert.equal(
    i18nMod.translateServerMessage('download failed: ws_closed: Noise WebSocket closed', 'vi'),
    'Đã tạo xong nhưng không tải được file về',
  );
  const longTextOnly = `Muse returned text only: ${'a'.repeat(300)}`;
  assert.ok(
    i18nMod.translateServerMessage(longTextOnly, 'vi').length > 250,
    'text_only errors must keep up to 420 chars for copy/diagnostics',
  );
  // Verbatim customer-facing Muse replies preserve raw text in any language (including CJK)
  assert.equal(
    i18nMod.translateServerMessage(
      'Prompt rejected by Muse content policy: 该请求触发了安全检查，未生成图片。',
      'vi',
    ),
    'Nội dung bị Muse từ chối theo chính sách: 该请求触发了安全检查，未生成图片。',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: 该请求包含敏感画面，未生成图片。',
      'vi',
    ),
    'Muse chỉ trả về chữ, không có file: 该请求包含敏感画面，未生成图片。',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: Generation was blocked by a safety check.',
      'en',
    ),
    'Muse returned text only: Generation was blocked by a safety check.',
  );
  assert.equal(
    i18nMod.translateServerMessage(
      'Muse returned text only: [[hatch_widget:abc]]',
      'vi',
    ),
    'Muse chỉ trả về chữ, không có file',
  );
}

// 2. Check docs, config, and tools have zero CJK characters
const zeroCjkFiles = [
  '.env.example',
  '.gitignore',
  'CONTRIBUTING.md',
  'Dockerfile',
  'README.md',
  'SECURITY.md',
  'data/accounts.example.json',
  'deploy/nginx.example.conf',
  'desktop/frontend/index.html',
  'docker-compose.yml',
  'docs/GENERATION_QUEUE.md',
  'docs/VERSION_REPORTING.md',
  'pyproject.toml',
  'skills/muse2api/SKILL.md',
  'tools/mailtm_otp.py',
];

const zeroPunctDocs = new Set([
  'CONTRIBUTING.md',
  'SECURITY.md',
  'desktop/frontend/index.html',
  'skills/muse2api/SKILL.md',
]);

for (const rel of zeroCjkFiles) {
  const txt = fs.readFileSync(path.join(ROOT, rel), 'utf8');
  assert.ok(!CJK_RE.test(txt), `CJK character found in ${rel}`);
  if (zeroPunctDocs.has(rel)) {
    assert.ok(!FORBIDDEN_PUNCT_RE.test(txt), `Forbidden dash/middot found in ${rel}`);
  }
}

// 3. Check guided_login.html inline script syntax, default vi, zero CJK, and zero middots/dashes
{
  const gHtml = fs.readFileSync(path.join(ROOT, 'src', 'muse2api', 'static', 'guided_login.html'), 'utf8');
  const sStart = gHtml.lastIndexOf('<script>') + 8;
  const sEnd = gHtml.lastIndexOf('</script>');
  const gScript = gHtml.slice(sStart, sEnd);
  new Function(gScript);
  assert.match(gHtml, /<html lang="vi">/);
  assert.ok(!CJK_RE.test(gHtml), 'CJK character found in guided_login.html');
  assert.ok(!FORBIDDEN_PUNCT_RE.test(gHtml), 'Forbidden dash/middot found in guided_login.html');
}

console.log('PASS: Zero-Chinese enforcement, VI/EN localization, zero-dash/middot, and syntax checks all passed');
