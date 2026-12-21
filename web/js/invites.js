/* ================= 邀请好友 (Invite) 导出 ================= */
let _inviteRows = [];

function _syncInviteRowsFromAccounts(){
  _inviteRows = accounts.map(a => {
    const inv = (a.invite && typeof a.invite === 'object') ? a.invite : {};
    return {
      id: a.id,
      label: a.label || a.id,
      enabled: a.enabled !== false,
      invite_state: inv.invite_state || null,
      code: inv.code || null,
      uses_remaining: inv.uses_remaining ?? null,
      max_uses: inv.max_uses ?? null,
      has_redeemed_invite_code: inv.has_redeemed_invite_code ?? null,
      invite_link: inv.invite_link || 'https://muse.ai/join',
      checked_at: inv.checked_at || null,
      error: null,
    };
  });
}

function _isInviteRowAvail(row){
  if (!row || !row.code) return false;
  if (String(row.invite_state || '').toUpperCase() === 'EXHAUSTED') return false;
  if (row.uses_remaining !== null && row.uses_remaining !== undefined && Number(row.uses_remaining) <= 0) return false;
  return true;
}

function _copyRawText(text){
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text).catch(() => {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    });
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  document.execCommand('copy');
  ta.remove();
  return Promise.resolve();
}

function renderInviteTable(){
  const total = _inviteRows.length;
  const availRows = _inviteRows.filter(_isInviteRowAvail);
  const totalRem = availRows.reduce((acc, r) => acc + Math.max(0, Number(r.uses_remaining || 0)), 0);
  $('inviteSummary').textContent = t(`共 ${total} 个账号 · ${availRows.length} 个可用 · 合计剩余 ${totalRem} 次`);
  const onlyAvail = $('inviteOnlyAvail').checked;
  const list = onlyAvail ? availRows : _inviteRows;
  const tb = $('inviteBody');
  if (!list.length) {
    tb.innerHTML = `<tr><td colspan="6" class="empty">${t('暂无数据')}</td></tr>`;
    return;
  }
  tb.innerHTML = list.map(r => {
    const avail = _isInviteRowAvail(r);
    const codeHtml = r.code
      ? `<code>${esc(r.code)}</code>`
      : '<span style="color:var(--muted)">-</span>';
    const remHtml = (r.uses_remaining !== null && r.uses_remaining !== undefined && r.max_uses !== null && r.max_uses !== undefined)
      ? `${r.uses_remaining}/${r.max_uses}`
      : '<span style="color:var(--muted)">-</span>';
    let badge = `<span class="badge warn">${t('未读取')}</span>`;
    if (r.error) {
      badge = `<span class="badge bad" title="${esc(t(r.error))}">✗</span>`;
    } else if (avail) {
      badge = `<span class="badge ok">${t('可邀请')}</span>`;
    } else if (String(r.invite_state || '').toUpperCase() === 'EXHAUSTED') {
      badge = `<span class="badge bad">${t('已用完')}</span>`;
    }
    const redeemedHtml = r.has_redeemed_invite_code === true
      ? t('是')
      : (r.has_redeemed_invite_code === false ? t('否') : '<span style="color:var(--muted)">-</span>');
    const hasCached = !!(r.checked_at || r.invite_state || r.code);
    const copyBtn = r.code
      ? `<button type="button" class="ghost mini" onclick="copySingleInviteCode('${esc(r.code)}')">${t('复制')}</button>`
      : '';
    const actionBtn = hasCached
      ? `<button type="button" class="ghost mini" onclick="fetchOneInvite('${esc(r.id)}', true, this)">${t('刷新')}</button>`
      : `<button type="button" class="primary mini" onclick="fetchOneInvite('${esc(r.id)}', false, this)">${t('获取邀请码')}</button>`;
    return `<tr>
      <td><b>${esc(r.label)}</b><div class="mono" style="font-size:11px;color:var(--muted)">${esc(r.id)}</div></td>
      <td>${codeHtml}</td>
      <td class="mono">${remHtml}</td>
      <td>${badge}</td>
      <td>${redeemedHtml}</td>
      <td><div style="display:flex;gap:6px">
        ${copyBtn}
        ${actionBtn}
      </div></td>
    </tr>`;
  }).join('');
}

