import { useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, BatteryCharging, Building2, Download, MapPin, Plus, Recycle, Snowflake } from 'lucide-react';
import { Button, Status } from '../components/ui';
import { api, getApiErrorMessage } from '../lib/api';
import { getIdentity } from '../lib/workspace';
import { downloadJson } from '../lib/actions';
import { createRequestId } from '../lib/requestId';
import { InputForm, type Inputs, type Kind } from './ScenarioInputs';
import './station-energy.css';
import './station-scenarios.css';

const catalog={
  charging:{name:'车队充电',group:'用能调度',icon:BatteryCharging,desc:'按车辆离站时间、桩位与场站余量编排充电。'},
  cold:{name:'冷库预冷',group:'用能调度',icon:Snowflake,desc:'在库温、除霜和最短开机时长约束下安排制冷。'},
  roof:{name:'屋顶改造',group:'资产工程',icon:Building2,desc:'比较翻修与增设光伏的投入、现金流和签审条件。'},
  retirement:{name:'退役追溯',group:'资产工程',icon:Recycle,desc:'逐块登记拆卸、检测、分选和批次签收。'}
} as const;
const kinds=Object.keys(catalog) as Kind[];
const stages:Record<string,string>={draft:'待复核',adopted:'待回执',finished:'已归档',withdrawn:'已撤回'};
const actions:Record<string,string>={adopt:'确认采纳',finish:'登记现场回执',dispatch:'派发现场工单',withdraw:'撤回方案'};
interface Brief {id:string;site:string;kind:Kind;title:string;status:string;revision:number;ready:boolean;conclusion:string;order:string|null;source:string|null}
interface RecordDetail extends Brief {inputs:Inputs;result:{roofOption?:string;metrics:[string,number,string][];columns:string[];rows:(number|string)[][];budget?:{start:string;freeCapacity:number;freePV:number}[];claims:[number,number][]};history:{action:string;detail:string;time:string;actor:string}[];receipt:{receipt:string;note:string;receiver?:string;measured:number;temperature?:number;excursion_minutes?:number;weightDifference?:number;energyDifference?:number;investmentDifference?:number;temperatureMet?:boolean}|null}
const path=(args:Record<string,string>)=>'/overview?'+new URLSearchParams({view:'scenarios',...args});
const err=(e:unknown)=>getApiErrorMessage(e,'操作未完成，请检查输入或刷新记录');
const measureLabel=(kind:Kind)=>({charging:'实际充电量（kWh）',cold:'实测用电量（kWh）',roof:'实际工程投入（元）',retirement:'接收过磅重量（kg）'})[kind];

