/* ================= 批量自动导入 (email|pass|2fa) ================= */
const AUTO_IMPORT_DEMO_LINE = 'demo.user@example.com|DemoPass123!|JBSWY3DPEHPK3PXP';
let _aiJobId = null;
let _aiLastJob = null;
let _aiShotBlobUrl = null;
let _aiPollTimer = null;
let _aiLastDoneCount = 0;
let _aiUserEdited = false;

function _aiStopPoll(){
  if (_aiPollTimer) {
    clearInterval(_aiPollTimer);
    _aiPollTimer = null;
  }
}

function updateAutoImportProxyHint(){
  const el = $('autoImportProxyHint');
  if (!el) return;
  const list = (typeof proxyPoolList !== 'undefined' && Array.isArray(proxyPoolList)) ? proxyPoolList : [];
  if (!list.length) {
    el.textContent = t('代理池当前为空；如无行内代理，请先添加代理或切换为默认网络。');
    return;
  }
  const enabled = list.filter(p => p.enabled !== false);
  const free = enabled.filter(p => !(p.assigned_accounts && p.assigned_accounts.length));
  const cap = (typeof maxAccountsPerProxy === 'number' && maxAccountsPerProxy > 0) ? maxAccountsPerProxy : 5;
  const totalSlots = enabled.length * cap;
  const freeSlots = enabled.reduce((sum, p) => {
    const used = p.assigned_accounts ? p.assigned_accounts.length : 0;
    return sum + Math.max(0, cap - used);
  }, 0);
  el.textContent = t(`代理池状态：剩余 ${freeSlots}/${totalSlots} 个共享槽位（每代理最多 ${cap} 个账号），空闲 1:1 代理 ${free.length}/${enabled.length} 个`);
}

function onAutoImportProxyModeChange(){
  const isPool = $('aiProxyMode')?.value === 'pool';
  const wrap = $('aiShareWrap');
  if (wrap) wrap.style.display = isPool ? 'inline-flex' : 'none';
}

async function openAutoImportDialog(){
  $('autoImportError').textContent = '';
  onAutoImportProxyModeChange();
  if (!$('autoImportLines').value.trim() && !_aiUserEdited) {
    $('autoImportLines').value = AUTO_IMPORT_DEMO_LINE;
  }
  if (typeof loadProxies === 'function') {
    loadProxies().then(updateAutoImportProxyHint).catch(() => updateAutoImportProxyHint());
  } else {
    updateAutoImportProxyHint();
  }
  $('autoImportDialog').showModal();
  try {
    const r = await api('/admin/auto-import/latest');
    if (r && r.job) {
      _aiJobId = r.job.job_id;
      _aiLastDoneCount = (r.job.counts?.succeeded || 0) + (r.job.counts?.warning || 0);
      renderAutoImportJob(r.job);
      if (r.job.status === 'running') _aiStartPoll();
    }
  } catch (_) {}
}

function fillAutoImportDemo(){
  $('autoImportLines').value = AUTO_IMPORT_DEMO_LINE;
  $('autoImportError').textContent = '';
  _aiUserEdited = true;
}

function clearAutoImportLines(){
  $('autoImportLines').value = '';
  $('autoImportError').textContent = '';
  _aiUserEdited = true;
}

async function pasteAutoImportLines(){
  $('autoImportError').textContent = '';
  if (!navigator.clipboard || typeof navigator.clipboard.readText !== 'function') {
    toast(t('当前浏览器不支持读取剪贴板，请直接按 Ctrl/Cmd+V 粘贴'), 'warn');
    $('autoImportLines').focus();
    return;
  }
  try {
    const txt = await navigator.clipboard.readText();
    if (!txt || !txt.trim()) {
      toast(t('剪贴板为空'), 'warn');
      return;
    }
    $('autoImportLines').value = txt;
    _aiUserEdited = true;
    toast(t('已从剪贴板粘贴'), 'ok');
    await validateAutoImportLines();
  } catch (_) {
    toast(t('无法读取剪贴板权限，请直接按 Ctrl/Cmd+V 粘贴'), 'warn');
    $('autoImportLines').focus();
  }
}

