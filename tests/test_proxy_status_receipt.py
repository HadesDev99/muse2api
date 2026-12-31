"""Regression for saved-proxy status and verified draft-to-save handoff; no real network."""
import argparse,copy,json,os,sys,tempfile,time
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch,Mock

parser=argparse.ArgumentParser()
parser.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--probe-only',action='store_true')
args=parser.parse_args()
sys.path.insert(0,str(args.source / 'src'))
sys.path.insert(0,str(args.source))
with tempfile.TemporaryDirectory(prefix='muse-proxy-status-') as home:
 os.environ.update(MUSE2API_HOME=home,MUSE2API_PROFILE_ROOT=home,MUSE2API_KEY='fixture-only')
 from muse2api import app
 original={'server':'socks5://127.0.0.1:1080','username':'fixture','password':'fixture-secret'}
 candidate={'server':'socks5://127.0.0.1:1081','username':'draft','password':'draft-secret'}
 @contextmanager
 def route(proxy):yield {'proxies':{}}
 session=Mock();session.__enter__=Mock(return_value=session);session.__exit__=Mock(return_value=False)
 response=Mock(status_code=200);response.json.return_value={'ip':'198.51.100.9'}
 session.get.return_value=response
 def account():
  a=app.store.add_account({'hatch_sess':'fixture-cookie-'+str(len(app.store.accounts))},'fixture')
  app.store.update_account(a['id'],proxy=copy.deepcopy(original),ok=True,note='healthy-fixture')
  return a['id']
 def test(aid,proxy):
  req=app.ProxyTestRequest(proxy=app.AccountProxy(**proxy))
  with patch.object(app,'request_proxy_context',route),patch('requests.Session',return_value=session),patch.object(app.engine,'renew_session_http',return_value={'status':'assigned'}):
   return app.test_account_proxy(aid,req)
 def save(aid,proxy):
  return app.patch_account(aid,app.AccountPatch(proxy=app.AccountProxy(**proxy)))
 aid=account();before=copy.deepcopy(app.store.get_account(aid))
 result=test(aid,original)
 stored=app.store.get_account(aid)
 print(json.dumps({'case':'saved_proxy_test_with_request_body','tested_saved_proxy':result['tested_saved_proxy'],
                   'status_persisted':stored.get('proxy_status',{}).get('proxy_reachable') is True,
                   'account_health_preserved':stored['ok']==before['ok']}),flush=True)
 assert stored.get('proxy_status',{}).get('proxy_reachable') is True
 assert result['tested_saved_proxy'] is True
 assert stored['proxy']==before['proxy'] and stored['ok']==before['ok']
 if args.probe_only:raise SystemExit(0)
 aid=account();before=copy.deepcopy(app.store.get_account(aid));before_rows=app.store._db.execute("SELECT id, payload FROM accounts ORDER BY seq").fetchall()
 result=test(aid,candidate)
 assert not result['tested_saved_proxy'] and app.store.get_account(aid)==before
 assert app.store._db.execute("SELECT id, payload FROM accounts ORDER BY seq").fetchall()==before_rows
 record=save(aid,candidate)
 assert record['proxy_status']['proxy_reachable'] and record['proxy_status']['checked_at']
 assert app.store.get_account(aid)['ok'] is None  # transport proof never marks browser health good
 assert 'draft-secret' not in json.dumps(record) and 'fixture-cookie' not in json.dumps(record)
 print('PASS: unsaved draft leaves account bytes unchanged; exact save adopts server-observed status')
 for change in ['password','server','cookies','expired']:
  aid=account();test(aid,candidate)
  new=copy.deepcopy(candidate)
  if change=='password':new['password']='different-secret'
  elif change=='server':new['server']='socks5://127.0.0.1:1082'
  elif change=='cookies':app.store.update_account(aid,cookies={'hatch_sess':'replaced-cookie'})
  else:app._PROXY_TEST_RECEIPTS[aid]['at']-=app._PROXY_TEST_RECEIPT_TTL+1
  record=save(aid,new)
  assert not record.get('proxy_status'),change
 print('PASS: different credentials, route, Cookie or expired proof never inherit success')
 aid=account();test(aid,candidate);save(aid,candidate)
 test(aid,candidate)
 assert app.store.get_account(aid)['proxy_status']['proxy_reachable']
 save(aid,candidate)
 assert app.store.get_account(aid)['proxy_status']['proxy_reachable']
 aid=account();test(aid,candidate);app.patch_account(aid,app.AccountPatch(proxy=None))
 assert aid not in app._PROXY_TEST_RECEIPTS
 aid=account();test(aid,candidate);app.del_account(aid)
 assert aid not in app._PROXY_TEST_RECEIPTS
 print('PASS: retesting same route and repeated saves retain status; remove/delete clear receipts')
 aid=account()
 failed_candidate={'server':'socks5://127.0.0.1:1083','username':'draft','password':'draft-secret'}
 response.status_code=502
 result=test(aid,failed_candidate);record=save(aid,failed_candidate)
 assert result['proxy_reachable'] is False and record['proxy_status']['proxy_reachable'] is False
 response.status_code=200
 print('PASS: failed tests remain failed after saving; never manufacture a green result')

