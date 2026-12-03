import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Activity, ArrowLeft, ArrowRight, ClipboardList, Download, FileUp, MapPin, SlidersHorizontal } from 'lucide-react';
import { api, getApiErrorMessage } from '../lib/api';
import { getIdentity } from '../lib/workspace';
import { downloadJson } from '../lib/actions';
import { Button, Status } from '../components/ui';
import { MeasurementScope, type Scope } from './MeasurementScope';
import './station-energy.css';

interface Summary {
  id: string; site: string; asset: string; target: string; reference: string;
  first: string; last: string; state: 'review'|'observe'|'insufficient';
  loss: number|null; order: string|null; orderStatus: string|null; verified: boolean; deferred:boolean; revision:number;
}
type WindowRelation = 'within'|'before'|'after'|'gap'|'unknown';
interface TimedEvidence {
  id:string; mission:string; location:string; type?:string;
  detectedAt?:string|null; windowRelation?:WindowRelation; offsetSeconds?:number|null; matchedStart?:string|null;
}
const relationText = {within:'有效计量时段内',before:'观察期前',after:'观察期后',gap:'该时段缺少可比电量',unknown:'时段待核实'};

interface Detail extends Summary {
  note:string;
  inputs: { scope?:Scope; pilot?:{location:string;target:string;reference:string;beforeCount:number;afterCount:number;pairs:number;share:number;healthyRatio:number;beforeRatio:number;afterRatio:number;basis:string};shareSource?:'manual'|'pilot'; asset: string; reference_asset: string; price: number|null; cost: number|null; share: number|null; fileHash: string; source:{unit:string; unpaired:number; reset:number; duplicates:number}; evidence?:TimedEvidence|null };
  analysis: { version: string; reason: string; used: number; total: number; excluded: Record<string,number>;
    actual?: number; expected?: number; low?: number; high?: number; net?: number|null;
    baseline: { days: number; points: number; ratio: number; validationError:number; low: number; high: number }|null;
    trend: {start:string; actual:number; expected:number}[] };
  verification: { actual:number; projectedBefore:number; value:number|null; delta:number; used:number; net:number|null; actualCost:number; first:string; last:string }|null;
}
const fmt = (n?:number|null) => n == null ? '—' : n.toLocaleString('zh-CN',{maximumFractionDigits:2});
const time = (v:string) => new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false});
const stateText = { review:'待现场复核', observe:'继续观察', insufficient:'数据待补充' };
const exclusions:Record<string,string> = {curtailed:'限发', offline:'停机',invalid:'无效',reference_range:'偏离基线出力范围'};
const pathFor = (site:string,id?:string) => '/overview?' + new URLSearchParams({view:'energy',site,...(id?{case:id}:{})});
const header = 'start,phase,target_kwh,reference_kwh,state';

function downloadTemplate() {
  const url = URL.createObjectURL(new Blob(['\ufeff'+header+'\r\n'],{type:'text/csv;charset=utf-8'}));
  const link = document.createElement('a'); link.href=url; link.download='双表15分钟区间电量.csv'; link.click();
  window.setTimeout(()=>URL.revokeObjectURL(url),1000);
}