async function validateAutoImportLines(){
  const raw = $('autoImportLines').value || '';
  $('autoImportError').textContent = '';
  if (!raw.trim()) {
    toast(t('请先粘贴账号列表'), 'warn');
    return false;
  }
  try {
    const r = await api('/admin/auto-import/parse', {
      method: 'POST',
      body: JSON.stringify({ lines: raw }),
    });
    const errs = r.errors || [];
    const items = r.items || [];
    if (errs.length) {
      $('autoImportError').textContent = errs
        .map(e => t(`第 ${e.line} 行格式错误：${e.error}`) + (e.email ? ` (${e.email})` : ''))
        .join('\n');
    }
    if (!(_aiJobId && _aiPollTimer)) {
      $('autoImportSummary').textContent = t(`校验结果：有效 ${items.length} 条，错误 ${errs.length} 条`);
      if (items.length) {
        $('autoImportBody').innerHTML = items.map((it, idx) => {
          const modeBadge = it.existing_id
            ? `<span class="badge info">${esc(t('将更新'))}</span>`
            : `<span class="badge mute">${esc(t('新建'))}</span>`;
          const px = it.proxy ? it.proxy.server : t('按策略分配');
          return `<tr>
            <td class="mono">${idx + 1}</td>
            <td class="mono">${esc(it.email)}</td>
            <td>${it.has_2fa ? '<span class="badge ok">TOTP</span>' : '<span class="badge mute">无</span>'}</td>
            <td class="mono ellip" title="${esc(px)}">${esc(px)}</td>
            <td>${modeBadge}</td>
            <td class="mono"></td>
            <td></td>
          </tr>`;
        }).join('');
      }
    }
    if (!errs.length) toast(t(`校验通过：共 ${items.length} 条有效账号`), 'ok');
    return errs.length === 0 && items.length > 0;
  } catch (e) {
    $('autoImportError').textContent = e.message;
    return false;
  }
}

function _aiStatusBadge(row){
  const st = row.status;
  const map = {
    pending: ['mute', '等待处理'],
    logging_in: ['info', '登录中'],
    needs_human: ['warn', '待人工验证'],
    testing_http: ['info', 'HTTP 检测中'],
    testing_browser: ['info', '浏览器测试中'],
    succeeded: ['ok', row.updated ? '已更新' : '已导入'],
    warning: ['warn', '已保存但有告警'],
    failed: ['bad', '失败'],
    skipped: ['mute', '已跳过'],
    cancelled: ['mute', '已取消'],
  };
  const [cls, label] = map[st] || ['mute', st || ''];
  const msg = row.message ? `<div class="hint" style="margin:3px 0 0;font-size:11.5px;white-space:normal">${esc(t(row.message))}</div>` : '';
  return `<span class="badge ${cls}">${esc(t(label))}</span>${msg}`;
}

function _aiChecksCell(row){
  const parts = [];
  if (row.http_test) {
    const ok = row.http_test.ok;
    const ip = row.http_test.exit_ip ? ` (${row.http_test.exit_ip})` : '';
    parts.push(`<div class="mono" style="font-size:11.5px;color:${ok ? 'var(--ok)' : 'var(--warn)'}">HTTP: ${ok ? 'OK' : 'FAIL'}${esc(ip)}</div>`);
  }
  if (row.browser_test) {
    const ok = row.browser_test.ok;
    const q = row.browser_test.quota_found ? ` (${row.browser_test.weekly_used_pct ?? '?'}%)` : '';
    parts.push(`<div class="mono" style="font-size:11.5px;color:${ok ? 'var(--ok)' : 'var(--warn)'}">Browser: ${ok ? 'OK' : 'FAIL'}${esc(q)}</div>`);
  }
  return parts.join('');
}

function renderAutoImportJob(job){
  if (!job) return;
  _aiLastJob = job;
  const c = job.counts || {};
  const running = job.status === 'running';
  $('aiStartBtn').disabled = running;
  $('aiCancelBtn').style.display = running ? '' : 'none';
  $('autoImportSummary').textContent = t(
    `任务状态：${job.status}（总计 ${c.total || 0}，成功 ${c.succeeded || 0}，告警 ${c.warning || 0}，待验证 ${c.needs_human || 0}，失败 ${c.failed || 0}，跳过 ${c.skipped || 0}）`
  );
  const rows = job.rows || [];
  if (!rows.length) {
    $('autoImportBody').innerHTML = `<tr><td colspan="7" class="empty">${esc(t('暂无导入记录'))}</td></tr>`;
    return;
  }
  $('autoImportBody').innerHTML = rows.map(row => {
    const pxServer = row.proxy?.server || (row.proxy_source === 'default' ? t('默认网络') : '');
    const pxSrc = row.proxy_source && row.proxy_source !== 'default' ? `<div class="mono" style="font-size:10.5px;color:var(--muted)">${esc(row.proxy_source)}</div>` : '';
    const actions = [];
    if (row.login_url) {
      actions.push(`<a class="btnlike" style="padding:4px 9px;font-size:11.5px" href="${esc(location.origin + row.login_url)}" target="_blank" rel="noopener">${esc(t('打开画面 ↗'))}</a>`);
    }
    if (row.screenshot_url) {
      actions.push(`<button type="button" class="ghost mini" onclick="viewAutoImportScreenshot(${row.index})">${esc(t('查看截图'))}</button>`);
    }
    if (running && row.status === 'needs_human') {
      actions.push(`<button type="button" class="secondary mini" onclick="resumeAutoImport()">${esc(t('继续填写'))}</button>`);
    }
    if (running && (row.status === 'logging_in' || row.status === 'needs_human')) {
      actions.push(`<button type="button" class="ghost mini" onclick="skipAutoImportRow()">${esc(t('跳过'))}</button>`);
    }
    return `<tr>
      <td class="mono">${row.index + 1}</td>
      <td class="mono">${esc(row.email)}</td>
      <td>${row.has_2fa ? '<span class="badge ok">TOTP</span>' : '<span class="badge mute">无</span>'}</td>
      <td class="mono ellip" title="${esc(pxServer)}">${esc(pxServer)}${pxSrc}</td>
      <td>${_aiStatusBadge(row)}</td>
      <td>${_aiChecksCell(row)}</td>
      <td><div style="display:flex;gap:5px;flex-wrap:wrap">${actions.join('')}</div></td>
    </tr>`;
  }).join('');
}