function Detail({r,write,active,refresh,copy}:{r:RecordDetail;write:boolean;active:boolean;refresh:()=>void;copy:()=>void}){
  const [action,setAction]=useState('');
  const change=useMutation({mutationFn:(f:FormData)=>api.post('/scenarios/plans/'+r.id+'/actions',{
    revision:r.revision,action,roof_option:f.get('roof_option')||null,note:f.get('note'),owner:f.get('owner')||'',receiver:f.get('receiver')||'',receipt:f.get('receipt')||'',
    ...Object.fromEntries(['measured','temperature','excursion_minutes'].filter(k=>f.get(k)!=null&&f.get(k)!=='').map(k=>[k,Number(f.get(k))]))}),
    onSuccess:()=>{setAction('');refresh();}});
  const options=r.status==='draft'?[...(r.ready&&active?['adopt']:[]),...(r.order?[]:['dispatch']),'withdraw']:r.status==='adopted'?[...(r.order?[]:['dispatch']),'finish','withdraw']:[];
  return <section className="energy-sheet sc-detail"><header className="energy-section-head"><div><Status tone={r.status==='finished'?'good':r.ready?'info':'warn'}>{stages[r.status]}</Status><h2>{r.title}</h2><p>{r.site} · {catalog[r.kind].name}</p></div><Button onClick={()=>downloadJson(r.title+'.json',r)}><Download/>导出记录</Button></header>
    <h3>{r.conclusion}</h3>{r.result.roofOption&&<p>采纳方案 · {r.result.roofOption==='repair'?'仅翻修':'翻修并增设光伏'}</p>}{r.result.metrics.length>0&&<dl className="energy-facts">{r.result.metrics.map(([label,v,u])=><div key={label}><dt>{label}</dt><dd>{v.toLocaleString('zh-CN')} <small>{u}</small></dd></div>)}</dl>}
    {r.result.rows.length>0&&<div className="sc-table-wrap"><table><thead><tr>{r.result.columns.map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{r.result.rows.map((line,i)=><tr key={i}>{line.map((x,j)=><td key={j}>{x}</td>)}</tr>)}</tbody></table></div>}
    {r.result.budget&&<details className="energy-help"><summary>查看逐时光伏与容量占用</summary><div className="sc-table-wrap"><table><thead><tr><th>北京时间</th><th>可用负荷 kW</th><th>计划用电 kW</th><th>其中光伏 kW</th></tr></thead><tbody>{r.result.budget.map((b,i)=><tr key={b.start}><td>{new Date(b.start).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})}</td><td>{b.freeCapacity}</td><td>{r.result.claims[i]?.[0]?.toFixed(2)??'—'}</td><td>{r.result.claims[i]?.[1]?.toFixed(2)??'—'}</td></tr>)}</tbody></table></div></details>}
    {r.source&&<p><Link to={'/overview?'+new URLSearchParams({view:'energy',site:r.site,case:r.source})}>回看来源发电诊断</Link></p>}
    {r.order&&<p><Link to={'/work-orders?'+new URLSearchParams({site:r.site,order:r.order})}>查看关联工单 · {r.order}</Link></p>}
    {r.receipt&&<div className="energy-decision"><h3>现场回执</h3><p>{r.receipt.receipt} · {measureLabel(r.kind)} {r.receipt.measured}</p><p>{r.receipt.receiver||''} {r.receipt.note}</p>{r.receipt.energyDifference!=null&&<p>实测比计划电量变化 {r.receipt.energyDifference} kWh</p>}{r.kind==='roof'&&<p>相对采纳方案测算投入的差额 {r.receipt.investmentDifference} 元</p>}{r.kind==='retirement'&&<p>过磅与台账差额 {r.receipt.weightDifference} kg</p>}{r.kind==='cold'&&<p>交班库温 {r.receipt.temperature} °C · 越界 {r.receipt.excursion_minutes} 分钟 · {r.receipt.temperatureMet?'满足登记温控目标':'温控偏差待现场复盘'}</p>}</div>}
    {write&&<div className="sc-actions">{options.map(a=><Button key={a} variant={a==='adopt'||a==='finish'?'primary':'secondary'} aria-expanded={action===a} onClick={()=>{change.reset();setAction(action===a?'':a);}}>{actions[a]}</Button>)}{active&&<Button onClick={copy}>复制并调整参数</Button>}</div>}
    {action&&<form className="energy-subform" onSubmit={e=>{e.preventDefault();change.mutate(new FormData(e.currentTarget));}}>
      {action==='adopt'&&r.kind==='roof'&&<label>采纳的工程方案<select required name="roof_option"><option value="combined">翻修并增设光伏</option><option value="repair">仅翻修</option></select></label>}
      {action==='dispatch'&&<label>执行负责人<input required name="owner" maxLength={80}/></label>}
      {action==='finish'&&<><label>现场凭据或签收单编号<input required name="receipt" maxLength={180}/></label><label>{measureLabel(r.kind)}<input required name="measured" type="number" step="any" min={r.kind==='retirement'?0.001:0}/></label>
      {r.kind==='retirement'&&<label>实际接收方<input required name="receiver"/></label>}{r.kind==='cold'&&<><label>实测交班库温（°C）<input required name="temperature" type="number" step="any"/></label><label>温度越界时长（分钟）<input required name="excursion_minutes" type="number" min={0}/></label></>}</>}
      <label>依据与说明<textarea required minLength={3} maxLength={500} name="note"/></label>{change.isError&&<p role="alert">{err(change.error)}</p>}<Button type="submit" loading={change.isPending} variant="primary">提交{actions[action]}</Button></form>}
    <details className="energy-help"><summary>操作记录 · {r.history.length}</summary>{r.history.map((h,i)=><p key={i}>{h.time.slice(0,16).replace('T',' ')} UTC · {actions[h.action.split('.')[1]]??'建立方案'} · {h.detail}</p>)}</details>
  </section>;
}