async function fileText(data:FormData) {
  const f=data.get('csv');
  if (!(f instanceof File) || !f.size || f.size>600000) throw new Error('请选择小于 600 KB 的 UTF-8 CSV 文件');
  return f.text();
}
function errorText(e:unknown) {
  return getApiErrorMessage(e,e instanceof Error && !('response' in e) ? e.message : '提交失败，请核对输入并重试');
}
function FormatHelp({after=false}:{after?:boolean}) {
  return <details className="energy-help"><summary>查看表格格式与采样要求</summary>
    <p>每行是两台独立设备同一刻钟的区间发电量，单位 kWh。也支持两列区间平均功率 target_kw / reference_kw 和两列累计表读数 target_total_kwh / reference_total_kwh。功率自动乘 0.25 小时，累计读数仅在相邻刻钟作差；断档与回拨单列记录。优先选择同朝向、相近遮挡的健康设备作对照。</p>
    <code>{header}</code>
    <p>示例行（仅说明格式）</p><code>{'2026-01-12T10:00:00+08:00,'+(after?'after':'baseline')+',8.4,8.7,normal'}</code>
    <p>{after?'阶段填 after；全部区间须晚于工单关闭时刻。':'健康历史填 baseline，至少跨 3 天、24 个有效区间。随后观察期填 inspect，至少 8 个可比区间。'} 状态填 normal（正常）、curtailed（限发）、offline（停机）或 invalid（无效）。每份最多 4,000 行。</p>
    <Button onClick={downloadTemplate}><Download/>下载空白 CSV</Button></details>;
}
function ImportForm({site,opened}:{site:string;opened:(id:string)=>void}) {
  const mutation=useMutation({mutationFn:async(data:FormData)=>{
    const optional=(key:string)=>data.get(key)===''?null:Number(data.get(key));
    const pct=optional('share');
    return (await api.post('/energy/cases',{site,asset:data.get('asset'),reference_asset:data.get('reference_asset'),
      target:data.get('target'),reference:data.get('reference'),csv:await fileText(data),
      price:optional('price'),cost:optional('cost'),share:pct===null?null:pct/100})).data.data;
  },onSuccess:r=>opened(r.id)});
  return <form className="energy-sheet" onSubmit={e=>{e.preventDefault();mutation.mutate(new FormData(e.currentTarget));}}>
    <h2>导入双表计量</h2><p>选取本站一个待查设备和一个健康对照，分别填入现场编号。</p>
    <div className="energy-fields">{[['asset','待查设备'],['target','待查表号'],['reference_asset','对照设备'],['reference','对照表号']].map(([key,label])=><label key={key}>{label}<input name={key} required maxLength={key.includes('asset')?120:80}/></label>)}</div>
    <label>历史与观察期 CSV<input type="file" name="csv" required accept=".csv,text/csv"/></label>
    <FormatHelp/>
    <details className="energy-help"><summary>同时评估清洗收益（选填）</summary><p>按与观察期等长、出力可比的下一窗口估算。价格按本站增量电量的实际用途填写，可恢复比例由现场试洗或既有记录确定。</p>
    <div className="energy-fields">{[['price','增量价值（元/kWh）','100'],['cost','本次作业成本（元）','10000000'],['share','可通过清洗恢复（%）','100']].map(([name,label,max])=><label key={name}>{label}<input name={name} type="number" min="0" max={max} step="any"/></label>)}</div></details>
    {mutation.error&&<p role="alert">{errorText(mutation.error)}</p>}
    <Button type="submit" variant="primary" loading={mutation.isPending}><FileUp/>导入并分析</Button></form>;
}

function DailyChart({rows}:{rows:Detail['analysis']['trend']}) {
  const days=new Map<string,{actual:number;expected:number}>();
  for(const r of rows){
    const d=new Date(new Date(r.start).getTime()+8*3600_000).toISOString().slice(0,10);
    const pair=days.get(d)??{actual:0,expected:0};
    pair.actual+=r.actual; pair.expected+=r.expected; days.set(d,pair);
  }
  const list=Array.from(days), max=Math.max(1,...list.map(([,v])=>Math.max(v.actual,v.expected)));
  return <div className="energy-chart"><div className="energy-chart-legend"><h3>有效时段电量</h3><span>基线 / 实测 · kWh</span></div>
    <div className="energy-chart-scroll">{list.map(([day,v])=><div className="energy-chart-row" key={day}><time>{day}</time><div aria-hidden="true">
      <i style={{width:(100*v.expected/max)+'%'}}/><b style={{width:(100*v.actual/max)+'%'}}/></div><span>{fmt(v.expected)} / <strong>{fmt(v.actual)}</strong></span></div>)}</div></div>;
}