function _aiStartPoll(){
  _aiStopPoll();
  _aiPollTimer = setInterval(pollAutoImport, 2000);
}

async function pollAutoImport(){
  if (!_aiJobId) return;
  try {
    const job = await api('/admin/auto-import/status/' + encodeURIComponent(_aiJobId));
    renderAutoImportJob(job);
    const doneNow = (job.counts?.succeeded || 0) + (job.counts?.warning || 0);
    if (doneNow > _aiLastDoneCount) {
      _aiLastDoneCount = doneNow;
      loadPool();
      if (typeof loadProxies === 'function') loadProxies().then(updateAutoImportProxyHint).catch(() => {});
    }
    if (job.status !== 'running') {
      _aiStopPoll();
      loadPool();
      if (typeof loadProxies === 'function') loadProxies().then(updateAutoImportProxyHint).catch(() => {});
      if (job.status === 'finished') toast(t('批量自动导入任务已完成'), 'ok');
    }
  } catch (_) {}
}

async function startAutoImport(){
  const raw = $('autoImportLines').value || '';
  $('autoImportError').textContent = '';
  if (!raw.trim()) {
    toast(t('请先粘贴账号列表'), 'warn');
    return;
  }
  const btn = $('aiStartBtn');
  btn.disabled = true;
  try {
    const payload = {
      lines: raw,
      upsert_by_label: $('aiUpsert').checked,
      proxy_mode: $('aiProxyMode').value,
      allow_proxy_sharing: $('aiAllowShare').checked,
      run_http_test: $('aiHttpTest').checked,
      run_browser_test: $('aiBrowserTest').checked,
      timeout: parseInt($('aiTimeout').value, 10) || 300,
    };
    const job = await api('/admin/auto-import/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    _aiJobId = job.job_id;
    _aiLastDoneCount = 0;
    $('autoImportLines').value = '';
    _aiUserEdited = true;
    renderAutoImportJob(job);
    toast(t('批量自动导入已启动'), 'ok');
    _aiStartPoll();
  } catch (e) {
    $('autoImportError').textContent = e.message;
    btn.disabled = false;
  }
}

async function resumeAutoImport(){
  if (!_aiJobId) return;
  try {
    const job = await api('/admin/auto-import/resume/' + encodeURIComponent(_aiJobId), { method: 'POST' });
    renderAutoImportJob(job);
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function skipAutoImportRow(){
  if (!_aiJobId) return;
  try {
    const job = await api('/admin/auto-import/skip/' + encodeURIComponent(_aiJobId), { method: 'POST' });
    renderAutoImportJob(job);
    toast(t('已跳过当前账号'), 'warn');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function cancelAutoImport(){
  if (!_aiJobId) return;
  try {
    const job = await api('/admin/auto-import/cancel/' + encodeURIComponent(_aiJobId), { method: 'POST' });
    _aiStopPoll();
    renderAutoImportJob(job);
    toast(t('已停止批量自动导入'), 'warn');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

function _aiRevokeShot(){
  if (_aiShotBlobUrl) {
    URL.revokeObjectURL(_aiShotBlobUrl);
    _aiShotBlobUrl = null;
  }
}

async function viewAutoImportScreenshot(index){
  if (!_aiJobId) return;
  const row = _aiLastJob?.rows?.find(r => r.index === index);
  const title = row ? `${row.email} (#${index + 1})` : `#${index + 1}`;
  try {
    const headers = KEY ? { Authorization: 'Bearer ' + KEY } : {};
    const r = await fetch(`/admin/auto-import/screenshot/${encodeURIComponent(_aiJobId)}/${index}`, { headers });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob();
    _aiRevokeShot();
    _aiShotBlobUrl = URL.createObjectURL(blob);
    if (typeof releaseMediaPlayer === 'function') releaseMediaPlayer();
    $('mediaPreviewTitle').textContent = title;
    const img = document.createElement('img');
    img.src = _aiShotBlobUrl;
    img.alt = title;
    img.style.cssText = 'max-width:100%;max-height:78dvh;display:block;margin:0 auto;border-radius:8px';
    $('mediaPlayer').appendChild(img);
    if (!$('mediaDialog').open) $('mediaDialog').showModal();
  } catch (e) {
    toast(t('无法加载截图') + ': ' + e.message, 'bad');
  }
}

$('autoImportLines').addEventListener('input', () => { _aiUserEdited = true; });
$('autoImportDialog').addEventListener('close', () => { _aiStopPoll(); });
if ($('mediaDialog')) $('mediaDialog').addEventListener('close', _aiRevokeShot);
