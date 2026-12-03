import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Bot, Download, PlugZap, RefreshCw, Save, Users } from 'lucide-react';
import { Button, Field, Status } from '../components/ui';
import { downloadJson, notify } from '../lib/actions';
import { getAIProviders, getApiErrorMessage, getSystemReadiness, testAIProvider } from '../lib/api';
import { getIdentity } from '../lib/workspace';
import './resource-workspace.css';

const tabs = [{ id:'integrations', label:'连接诊断', icon:PlugZap }, { id:'ai', label:'AI 路由', icon:Bot }, { id:'access', label:'账号与权限', icon:Users }];
const roles: Record<string,string> = {admin:'管理员', operator:'运维人员', pilot:'飞手', researcher:'研究员', auditor:'审计员'};
const policies = [
  { action:'创建巡检任务', roles:['admin','operator','pilot'] },
  { action:'提交原图 / 视频复核派工', roles:['admin','operator'] },
  { action:'异常状态复核', roles:['admin','operator','researcher'] },
  { action:'创建和更新工单', roles:['admin','operator'] },
  { action:'读取审计记录', roles:['admin','auditor'] },
  { action:'实际调用 AI 连接测试', roles:['admin'] },
];
function readPreference() {
  try { return localStorage.getItem('sentinel_ai_provider') ?? 'auto'; }
  catch { return 'auto'; }
}
export default function AdminPage() {
  const [params] = useSearchParams();
  const requested = params.get('view') ?? params.get('section');
  const view = tabs.find(item => item.id === requested)?.id ?? 'integrations';
  const identity = useQuery({queryKey:['identity'],queryFn:getIdentity});
  const readiness = useQuery({queryKey:['platform-readiness'],queryFn:getSystemReadiness,staleTime:30_000});
  const providers = useQuery({queryKey:['ai-providers'],queryFn:async()=>(await getAIProviders()).providers});
  const [provider,setProvider] = useState(readPreference), [testing,setTesting] = useState(false);
  const [savedProvider,setSavedProvider] = useState(readPreference);
  const activeProvider = provider === 'auto' ? providers.data?.find(item=>item.default) : providers.data?.find(item=>item.id===provider);
  const save = () => {
    try { localStorage.setItem('sentinel_ai_provider',provider); setSavedProvider(provider); notify('AI 路由偏好已保存','仅保存在当前浏览器；服务配置仍由后端管理。'); }
    catch { notify('保存失败','浏览器存储不可用。','error'); }
  };
  const test = async () => {
    if (testing || !activeProvider?.configured || identity.data?.role !== 'admin') return;
    if (!window.confirm('将向当前提供商发起一次实际模型请求，可能产生费用。继续测试？')) return;
    setTesting(true);
    try { const result = await testAIProvider(activeProvider.id); notify('模型调用成功',`${result.provider} / ${result.model} · ${Math.round(result.latencyMs)} ms`); }
    catch(caught) { notify('模型调用失败',getApiErrorMessage(caught),'error'); }
    finally { setTesting(false); }
  };
  return <div className="page resource-workspace platform-settings" data-resource-view={view}>
    <header className="resource-heading"><h1>平台设置</h1></header>
    <nav className="resource-tabs" aria-label="平台设置视图">{tabs.map(({id,label,icon:Icon})=>{const next=new URLSearchParams(params);next.set('view',id);next.delete('section');return <Link key={id} to={`/settings?${next}`} aria-current={view===id?'page':undefined}><Icon />{label}</Link>;})}</nav>
    <section className="resource-body" aria-label={tabs.find(item=>item.id===view)?.label}>
    {view==='integrations'?<>
      <div className="resource-toolbar"><span>{readiness.data ? `检查于 ${new Date(readiness.data.checkedAt).toLocaleTimeString('zh-CN')}` : '连接状态待读取'}</span><Button disabled={readiness.isFetching} onClick={()=>void readiness.refetch()}><RefreshCw />重新检查</Button></div>
      {readiness.isError?<div className="resource-message" role="alert">{getApiErrorMessage(readiness.error)}</div>:readiness.isPending?<p role="status">正在检查后端服务…</p>:<div className="connection-register">{readiness.data?.services.map(service=><article key={service.id}><div><h2>{service.name}</h2><p>{service.detail}</p></div><Status tone={service.status==='healthy'?'good':service.status==='degraded'?'warn':'neutral'}>{{healthy:'就绪',degraded:'需处理',demo:'演示',disabled:'未启用'}[service.status]}</Status>{service.latencyMs!=null?<span>{service.latencyMs.toFixed(0)} ms</span>:null}</article>)}</div>}
      <div className="resource-context-links"><Link to="/command-center">视频接入与现场巡检</Link><Link to="/analysis?submit=1">原图接入与分析</Link><Link to="/settings?view=ai">AI 提供商配置</Link></div>
      <details className="resource-disclosure"><summary>接入与部署边界<span>存储 / 通知 / 安全</span></summary><dl className="resource-policy"><div><dt>无人机接入</dt><dd>巡检录像与 HLS 接入不发送飞控指令。RTSP / RTMP 需外部网关转换，无设备连接不显示“在线”。</dd></div><div><dt>证据与存储</dt><dd>哈希、时间来源与配准记录跟随分析任务留存；本页不推测磁盘容量，也不修改后端存储配置。</dd></div><div><dt>通知</dt><dd>保留平台内通知。外部 Webhook、短信、邮件尚无管理接口。</dd></div><div><dt>安全与保留</dt><dd>后端使用 bcrypt、JWT 与接口角色检查。SSO、MFA、批量会话撤销及自动保留策略需另行接入。</dd></div></dl>{readiness.data?.safetyBoundary?<p className="resource-message">{readiness.data.safetyBoundary}</p>:null}</details>
    </>:null}
    {view==='ai'?<>
      <div className="resource-toolbar"><span>{provider!==savedProvider?'存在未保存的路由偏好':'当前浏览器的模型路由偏好'}</span><Button variant="primary" disabled={!activeProvider || provider===savedProvider} onClick={save}><Save />保存偏好</Button></div>
      {providers.isError?<div className="resource-message" role="alert">未能读取提供商状态。<Button onClick={()=>void providers.refetch()}><RefreshCw />重试</Button></div>:providers.isPending?<p role="status">正在读取提供商…</p>:<>
      <Field label="模型路由"><select value={provider} disabled={testing} onChange={event=>setProvider(event.target.value)}><option value="auto">自动路由</option>{providers.data?.map(item=><option key={item.id} value={item.id} disabled={!item.configured}>{item.label}{item.configured?'':' · 未配置'}</option>)}{provider!=='auto'&&!providers.data?.some(item=>item.id===provider)?<option value={provider}>已保存的提供商不可用</option>:null}</select></Field>
      <dl className="resource-policy"><div><dt>当前提供商</dt><dd>{activeProvider?.label??'不可用，请重新选择路由'}</dd></div><div><dt>模型标识</dt><dd>{activeProvider?.model??'未读取'}</dd></div><div><dt>凭据状态</dt><dd>{activeProvider?.configured?'服务端已配置，连通性需测试':'尚未配置'}</dd></div><div><dt>协议</dt><dd>{activeProvider?.mode==='local'?'平台本地解释器':activeProvider?'OpenAI-compatible':'未读取'}</dd></div></dl>
      <div className="resource-row-actions"><Button loading={testing} disabled={!activeProvider?.configured || identity.data?.role!=='admin'} onClick={()=>void test()}><RefreshCw />实际调用测试</Button><span className="resource-muted">管理员操作 · 可能产生调用费用</span></div>
      <details className="resource-disclosure"><summary>已注册的提供商<span>{providers.data?.length??0} 个</span></summary><div className="connection-register">{providers.data?.map(item=><article key={item.id}><div><h2>{item.label}</h2><p>{item.model}</p></div><Status tone={item.configured?'info':'neutral'}>{item.configured?'已配置':'未配置'}</Status></article>)}</div></details>
      <p className="resource-message">API Key、服务地址、超时与默认路由仅由后端配置，前端不存储密钥；页面上下文经裁剪后发送。</p>
      </>}
    </>:null}
    {view==='access'?<>
      <div className="resource-toolbar"><span>当前登录账号</span><Button disabled={!identity.data} onClick={()=>downloadJson('current-account-access.json',{account:identity.data,interfacePolicies:policies,scope:'documentation_not_permission_change',exportedAt:new Date().toISOString()})}><Download />导出权限说明</Button></div>
      {identity.isError?<p role="alert" className="resource-message">{getApiErrorMessage(identity.error)}</p>:identity.isPending?<p role="status">正在读取账号…</p>:<dl className="resource-policy"><div><dt>姓名</dt><dd>{identity.data?.name}</dd></div><div><dt>工作邮箱</dt><dd>{identity.data?.email}</dd></div><div><dt>当前角色</dt><dd>{roles[identity.data?.role??'']??identity.data?.role}</dd></div></dl>}
      <h2 className="resource-subheading">接口权限范围</h2><div className="resource-table-wrap"><table className="resource-table"><thead><tr><th>操作</th><th>允许角色</th><th>当前账号</th></tr></thead><tbody>{policies.map(policy=><tr key={policy.action}><td>{policy.action}</td><td>{policy.roles.map(role=>roles[role]).join('、')}</td><td><Status tone={!identity.data?'neutral':policy.roles.includes(identity.data.role)?'info':'neutral'}>{!identity.data?'待读取':policy.roles.includes(identity.data.role)?'角色允许':'无此操作权限'}</Status></td></tr>)}</tbody></table></div>
      <details className="resource-disclosure"><summary>团队与认证管理<span>尚未接入管理接口</span></summary><p className="resource-message">账号列表、邀请邮件、暂停账号与撤销会话目前没有管理 API，已移除模拟成功的按钮。账号变更需管理员通过后端维护；权限说明不替代接口鉴权。</p></details>
    </>:null}
    </section>
  </div>;
}