function Trace({site}:{site:string}){
  const [serial,setSerial]=useState('');
  const lookup=useQuery({queryKey:['scene-trace',site,serial],enabled:!!serial,retry:false,queryFn:async()=>
    (await api.get<{data:Brief&{module:{location:string;mass:number};grade:string;destination:string;receipt:{receiver:string;receipt:string}|null}}>('/scenarios/trace',{params:{site,serial}})).data.data});
  return <section className="energy-sheet"><h2>按组件序列号追溯</h2><form className="sc-actions" onSubmit={e=>{e.preventDefault();setSerial(String(new FormData(e.currentTarget).get('serial')).trim());}}>
    <label>组件序列号<input name="serial" required maxLength={100}/></label><Button type="submit">查询去向</Button></form>
    {serial&&<div role="status">{lookup.isError?err(lookup.error):lookup.isPending?'正在查询…':lookup.data&&<><p>{lookup.data.module.location} · {lookup.data.grade} · {lookup.data.module.mass} kg</p><p>{lookup.data.receipt?'已签收 · '+lookup.data.receipt.receiver+' · '+lookup.data.receipt.receipt:'计划交接至 '+lookup.data.destination}</p><Link to={path({site,kind:'retirement',plan:lookup.data.id})}>{lookup.data.title} · 查看批次</Link></>}</div>}</section>;
}

