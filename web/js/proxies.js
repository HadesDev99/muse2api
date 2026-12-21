/* ================= 代理池 (Proxy Pool) ================= */
let proxyPoolList = [];
let maxAccountsPerProxy = 5;
let _pendingWgFiles = [];
let _addProxyTouched = false;

function toggleAddProxyCard(forceOpen){
  const card = $('addProxyCard');
  if (!card) return;
  _addProxyTouched = true;
  const open = typeof forceOpen === 'boolean' ? forceOpen : card.classList.contains('is-collapsed');
  card.classList.toggle('is-collapsed', !open);
}

function setProxyAddTab(opt){
  document.querySelectorAll('.subtab[data-pxopt]').forEach(b => {
    const on = b.dataset.pxopt === opt;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.querySelectorAll('.copt-panel[data-pxpanel]').forEach(p => {
    p.classList.toggle('active', p.dataset.pxpanel === opt);
  });
}

function onWgFilesSelected(){
  const inp = $('wgFileInput');
  const files = inp && inp.files ? Array.from(inp.files) : [];
  _pendingWgFiles = files;
  if ($('wgFileNote')) {
    $('wgFileNote').textContent = files.length
      ? `${files.length} `.trim() + t('个文件已就绪，点击导入并启动隧道')
      : t('可一次多选多个 .conf 文件批量导入');
  }
}

async function addWgProxies(){
  const btn = $('btnAddWg');
  const items = [];
  if (_pendingWgFiles.length) {
    for (const f of _pendingWgFiles) {
      const txt = await f.text();
      const base = f.name.replace(/\.(conf|txt)$/i, '');
      items.push({ name: base, config: txt });
    }
  } else {
    const raw = ($('wgConfigText')?.value || '').trim();
    if (!raw) return toast('请先选择 .conf 文件或粘贴 WireGuard 配置', 'warn');
    items.push({ name: ($('wgConfigName')?.value || '').trim(), config: raw });
  }
  if (btn) btn.disabled = true;
  try{
    const r = await api('/admin/proxies/wireguard', {
      method: 'POST',
      body: JSON.stringify({ items }),
    });
    _applyProxiesPayload(r);
    if ($('wgFileInput')) $('wgFileInput').value = '';
    _pendingWgFiles = [];
    if ($('wgFileNote')) $('wgFileNote').textContent = t('可一次多选多个 .conf 文件批量导入');
    if ($('wgConfigText')) $('wgConfigText').value = '';
    if ($('wgConfigName')) $('wgConfigName').value = '';
    if (r.errors && r.errors.length) {
      toast(`✓ 成功 ${r.added_count || 0} 条；错误: ${r.errors[0]}`, 'warn');
    } else {
      toast(`✓ 成功启动 ${r.added_count || 0} 条 WireGuard 隧道`, 'ok');
    }
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function addHttpProxies(){
  const raw = ($('pxBatchUrl')?.value || '').trim();
  const singleName = ($('pxSingleName')?.value || '').trim();
  if (!raw) return toast('请先填写代理地址', 'warn');
  const lines = raw.split('\n').map(s => s.trim()).filter(Boolean);
  const body = (lines.length === 1 && !lines[0].includes('|'))
    ? { name: singleName, server: lines[0] }
    : { batch: raw };
  try{
    const r = await api('/admin/proxies', { method: 'POST', body: JSON.stringify(body) });
    _applyProxiesPayload(r);
    $('pxBatchUrl').value = '';
    $('pxSingleName').value = '';
    if (r.errors && r.errors.length) {
      toast(`✓ 导入完成，部分有误: ${r.errors[0]}`, 'warn');
    } else {
      toast('✓ 已加入代理池', 'ok');
    }
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }
}

function _applyProxiesPayload(d){
  if (!d || !Array.isArray(d.proxies)) return;
  proxyPoolList = d.proxies;
  if (typeof d.max_accounts_per_proxy === 'number' && d.max_accounts_per_proxy > 0) {
    maxAccountsPerProxy = d.max_accounts_per_proxy;
  }
  const st = d.stats || {};
  if ($('pxTotal')) $('pxTotal').textContent = st.total ?? proxyPoolList.length;
  if ($('pxHealthy')) $('pxHealthy').textContent = st.healthy ?? 0;
  if ($('pxWg')) $('pxWg').textContent = st.wireguard ?? 0;
  if ($('pxBound')) $('pxBound').textContent = st.bound_accounts ?? 0;
  if ($('pxPoolCount')) $('pxPoolCount').textContent = proxyPoolList.length;
  if ($('wgEngineBadge')) {
    const avail = d.wireproxy_available !== false;
    $('wgEngineBadge').className = 'badge ' + (avail ? 'ok' : 'bad');
    $('wgEngineBadge').textContent = t(avail ? '● wireproxy 就绪' : '● wireproxy 未安装');
  }
  if ($('pxPortRangeHint') && Array.isArray(d.port_range)) {
    $('pxPortRangeHint').textContent = `WireGuard ports: 127.0.0.1:${d.port_range[0]}-${d.port_range[1]}`;
  }
  if (!_addProxyTouched && $('addProxyCard')) {
    $('addProxyCard').classList.toggle('is-collapsed', proxyPoolList.length > 0);
  }
  renderProxies();
  syncProxyPoolDropdowns();
}

async function loadProxies(){
  try{
    const d = await api('/admin/proxies');
    _applyProxiesPayload(d);
  }catch(e){
    const tb = $('proxyPoolBody');
    if (tb && !proxyPoolList.length && (authOK === false || /API Key/.test(e.message || ''))) {
      tb.innerHTML = '<tr><td colspan="8" class="empty">🔑 请先在右上角填入 API Key 并点「保存」</td></tr>';
    }
  }
}

function renderProxies(){
  const tb = $('proxyPoolBody');
  if (!tb) return;
  if (!proxyPoolList.length) {
    tb.innerHTML = `<tr><td colspan="8" class="empty">${t('暂无代理')}</td></tr>`;
    return;
  }
  tb.innerHTML = proxyPoolList.map(p => {
    const st = p.status || {};
    const kindCls = p.kind === 'wireguard' ? 'purple' : (p.kind === 'socks5' ? 'info' : 'mute');
    const kindLbl = p.kind === 'wireguard' ? 'WireGuard' : String(p.kind || 'http').toUpperCase();
    const ipHtml = st.exit_ip
      ? `<span class="mono">${esc(st.exit_ip)}</span>`
      : '<span style="color:var(--muted)">—</span>';
    const loc = [st.city, st.country].filter(Boolean).join(', ');
    const lat = typeof st.latency_ms === 'number' ? ` · ${st.latency_ms}ms` : '';
    const detailLine = loc || lat ? `<br><small style="color:var(--muted)">${esc(loc + lat)}</small>` : '';
    const errLine = (!st.ok && st.error) ? `<br><small style="color:var(--bad)">${esc(st.error)}</small>` : '';

    let badge = `<span class="badge mute">${t('未测速')}</span>`;
    if (p.kind === 'wireguard' && p.enabled && !p.running) {
      badge = `<span class="badge bad">${t('隧道未运行')}</span>`;
    } else if (st.ok === true) {
      badge = `<span class="badge ok">${t('可用')}</span>`;
    } else if (st.ok === false) {
      badge = `<span class="badge bad">${t('异常')}</span>`;
    } else if (p.kind === 'wireguard' && p.running) {
      badge = `<span class="badge info">${t('运行中')}</span>`;
    }

    const bound = (p.assigned_accounts || []);
    const capCls = bound.length >= maxAccountsPerProxy ? 'bad' : 'mute';
    const capBadge = `<span class="badge ${capCls}" style="margin-right:4px">${bound.length}/${maxAccountsPerProxy}</span>`;
    const boundHtml = bound.length
      ? capBadge + bound.map(b => `<span class="tag">${esc(b.label)}</span>`).join(' ')
      : capBadge;

    const enChecked = p.enabled !== false ? 'checked' : '';
    const enTip = p.enabled !== false ? t('点击禁用') : t('点击启用');
    const endpointNote = p.endpoint ? `<br><small class="mono" style="color:var(--muted)">${esc(p.endpoint)}</small>` : '';

    return `<tr>
      <td><b>${esc(p.name)}</b><br><small class="mono" style="color:var(--muted)">${esc(p.id)}</small></td>
      <td><span class="badge ${kindCls}">${esc(kindLbl)}</span></td>
      <td>
        <span class="mono">${esc(p.server)}</span>
        <button type="button" class="ghost mini" style="margin-left:4px;padding:2px 6px" onclick="_copyPoolUrl('${esc(p.server)}')">${t('复制')}</button>
        ${endpointNote}
      </td>
      <td>${ipHtml}${detailLine}${errLine}</td>
      <td>${badge}</td>
      <td>${boundHtml}</td>
      <td class="c-center"><label class="switch" title="${esc(enTip)}"><input type="checkbox" ${enChecked} onchange="togglePoolProxy('${esc(p.id)}', this.checked)" aria-label="${esc(enTip)}"><span class="slider"></span></label></td>
      <td><div style="display:flex;gap:6px">
        <button type="button" class="ghost mini" onclick="testPoolProxy('${esc(p.id)}', this)">${t('测试')}</button>
        <button type="button" class="ghost mini" onclick="renamePoolProxy('${esc(p.id)}', '${esc(p.name)}')">${t('改名')}</button>
        <button type="button" class="danger mini" onclick="delPoolProxy('${esc(p.id)}', '${esc(p.name)}', ${bound.length})">${t('删除')}</button>
      </div></td>
    </tr>`;
  }).join('');
}

function _copyPoolUrl(url){
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url).then(() => toast('已复制到剪贴板', 'ok'));
  }
}

function syncProxyPoolDropdowns(){
  const optsHtml = [`<option value="">${t('— 手动输入 —')}</option>`].concat(
    proxyPoolList.filter(p => p.enabled !== false).map(p => {
      const ipPart = p.status?.exit_ip ? ` · ${p.status.exit_ip}` : '';
      const boundN = (p.assigned_accounts || []).length;
      const boundPart = ` [${boundN}/${maxAccountsPerProxy}]`;
      return `<option value="${esc(p.id)}">${esc(p.name)} (${esc(p.server)}${esc(ipPart)})${esc(boundPart)}</option>`;
    })
  ).join('');
  for (const selId of ['proxyPoolPick', 'guidedProxyPoolPick']) {
    const sel = $(selId);
    if (!sel) continue;
    const prev = sel.value;
    sel.innerHTML = optsHtml;
    if (prev && proxyPoolList.some(p => p.id === prev && p.enabled !== false)) {
      sel.value = prev;
    }
  }
}

function applyPoolPickToProxyDialog(){
  const sel = $('proxyPoolPick');
  if (!sel || !sel.value) return;
  const p = proxyPoolList.find(x => x.id === sel.value);
  if (!p) return;
  $('proxyServer').value = p.server;
  $('proxyUsername').value = p.username || '';
  $('proxyPassword').value = '';
  $('proxyError').textContent = '';
  $('proxyResult').textContent = '';
  if (typeof updateProxyMode === 'function') updateProxyMode();
}

function applyPoolPickToGuidedDialog(){
  const sel = $('guidedProxyPoolPick');
  if (!sel || !sel.value) return;
  const p = proxyPoolList.find(x => x.id === sel.value);
  if (!p) return;
  $('guidedProxyServer').value = p.server;
  $('guidedProxyUsername').value = p.username || '';
  $('guidedProxyPassword').value = '';
}

async function togglePoolProxy(id, enabled){
  try{
    const r = await api('/admin/proxies/' + encodeURIComponent(id), {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    });
    _applyProxiesPayload(r);
    toast(enabled ? '已启用' : '已禁用', 'ok');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
    loadProxies();
  }
}

async function testPoolProxy(id, btn){
  if (btn) btn.disabled = true;
  try{
    const r = await api('/admin/proxies/' + encodeURIComponent(id) + '/test', { method: 'POST' });
    _applyProxiesPayload(r);
    const st = r.proxy?.status || {};
    toast(r.ok ? `✓ ${st.exit_ip || 'OK'} (${st.latency_ms || 0}ms)` : `✗ ${st.error || '连接失败'}`, r.ok ? 'ok' : 'bad');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function testAllPoolProxies(){
  const btn = $('btnTestAllProxies');
  if (btn) btn.disabled = true;
  toast('正在并发测速全部代理…');
  try{
    const r = await api('/admin/proxies/test-all', { method: 'POST' });
    _applyProxiesPayload(r);
    toast(`✓ 测速完成: ${r.ok_count || 0}/${r.tested_count || 0} 可用`, 'ok');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function autoAssignProxies(){
  const btn = $('btnAutoAssignProxies');
  if (btn) btn.disabled = true;
  try{
    const r = await api('/admin/proxies/auto-assign', {
      method: 'POST',
      body: JSON.stringify({ only_unassigned: true, allow_sharing: false }),
    });
    _applyProxiesPayload(r);
    await loadPool();
    toast(`✓ 已自动分配 ${r.assigned_count || 0} 个账号（未分配剩余 ${r.remaining_unassigned || 0} 个）`, 'ok');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function renamePoolProxy(id, oldName){
  const nm = prompt('新的代理名称：', oldName);
  if (nm === null || !nm.trim()) return;
  try{
    const r = await api('/admin/proxies/' + encodeURIComponent(id), {
      method: 'PATCH',
      body: JSON.stringify({ name: nm.trim() }),
    });
    _applyProxiesPayload(r);
    toast('已重命名', 'ok');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }
}

async function delPoolProxy(id, name, boundCount){
  const msg = boundCount > 0
    ? `代理「${name}」当前绑定了 ${boundCount} 个账号，确定解绑并删除吗？`
    : `确定删除代理「${name}」吗？`;
  if (!confirm(msg)) return;
  try{
    const r = await api('/admin/proxies/' + encodeURIComponent(id) + '?force=true', { method: 'DELETE' });
    _applyProxiesPayload(r);
    if (boundCount > 0) loadPool();
    toast('已删除', 'ok');
  }catch(e){
    toast('✗ ' + e.message, 'bad');
  }
}