function EvidenceTime({entry}:{entry:TimedEvidence}) {
  const relation=entry.windowRelation??'unknown';
  const seconds=entry.offsetSeconds;
  const distance=seconds==null?'':seconds<60?fmt(seconds)+' 秒':seconds<3600?fmt(seconds/60)+' 分钟':seconds<86400?fmt(seconds/3600)+' 小时':fmt(seconds/86400)+' 天';
  return <section className="energy-evidence-time" data-concurrent={relation==='within'} aria-label="影像时间核对">
    <header><strong>{entry.location}</strong><Status tone={relation==='within'?'info':'warn'}>{relationText[relation]}</Status></header>
    <dl><div><dt>巡检事件时间</dt><dd>{entry.detectedAt?time(entry.detectedAt):'待补录'}</dd></div>
    <div><dt>{relation==='within'?'对应计量区间':'最近有效区间'} · 北京时间</dt><dd>{entry.matchedStart?time(entry.matchedStart)+' 起 15 分钟':'待核实'}</dd></div></dl>
    {relation!=='within'&&<p>{distance?'距有效区间边界 '+distance+'。':''}作为现场复核线索，需另行核实少发发生时的组件状态。</p>}
  </section>;
}

function CaseView({record:r,canWrite,refresh}:{record:Detail;canWrite:boolean;refresh:()=>void}) {
  const [action,setAction]=useState('');
  const [match,setMatch]=useState('');
  const [evidenceId,setEvidenceId]=useState('');
  const [estimateSource,setEstimateSource]=useState<'manual'|'pilot'>(r.inputs.shareSource??'manual');
  const evidence=useQuery({queryKey:['energy-evidence',r.id,r.revision,match],enabled:action==='order'&&!!r.inputs.scope,queryFn:async({signal})=>
    (await api.get<{data:TimedEvidence[]}>('/energy/cases/'+r.id+'/evidence',{params:{q:match},signal})).data.data});

  const selectedEvidence=evidence.data?.find(row=>row.id===evidenceId);
  const mutation=useMutation({mutationFn:async(data:FormData)=>{
    if(action==='pilot') return api.post('/energy/cases/'+r.id+'/pilot',{revision:r.revision,csv:await fileText(data),
      target:data.get('pilotTarget'),reference:data.get('pilotReference'),location:data.get('pilotLocation'),basis:data.get('basis')});
    if(action==='after') return api.post('/energy/cases/'+r.id+'/verify',{csv:await fileText(data),actual_cost:Number(data.get('cost'))});
    if(['defer','resume','estimate'].includes(action)){
      return api.post('/energy/cases/'+r.id+'/review',{revision:r.revision, action,reason:data.get('reason'),
        ...(action==='estimate'?{price:Number(data.get('price')),cost:Number(data.get('cost')),share_source:estimateSource,share:estimateSource==='pilot'?null:Number(data.get('share'))/100}:{})});
    }
    return api.post('/energy/cases/'+r.id+'/dispatch',{revision:r.revision,evidence_id:data.get('evidence')||null,owner:data.get('owner'),reason:data.get('reason'),kind:data.get('kind')});
  },onSuccess:()=>{setAction('');refresh();}});
  const a=r.analysis, base=a.baseline, net=a.net;
  const meterUrl='/assets?'+new URLSearchParams({view:'meters',site:r.site,q:r.target});
  return <section className="energy-sheet"><header className="energy-section-head"><div><h2>{r.asset}</h2><p><Link to={meterUrl}>{r.target}</Link> 与 {r.inputs.reference_asset} · {r.reference} 对照</p></div>
    <Button onClick={()=>downloadJson('发电诊断-'+r.id+'.json',r)}><Download/>导出记录</Button></header>
    <Status tone={r.state==='review'?'warn':'neutral'}>{r.deferred?'已暂缓':stateText[r.state]}</Status><h3>{a.reason}</h3>
    <p>{time(r.first)} 至 {time(r.last)}（北京时间 · 区间起点）</p>
    <dl className="energy-facts"><div><dt>观察期实测</dt><dd>{fmt(a.actual)} <small>kWh</small></dd></div><div><dt>对照基线预期</dt><dd>{fmt(a.expected)} <small>kWh</small></dd></div><div><dt>估算少发范围</dt><dd>{a.low==null?'—':a.low===a.high?fmt(a.low):fmt(a.low)+'–'+fmt(a.high)} <small>kWh</small></dd></div></dl>
    <MeasurementScope id={r.id} revision={r.revision} scope={r.inputs.scope} meter={r.target} asset={r.asset} canEdit={canWrite&&!r.order} refresh={refresh}/>
    {a.trend.length>0&&<DailyChart rows={a.trend}/>}
    <details className="energy-help"><summary>核对计算依据 · {a.used} / {a.total} 个有效区间</summary>
      <p>{base?'健康基线覆盖 '+base.days+' 天、'+base.points+' 个刻钟。两表电量比中位数 '+fmt(base.ratio)+'，经验 10%–90% 分位与留日误差修正后的范围 '+fmt(base.low)+'–'+fmt(base.high)+'。留一日验证相对误差 P90 为 '+fmt(base.validationError*100)+'%。':'可比基线尚未成立。'} 少发范围按照历史电量比的分位数计算。连续 3 个刻钟低于下界的 95%，且窗口保守亏损超过预期的 5%，转为现场复核。</p>
      <p>{Object.entries(a.excluded).map(([k,v])=>(exclusions[k]??k)+' '+v+' 个').join(' · ')||'未登记剔除区间'} · 算法 {a.version}</p>
      <p>导入单位 {r.inputs.source.unit==='register'?'累计 kWh':r.inputs.source.unit} · 合并重复 {r.inputs.source.duplicates} 条 · 无连续累计读数 {r.inputs.source.unpaired} 条 · 回拨或跳变 {r.inputs.source.reset} 条。</p>
      <p>导出记录含两表原始区间、运行状态及文件指纹，可用于复算。缺测时段不外推。</p></details>
    {r.inputs.evidence&&<><EvidenceTime entry={r.inputs.evidence}/><p><Link to={'/anomalies?'+new URLSearchParams({mission:r.inputs.evidence.mission,event:r.inputs.evidence.id})}>查看人工关联的巡检证据 · {r.inputs.evidence.location} <ArrowRight size={14}/></Link></p></>}
    <div className="energy-decision"><h3>清洗决策</h3><p>{net==null?'尚无清洗估值。评估需同时提供电价、作业成本和可恢复比例。':(net>0?'可安排现场确认污损程度。':'建议暂缓普通清洗。')+' 可比窗口保守净收益 '+fmt(net)+' 元。'}</p>
    {net!=null&&<small>按少发下界 × {fmt(100*(r.inputs.share??0))}% × {fmt(r.inputs.price)} 元/kWh，扣除 {fmt(r.inputs.cost)} 元作业成本。比例来源 · {r.inputs.shareSource==='pilot'?'本站独立试洗区':'人工估计'}。</small>}</div>
    <p><Link to={'/overview?' + new URLSearchParams({view:'scenarios',site:r.site,source:r.id})}>用此诊断建立场站业务方案 <ArrowRight size={14}/></Link></p>
    {r.inputs.pilot&&<details className="energy-help" open><summary>试洗记录 · {r.inputs.pilot.location} · 可恢复比例 {fmt(100*r.inputs.pilot.share)}%</summary>
      <p>试洗表 {r.inputs.pilot.target}，未清洗对照表 {r.inputs.pilot.reference}。试洗前 {r.inputs.pilot.beforeCount} 个刻钟，试洗后 {r.inputs.pilot.afterCount} 个，其中匹配 {r.inputs.pilot.pairs} 对。</p>
      <p>目标与参照电量比：健康 {fmt(r.inputs.pilot.healthyRatio)}，试洗前 {fmt(r.inputs.pilot.beforeRatio)}，试洗后 {fmt(r.inputs.pilot.afterRatio)}。改善量除以试洗前距健康水平的差额，比例限制在 0–100%。</p>
      <p>现场可比依据 · {r.inputs.pilot.basis}</p></details>}
    {r.note&&<p>最近复核意见 · {r.note}</p>}
    {canWrite&&!r.order&&r.state==='review'&&<div className="energy-review-actions">
      {!r.deferred&&!r.inputs.pilot&&<Button aria-expanded={action==='pilot'} onClick={()=>setAction(action==='pilot'?'':'pilot')}>登记分区试洗</Button>}
      <Button aria-expanded={action==='estimate'} onClick={()=>setAction(action==='estimate'?'':'estimate')}>更新清洗估值</Button>
      <Button onClick={()=>{const next=r.deferred?'resume':'defer';setAction(action===next?'':next);}}>{r.deferred?'恢复待办':'暂缓处置'}</Button></div>}
    {r.order?<div className="energy-order"><ClipboardList/><div><strong>关联工单 · {r.orderStatus}</strong><Link to={'/work-orders?'+new URLSearchParams({order:r.order,site:r.site})}>{r.order} <ArrowRight size={14}/></Link></div></div>:canWrite&&!r.deferred&&r.state==='review'&&<Button onClick={()=>setAction(action==='order'?'':'order')} aria-expanded={action==='order'}><ClipboardList/>复核并派单</Button>}
    {r.verification?<div className="energy-decision"><h3>作业后核验</h3><dl className="energy-facts"><div><dt>复测区间实发</dt><dd>{fmt(r.verification.actual)} <small>kWh</small></dd></div><div><dt>按作业前表现推算</dt><dd>{fmt(r.verification.projectedBefore)} <small>kWh</small></dd></div><div><dt>实际作业成本</dt><dd>{fmt(r.verification.actualCost)} <small>元</small></dd></div></dl><p>{time(r.verification.first)} 至 {time(r.verification.last)}，{r.verification.used} 个可比刻钟。相对作业前表现的电量变化 <strong>{fmt(r.verification.delta)} kWh</strong>。{r.verification.net!=null?'扣除实际作业成本后的窗口估值 '+fmt(r.verification.net)+' 元。':''}</p></div>
      :r.order&&<p>{r.orderStatus==='已关闭'?'工单已验收，可导入复测电量。':'工单关闭后，可在此核验作业效果。'} {canWrite&&r.orderStatus==='已关闭'&&<Button onClick={()=>setAction(action==='after'?'':'after')}>导入作业后复测</Button>}</p>}
    {action&&<form key={action} className="energy-subform" onSubmit={(e:FormEvent<HTMLFormElement>)=>{e.preventDefault();mutation.mutate(new FormData(e.currentTarget));}}>
      {['estimate','defer','resume'].includes(action)?<>
        {action==='estimate'&&<div className="energy-fields"><label>增量价值（元/kWh）<input name="price" type="number" required min="0" max="100" step="any" defaultValue={r.inputs.price??''}/></label><label>预计作业成本（元）<input name="cost" type="number" required min="0" max="10000000" step="any" defaultValue={r.inputs.cost??''}/></label>{r.inputs.pilot&&<label>可恢复比例来源<select value={estimateSource} onChange={e=>setEstimateSource(e.target.value as 'manual'|'pilot')}><option value="manual">人工估计</option><option value="pilot">采用本站试洗记录</option></select></label>}
        {estimateSource==='pilot'&&r.inputs.pilot?<p>采用试洗可恢复比例 <strong>{fmt(r.inputs.pilot.share*100)}%</strong></p>:<label>清洗可恢复比例（%）<input name="share" type="number" required min="0" max="100" step="any" defaultValue={r.inputs.share==null?'':r.inputs.share*100}/></label>}</div>}
        <label>判断依据<textarea name="reason" required minLength={4} maxLength={500}/></label></>:action==='pilot'?<>
        <h3>分区试洗前后对照</h3><p>选择能单独读表的试洗区，保留条件相近的未清洗参照。填写试洗表对的历史健康期、清洗前及清洗后数据。</p>
        <div className="energy-fields"><label>试洗区域<input required name="pilotLocation" maxLength={120}/></label>
        <label>独立试洗表号<input required name="pilotTarget" maxLength={80}/></label>
        <label>未清洗对照表号<input required name="pilotReference" maxLength={80}/></label></div>
        <label>试洗表对 CSV<input required type="file" name="csv" accept=".csv,text/csv"/></label><code>{header}</code>
        <p>健康期填 baseline，清洗前填 inspect，清洗后填 after。前后各至少 8 个可比刻钟，按相同钟点配对。健康期至少 3 天、24 个有效刻钟。</p>
        <Button onClick={downloadTemplate}><Download/>下载空白 CSV</Button>
        <label>试洗与待清洗区的可比依据<textarea name="basis" required minLength={4} maxLength={500} placeholder="记录方位、污损类型、参照区和试洗日期，说明为何可用于估值"/></label>
      </>:action==='after'?<><label>复测 CSV<input required type="file" name="csv" accept=".csv"/></label><FormatHelp after/><label>实际作业成本（元）<input type="number" name="cost" required min="0" step="any"/></label></>:<><label>作业类型<select name="kind"><option value="inspection">现场电气与污损复核</option>{net!=null&&net>0&&<option value="cleaning">已确认污损，安排清洗</option>}</select></label><label>执行负责人<input name="owner" required maxLength={80}/></label>{r.inputs.scope?<details className="energy-help"><summary>关联计量范围内的巡检证据（选填）</summary><label>筛选组件编号或事件编号<input value={match} onChange={e=>{setMatch(e.target.value);setEvidenceId('');}} maxLength={80}/></label>
        <label>选择巡检事件<select name="evidence" value={selectedEvidence?.id??''} onChange={e=>setEvidenceId(e.target.value)}>
          <option value="">暂不关联</option>{evidence.data?.map(e=><option key={e.id} value={e.id}>{relationText[e.windowRelation??'unknown']} · {e.location} · {e.type} · {e.id}</option>)}
        </select></label>
        {evidence.isLoading&&<p role="status">正在查找覆盖范围内的巡检事件…</p>}
        {evidence.data?.length===0&&<p role="status">当前范围未找到匹配事件，可直接派发现场核查工单。</p>}
        {selectedEvidence&&<EvidenceTime entry={selectedEvidence}/>}
        {evidence.isError&&<p role="alert">{errorText(evidence.error)}</p>}</details>:<p>已可派发现场复核工单。如需关联影像，请先登记计量范围。</p>}<label>现场依据与要求<textarea name="reason" required minLength={4} maxLength={500}/></label></>}
      {mutation.error&&<p role="alert">{errorText(mutation.error)}</p>}<Button type="submit" loading={mutation.isPending} variant="primary">{action==='pilot'?'计算并保存试洗记录':action==='after'?'核验并归档':action==='order'?'创建工单':'保存复核意见'}</Button></form>}
  </section>;
}

