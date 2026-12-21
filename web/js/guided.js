/* ================= 网页引导登录 (Guided Login) ================= */
let _guidedSessionId = null;
let _guidedPollTimer = null;

function onGuidedProxyModeChange(){
  const mode = $('guidedProxyMode').value;
  $('guidedProxyFields').style.display = mode === 'proxy' ? '' : 'none';
  const aid = $('guidedAccount').value;
  const acc = accounts.find(a => a.id === aid);
  if (mode === 'account' && acc?.proxy?.server) {
    const u = acc.proxy.username ? `${acc.proxy.username}@` : '';
    $('guidedProxyAccountHint').textContent = `Proxy: ${u}${acc.proxy.server}`;
    $('guidedProxyAccountHint').style.display = '';
  } else {
    $('guidedProxyAccountHint').textContent = '';
    $('guidedProxyAccountHint').style.display = 'none';
  }
}

function onGuidedAccountChange(){
  const aid = $('guidedAccount').value;
  $('guidedLabelWrap').style.display = aid ? 'none' : '';
  const acc = accounts.find(a => a.id === aid);
  const hasSavedProxy = !!(acc?.proxy?.server);
  $('guidedProxyAccountOpt').hidden = !hasSavedProxy;
  $('guidedProxyMode').value = hasSavedProxy ? 'account' : 'default';
  onGuidedProxyModeChange();
}

function openGuidedLogin(preselectAid = ''){
  if (_guidedPollTimer) { clearInterval(_guidedPollTimer); _guidedPollTimer = null; }
  _guidedSessionId = null;
  const sel = $('guidedAccount');
  const firstOpt = sel.options[0];
  sel.innerHTML = '';
  sel.appendChild(firstOpt);
  for (const a of accounts) {
    const opt = document.createElement('option');
    opt.value = a.id;
    opt.textContent = `${a.label} (${a.id})`;
    sel.appendChild(opt);
  }
  sel.value = preselectAid || '';
  $('guidedLabel').value = '';
  if (typeof syncProxyPoolDropdowns === 'function') syncProxyPoolDropdowns();
  if ($('guidedProxyPoolPick')) $('guidedProxyPoolPick').value = '';
  $('guidedProxyServer').value = '';
  $('guidedProxyUsername').value = '';
  $('guidedProxyPassword').value = '';
  $('guidedSaveProxy').checked = true;
  onGuidedAccountChange();
  $('guidedSessionBox').style.display = 'none';
  $('guidedCancelBtn').style.display = 'none';
  $('guidedStartBtn').disabled = false;
  $('guidedStartBtn').style.display = '';
  $('guidedLoginDialog').showModal();
}

async function startGuidedLogin(){
  const account_id = $('guidedAccount').value || '';
  const label = account_id ? '' : $('guidedLabel').value.trim();
  const proxy_mode = $('guidedProxyMode').value || 'default';
  const payload = { label, account_id, timeout: 300, headless: true, proxy_mode };
  if (proxy_mode === 'proxy') {
    const server = $('guidedProxyServer').value.trim();
    if (!server) {
      toast(t('请输入代理链接'), 'bad');
      $('guidedProxyServer').focus();
      return;
    }
    const poolId = $('guidedProxyPoolPick')?.value || '';
    const poolItem = (poolId && typeof proxyPoolList !== 'undefined')
      ? proxyPoolList.find(x => x.id === poolId && x.server === server)
      : null;
    if (poolItem && !$('guidedProxyPassword').value) {
      payload.proxy_pool_id = poolId;
    } else {
      const proxy = { server, username: $('guidedProxyUsername').value };
      if ($('guidedProxyPassword').value) proxy.password = $('guidedProxyPassword').value;
      payload.proxy = proxy;
    }
    payload.save_proxy = $('guidedSaveProxy').checked;
  }
  const btn = $('guidedStartBtn');
  btn.disabled = true;
  btn.textContent = t('正在启动浏览器…');
  try{
    const r = await api('/admin/guided-login/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    _guidedSessionId = r.session_id;
    const fullUrl = location.origin + r.login_url;
    $('guidedUrlInput').value = fullUrl;
    $('guidedOpenLink').href = fullUrl;
    $('guidedStatusLine').textContent = t(r.message || '正在启动临时浏览器…');
    $('guidedSessionBox').style.display = '';
    $('guidedCancelBtn').style.display = '';
    btn.style.display = 'none';
    toast(t('引导登录会话已启动，请打开登录画面完成登录'), 'ok');
    window.open(fullUrl, '_blank', 'noopener');
    if (_guidedPollTimer) clearInterval(_guidedPollTimer);
    _guidedPollTimer = setInterval(pollGuidedLogin, 2000);
  }catch(e){
    toast(t('启动失败：' + e.message), 'bad');
    btn.disabled = false;
    btn.textContent = t('🚀 开始引导登录');
  }
}

async function pollGuidedLogin(){
  if (!_guidedSessionId) return;
  try{
    const s = await api('/admin/guided-login/status/' + encodeURIComponent(_guidedSessionId));
    $('guidedStatusLine').textContent = t(s.message || s.status || '');
    if (s.status === 'succeeded') {
      clearInterval(_guidedPollTimer); _guidedPollTimer = null;
      $('guidedCancelBtn').style.display = 'none';
      $('guidedStartBtn').disabled = false;
      $('guidedStartBtn').textContent = t('🚀 开始引导登录');
      $('guidedStartBtn').style.display = '';
      toast(t('✓ 引导登录成功！'), 'ok');
      loadPool();
    } else if (s.status === 'failed' || s.status === 'cancelled') {
      clearInterval(_guidedPollTimer); _guidedPollTimer = null;
      $('guidedCancelBtn').style.display = 'none';
      $('guidedStartBtn').disabled = false;
      $('guidedStartBtn').textContent = t('🚀 开始引导登录');
      $('guidedStartBtn').style.display = '';
      if (s.status === 'failed') toast(t('✗ 引导登录失败：' + (s.error || s.message || '')), 'bad');
    }
  }catch(_){}
}

async function cancelGuidedLogin(){
  if (!_guidedSessionId) return;
  try{ await api('/admin/guided-login/cancel/' + encodeURIComponent(_guidedSessionId), {method:'POST'}); }catch(_){}
  if (_guidedPollTimer) { clearInterval(_guidedPollTimer); _guidedPollTimer = null; }
  $('guidedCancelBtn').style.display = 'none';
  $('guidedStartBtn').disabled = false;
  $('guidedStartBtn').textContent = t('🚀 开始引导登录');
  $('guidedStartBtn').style.display = '';
  $('guidedStatusLine').textContent = t('已取消引导登录');
}

$('guidedLoginDialog').addEventListener('close', () => {
  if (_guidedPollTimer) { clearInterval(_guidedPollTimer); _guidedPollTimer = null; }
});
$('guidedForm').addEventListener('input', ev => {
  if (ev?.target && ['guidedProxyServer', 'guidedProxyUsername', 'guidedProxyPassword'].includes(ev.target.id) && $('guidedProxyPoolPick')) {
    $('guidedProxyPoolPick').value = '';
  }
});