# Exercise the actual account-row proxy status helper (exception-only indicator).
import subprocess
pool_tab=(args.source/'web'/'src'/'components'/'tabs'/'PoolTab.tsx').read_text()
start=pool_tab.index('export function getProxyStatusMeta(');end=pool_tab.index('\nexport function PoolTab(',start)
renderer=pool_tab[start:end].replace('export function getProxyStatusMeta(','function getProxyStatusMeta(')
# Strip TypeScript parameter/return annotations for direct Node execution
import re
renderer=re.sub(
 r'account:\s*Account,\s*tr:\s*\(key:\s*TextKey\)\s*=>\s*string,\s*matchedProxy\?:\s*ProxyPoolEntry\s*\):\s*\{[^}]+\}\s*\|\s*null',
 'account, tr, matchedProxy)',
 renderer,
)
script="const vm=require('node:vm');const renderer="+json.dumps(renderer)+";"+"""
const cases=[
 [{}, undefined, null],
 [{checked_at:1,proxy_reachable:true}, undefined, null],
 [{checked_at:1,proxy_reachable:null}, undefined, null],
 [{checked_at:1,proxy_reachable:false}, undefined, 'proxy_failed'],
 [{}, {kind:'wireguard',enabled:true,running:true,status:{ok:true,checked_at:10}}, null],
 [{}, {kind:'wireguard',enabled:true,running:false,status:{ok:true,checked_at:10}}, 'proxy_failed'],
 [{}, {kind:'http',enabled:false,status:{ok:false,auto_disabled:true,checked_at:10}}, 'proxy_failed'],
 [{checked_at:5,proxy_reachable:true}, {kind:'http',enabled:true,status:{ok:false,checked_at:10}}, 'proxy_failed'],
 [{checked_at:5,proxy_reachable:false}, {kind:'http',enabled:true,status:{ok:true,checked_at:10}}, null],
 [{checked_at:15,proxy_reachable:false}, {kind:'http',enabled:true,status:{ok:true,checked_at:10}}, 'proxy_failed']
];
for(const [status,matchedProxy,expected] of cases){
 const ctx={account:{proxy:{server:'socks5://fixture:1080'},proxy_status:status},tr:k=>k,matchedProxy};
 const value=vm.runInNewContext(renderer+';getProxyStatusMeta(account, tr, matchedProxy)',ctx);
 const got=value?value.label:null;
 if(got!==expected)throw Error('Wrong label: expected '+expected+' got '+JSON.stringify(value));
}
console.log('PASS: exception-only proxy status rendering across manual and pool states');
"""
done=subprocess.run(['node','-e',script],capture_output=True,text=True)
print(done.stdout,end='');assert done.returncode==0,done.stderr