function Access({site}:{site:string}){
  const change=useMutation({mutationFn:(f:FormData)=>api.post('/energy/access',{site,email:f.get('email'),enabled:f.get('access')==='grant'})});
  return <details className="energy-help"><summary><SlidersHorizontal size={15}/> 本站经营数据与巡检证据权限</summary>
    <form className="energy-access" onSubmit={e=>{e.preventDefault();change.mutate(new FormData(e.currentTarget));}}>
    <label>平台账号邮箱<input type="email" name="email" required/></label><label>权限<select name="access"><option value="grant">授权访问本站</option><option value="revoke">撤回访问</option></select></label><Button type="submit" loading={change.isPending}>保存权限</Button></form>
    {change.isError?<p role="alert">{errorText(change.error)}</p>:change.isSuccess?<p role="status">权限已保存。</p>:null}</details>;
}
export default function StationEnergy({activeSite}:{activeSite:string}) {
  const [params,setParams]=useSearchParams();
  const sites=useQuery({queryKey:['energy-sites'],queryFn:async()=>(await api.get<{data:string[]}>('/energy/sites')).data.data});
  const identity=useQuery({queryKey:['identity'],queryFn:getIdentity});
  const wanted=params.get('site')||activeSite;
  const site=sites.data?.includes(wanted)?wanted:(params.has('site')?'':sites.data?.[0]??'');
  const record=params.get('case')||'', create=params.get('new')==='1';
  const page=Math.max(1,Math.floor(Number(params.get('page'))||1));
  const cache=useQueryClient();
  const allowed=identity.data?.role==='admin'||identity.data?.role==='operator';
  const list=useQuery({queryKey:['energy-cases',site,page],enabled:!!site,queryFn:async({signal})=>(await api.get<{data:Summary[];hasMore:boolean}>('/energy/cases',{params:{site,page},signal})).data});
  const current=useQuery({queryKey:['energy-case',site,record],enabled:!!record&&!!site,queryFn:async({signal})=>(await api.get<{data:Detail}>('/energy/cases/'+record,{signal})).data.data,retry:false});
  function go(fields:Record<string,string>={}){setParams({view:'energy',site,...fields});}
  function refresh(){for(const k of ['energy-cases','energy-case','energy-meters','energy-pending','workspace','workflow-orders','workspace-notices'])void cache.invalidateQueries({queryKey:[k]});}
  return <div className="page energy-page"><nav className="energy-tabs" aria-label="场站视图"><Link to="/overview">巡检态势</Link><span aria-current="page">发电诊断</span><Link to={'/overview?' + new URLSearchParams({view:'scenarios',site})}>场站业务</Link></nav><header className="field-heading energy-heading"><div><h1>发电诊断</h1><p>双表计量、少发电复核与作业后核验</p></div><Link className="button" to={'/dashboard?'+new URLSearchParams(site?{site}:undefined)}><ArrowLeft size={16}/>运维中心</Link></header>
    <div className="energy-toolbar"><label><MapPin size={17}/>场站 <select aria-label="诊断场站" value={site} onChange={e=>go({site:e.target.value})}><option value="" disabled>选择授权场站</option>{sites.data?.map(s=><option key={s}>{s}</option>)}</select></label>
    {site&&allowed&&!create&&<Button onClick={()=>go({new:'1'})} variant="primary"><FileUp/>导入计量</Button>}</div>
    {sites.isError?<p role="alert">{errorText(sites.error)} <Button onClick={()=>void sites.refetch()}>重试</Button></p>:!site?<section className="energy-sheet"><h2>{sites.isPending?'正在读取场站':'请选择已授权的场站'}</h2><p>管理员可为已登记场站授权。登录有权限的账号后即可读取计量与诊断。</p></section>:<>
    {create||record?<Button variant="ghost" onClick={()=>go({page:String(page)})}><ArrowLeft/>诊断记录</Button>:null}
    {create&&allowed?<ImportForm key={site} site={site} opened={id=>{refresh();go({case:id});}}/>:record?
      current.isError?<p role="alert">{errorText(current.error)}</p>:current.isPending?<p role="status">正在读取诊断记录…</p>:current.data?.site===site?<CaseView key={record} record={current.data} canWrite={allowed} refresh={refresh}/>:<p role="alert">记录与当前场站不匹配。</p>
      :<section className="energy-sheet"><header className="energy-section-head"><div><h2>诊断记录</h2><p>按导入时间排列，可回看原始区间、计算依据与工单。</p></div><Activity aria-hidden="true"/></header>
      {list.isError?<p role="alert">{errorText(list.error)} <Button onClick={()=>void list.refetch()}>重试</Button></p>:list.isPending?<p role="status">正在读取计量记录…</p>:!list.data?.data.length?<div className="energy-empty"><FileUp/><div><h3>{page>1?'本页没有记录':'本站尚无计量记录'}</h3><p>准备待查表和健康对照表的同刻钟电量，即可开始比较。</p><FormatHelp/></div></div>:<ul className="energy-list">{list.data.data.map(r=><li key={r.id}><Link to={pathFor(site,r.id)}><div><strong>{r.asset}</strong><small>{r.target} · {time(r.first)} 至 {time(r.last)}</small></div><span>{r.loss==null?'待补测':fmt(r.loss)+' kWh'}</span><Status tone={r.state==='review'?'warn':'neutral'}>{r.verified?'已核验':r.orderStatus??(r.deferred?'已暂缓':stateText[r.state])}</Status><ArrowRight size={16}/></Link></li>)}</ul>}
      {(page>1||list.data?.hasMore)&&<footer><Button disabled={page===1} onClick={()=>go({page:String(page-1)})}>上一页</Button> 第 {page} 页 <Button disabled={!list.data?.hasMore} onClick={()=>go({page:String(page+1)})}>下一页</Button></footer>}</section>}
    {identity.data?.role==='admin'&&!record&&!create&&<Access key={site} site={site}/>}</>}</div>;
}