function openInviteDialog(){
  _syncInviteRowsFromAccounts();
  renderInviteTable();
  $('inviteDialog').showModal();
}

async function _runBatchInviteRefresh(force){
  const b1 = $('btnInviteFetchMissing');
  const b2 = $('btnInviteForceAll');
  if (b1) b1.disabled = true;
  if (b2) b2.disabled = true;
  $('inviteSummary').textContent = t(force ? '正在读取全部账号邀请码…' : '正在补齐未获取账号的邀请码…');
  try {
    const r = await api('/admin/invites/refresh?force=' + (force ? 'true' : 'false'), { method: 'POST' });
    _inviteRows = r.items || [];
    renderInviteTable();
    toast(t('✓ 已刷新邀请码'), 'ok');
    loadPool();
  } catch (e) {
    toast('✗ ' + t(e.message), 'bad');
    renderInviteTable();
  } finally {
    if (b1) b1.disabled = false;
    if (b2) b2.disabled = false;
  }
}

function refreshMissingInvites(){
  return _runBatchInviteRefresh(false);
}

function forceRefreshAllInvites(){
  if (!confirm(t('确定要强制向 muse.ai 重新请求全部账号的邀请码吗？已有缓存的账号也会重新请求。'))) return;
  return _runBatchInviteRefresh(true);
}

async function fetchOneInvite(aid, force = false, btn = null){
  if (btn) btn.disabled = true;
  try {
    const url = '/admin/accounts/' + encodeURIComponent(aid) + '/invite?force=' + (force ? 'true' : 'false');
    const r = await api(url, { method: 'POST' });
    const inv = r.invite || {};
    const idx = _inviteRows.findIndex(x => x.id === aid);
    const updated = {
      id: aid,
      label: r.label || aid,
      enabled: r.enabled !== false,
      invite_state: inv.invite_state || null,
      code: inv.code || null,
      uses_remaining: inv.uses_remaining ?? null,
      max_uses: inv.max_uses ?? null,
      has_redeemed_invite_code: inv.has_redeemed_invite_code ?? null,
      invite_link: inv.invite_link || 'https://muse.ai/join',
      checked_at: inv.checked_at || null,
      error: null,
    };
    if (idx >= 0) _inviteRows[idx] = updated; else _inviteRows.push(updated);
    renderInviteTable();
    toast(t(r.cached ? '✓ 已刷新邀请码' : '✓ 已获取邀请码'), 'ok');
    if (!r.cached) loadPool();
  } catch (e) {
    const idx = _inviteRows.findIndex(x => x.id === aid);
    if (idx >= 0) _inviteRows[idx].error = e.message;
    renderInviteTable();
    toast('✗ ' + t(e.message), 'bad');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function copySingleInviteCode(code){
  _copyRawText(code).then(() => toast(t('✓ 已复制邀请码'), 'ok'));
}

function copyAvailableInviteCodes(){
  const codes = _inviteRows.filter(_isInviteRowAvail).map(r => r.code);
  if (!codes.length) {
    toast(t('当前没有可用的邀请码'), 'warn');
    return;
  }
  _copyRawText(codes.join('\n')).then(() => toast(t(`✓ 已复制 ${codes.length} 个可用邀请码`), 'ok'));
}

async function downloadInvites(fmt){
  const onlyAvail = $('inviteOnlyAvail').checked ? 'true' : 'false';
  const url = `/admin/invites/export?format=${encodeURIComponent(fmt)}&only_available=${onlyAvail}`;
  try {
    toast(t('正在导出文件…'), 'ok');
    const resp = await fetch(url, { headers: KEY ? { Authorization: 'Bearer ' + KEY } : {} });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = fmt === 'csv' ? 'muse2api-invites.csv' : 'muse2api-invites.txt';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1500);
  } catch (e) {
    toast('✗ ' + t(e.message), 'bad');
  }
}