export default function StationScenarios({activeSite}:{activeSite:string}){
  const [q,setQ]=useSearchParams(),cache=useQueryClient();
  const identity=useQuery({queryKey:['identity'],queryFn:getIdentity});
  const stations=useQuery({queryKey:['energy-sites'],queryFn:async()=>(await api.get<{data:string[]}>('/energy/sites')).data.data});
  const wanted=q.get('site')||activeSite,site=stations.data?.includes(wanted)?wanted:q.has('site')?'':stations.data?.[0]??'';
  const candidate=q.get('kind') as Kind,kind=kinds.includes(candidate)?candidate:null,id=q.get('plan')||'',creating=q.get('new')==='1';
  const page=Math.max(1,Math.floor(Number(q.get('page'))||1));
  const caps=useQuery({queryKey:['scene-cap',site],enabled:!!site,queryFn:async()=>(await api.get<{data:{enabled:Kind[]}}>('/scenarios/station',{params:{site}})).data.data});
  const plans=useQuery({queryKey:['scene-list',site,kind,page],enabled:!!site,queryFn:async()=>(await api.get<{data:Brief[];more:boolean}>('/scenarios/plans',{params:{site,kind:kind||undefined,page}})).data});
  const detail=useQuery({queryKey:['scene-detail',site,id],enabled:!!site&&!!id,queryFn:async()=>(await api.get<{data:RecordDetail}>('/scenarios/plans/'+id)).data.data,retry:false});
  const record=detail.data?.site===site?detail.data:null,enabled=caps.data?.enabled??[];
  const write=['admin','operator'].includes(identity.data?.role||''),admin=identity.data?.role==='admin';
  function go(args:Record<string,string>){setQ({view:'scenarios',site,...args});}
  function refresh(){for(const k of ['scene-cap','scene-list','scene-detail','scene-pending','scene-trace','workflow-orders','workspace'])void cache.invalidateQueries({queryKey:[k]});}
  const toggle=useMutation({mutationFn:(k:Kind)=>api.post('/scenarios/station',{site,kind:k,enabled:!enabled.includes(k)}),onSuccess:refresh});
  const retryKey=useRef({payload:'',id:''});
  const create=useMutation({mutationFn:async({inputs,title}:{inputs:Inputs;title:string})=>{
    const body={site,kind,title,inputs,source_id:q.get('source')||record?.source||null};
    const hash=JSON.stringify(body);
    if(retryKey.current.payload!==hash)retryKey.current={payload:hash,id:createRequestId()};
    return (await api.post('/scenarios/plans',{...body,request_key:retryKey.current.id})).data.data as Brief;
  },onSuccess:r=>{retryKey.current={payload:'',id:''};refresh();go({plan:r.id,kind:r.kind});}});
  const from=q.get('source'),sourceParams=from?{source:from}:{} as Record<string,string>;
  return <div className="page energy-page sc-page"><nav className="energy-tabs" aria-label="场站视图"><Link to="/overview">巡检态势</Link><Link to={'/overview?'+new URLSearchParams({view:'energy',site})}>发电诊断</Link><span aria-current="page">场站业务</span></nav>
    <header className="field-heading sc-heading"><div><h1>场站业务</h1><p>用能调度、资产改造与退役交接</p></div><Link className="button" to={'/dashboard?'+new URLSearchParams({site})}><ArrowLeft size={16}/>运维中心</Link></header>
    <div className="energy-toolbar"><label><MapPin size={17}/>场站 <select aria-label="业务场站" value={site} onChange={e=>go({site:e.target.value})}><option value="" disabled>选择授权场站</option>{stations.data?.map(x=><option key={x}>{x}</option>)}</select></label>
      {(kind||id)&&<Button onClick={()=>go(sourceParams)}><ArrowLeft/>全部业务</Button>}</div>
    {stations.isError||caps.isError?<p role="alert">{err(stations.error||caps.error)}</p>:!site||caps.isPending?<p role="status">{stations.isPending?'正在读取场站':!site?'请选择已获授权的场站；新账号可联系管理员授权。':'正在读取本站业务'}</p>:<>
      {!kind&&!id&&<section className="energy-sheet sc-catalog">{['用能调度','资产工程'].map(group=>{
        const visible=kinds.filter(k=>catalog[k].group===group&&(admin||enabled.includes(k)));
        return visible.length>0&&<div key={group}><h2>{group}</h2>{visible.map(k=>{
          const item=catalog[k], Icon=item.icon;
          return <div key={k} className="sc-business"><Icon/><div><h3>{item.name}</h3><p>{item.desc}</p></div>
            {enabled.includes(k)?<Link className="button" to={path({site,kind:k,...sourceParams})}>进入<ArrowRight size={15}/></Link>
            :<Button loading={toggle.isPending} onClick={()=>toggle.mutate(k)}>启用{item.name}</Button>}</div>;
        })}</div>;
      })}{!admin&&!enabled.length&&<p>本站尚未启用场站业务，已有方案可在下方查询。</p>}
      {toggle.isError&&<p role="alert">{err(toggle.error)}</p>}</section>}
      {kind&&!id&&!creating&&<header className="sc-kind"><div><h2>{catalog[kind].name}</h2><p>{catalog[kind].desc}</p></div>{enabled.includes(kind)&&write&&<Button variant="primary" onClick={()=>go({kind,new:'1',...sourceParams})}><Plus/>新建方案</Button>}</header>}
      {kind&&!id&&!creating&&!enabled.includes(kind)&&<p>本站尚未启用{catalog[kind].name}。{admin?'可在下方业务设置中启用。':'启用权限由场站管理员管理。'}</p>}
      {kind==='retirement'&&!id&&!creating&&<Trace key={site} site={site}/>}
      {creating&&kind&&write&&enabled.includes(kind)?<><h2>{catalog[kind].name} · 新建方案</h2>{id&&!record?<p role="status">{detail.isError?err(detail.error):detail.isPending?'正在读取原参数…':'记录不属于当前场站'}</p>:<InputForm key={site+kind+(record?.id??'')} kind={kind} source={record?.inputs} pending={create.isPending} error={create.isError?err(create.error):''} submit={(inputs,title)=>create.mutate({inputs,title})}/>}</>:id?
        record?<Detail key={id} r={record} write={write} active={enabled.includes(record.kind)} refresh={refresh} copy={()=>go({kind:record.kind,plan:id,new:'1'})}/>:<p role="status">{detail.isError?err(detail.error):detail.isPending?'正在读取方案…':'记录不属于当前场站'}</p>:
        <section className="energy-sheet"><h2>{kind?'业务记录':'本站最近方案'}</h2>{plans.isError?<p role="alert">{err(plans.error)}</p>:plans.isPending?<p>正在读取记录…</p>:!plans.data?.data.length?<p>尚无业务记录。选择本站已启用的业务，填入现场数据即可建立方案。</p>:<ul className="energy-list">{plans.data.data.map(r=><li key={r.id}><Link to={path({site,kind:r.kind,plan:r.id})}><div><strong>{r.title}</strong><small>{catalog[r.kind].name} · {r.conclusion}</small></div><span>{stages[r.status]}</span><ArrowRight size={16}/></Link></li>)}</ul>}
        {(page>1||plans.data?.more)&&<footer><Button disabled={page===1} onClick={()=>go({...kind?{kind}:{},page:String(page-1)})}>上一页</Button> {page} <Button disabled={!plans.data?.more} onClick={()=>go({...kind?{kind}:{},page:String(page+1)})}>下一页</Button></footer>}</section>}
      {kind&&admin&&!creating&&!id&&<details className="energy-help"><summary>本站业务设置</summary><Button loading={toggle.isPending} onClick={()=>toggle.mutate(kind)}>{enabled.includes(kind)?'暂停新建与采纳':'启用'+catalog[kind].name}</Button>{toggle.isError&&<p role="alert">{err(toggle.error)}</p>}</details>}
    </>}</div>;
}

