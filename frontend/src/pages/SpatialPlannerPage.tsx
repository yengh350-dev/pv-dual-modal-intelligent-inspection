import { useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { isAxiosError } from 'axios';
import { ArrowLeft, Download, Upload } from 'lucide-react';
import { Button, Field, Status } from '../components/ui';
import { DraftNotice, useTabDraft } from '../components/TabDraft';
import PanelVisits from '../components/PanelVisits';
import FieldSurveyEditor from '../components/FieldSurveyEditor';
import SurveyScene from '../components/SurveyScene';
import { getIdentity } from '../lib/workspace';
import { surveyedRows, rowVisits } from '../lib/rowVisits';
import { downloadHandoff } from '../lib/fieldHandoff';
import { downloadJson } from '../lib/actions';
import { getApiErrorMessage } from '../lib/api';
import { exampleSurvey, getScene, getVisits, previewPlan, surveyVersions, archivedPlan, surveyFile, locatePanel, savePlan, uploadSurvey, type Match, type Scene } from '../lib/spatial';
import './spatial.css';

function fail(error:unknown) {
  const detail=isAxiosError(error)&&error.response?.data?.error?.details?.[0];
  if(detail?.loc) return '请检查测绘或航线字段 '+detail.loc.slice(1).join('.')+'。'+detail.msg;
  return error instanceof Error&&!isAxiosError(error)?error.message:getApiErrorMessage(error);
}

function Locate({id,scene,onSelect}:{id:string;scene:Scene;onSelect:(v:string)=>void}) {
  const [fix,setFix]=useState(['','','']);
  const [result,setResult]=useState<Match|null>(null);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  async function submit(e:FormEvent) {
    e.preventDefault();setBusy(true);setError('');setResult(null);
    try {const match=await locatePanel(id,scene.surveyRevision,Number(fix[0]),Number(fix[1]),Number(fix[2]));setResult(match);if(match.status==='interior')onSelect(match.candidates[0]);}
    catch(e){setError(fail(e));}finally{setBusy(false);}
  }
  return <details className="sp-locate"><summary>用现场测点查组件</summary><p>填写组件表面实测点或已完成地理投影的目标点。相机或无人机所在位置不能代替目标点。</p>
    <form onSubmit={submit}><div className="sp-controls">{['WGS84 经度','WGS84 纬度','测点水平误差上界（m）'].map((label,i)=><Field key={label} label={label}><input type="number" step="any" required disabled={busy} min={[-180,-89,0.000001][i]} max={[180,89,1000][i]} value={fix[i]} onChange={e=>{setFix(fix.map((v,j)=>i===j?e.target.value:v));setResult(null);setError('');}}/></Field>)}</div>
    <Button type="submit" loading={busy}>核对轮廓与误差范围</Button></form>
    {error&&<p role="alert">{error}</p>}{result&&<p role="status"><strong>{{interior:'误差范围完整落入单块组件',ambiguous:'位置有歧义，请现场复核',outside:'误差范围内没有登记组件'}[result.status]}</strong> · 合并误差 {result.errorBudgetM.toFixed(3)} m {result.candidates.length>0&&' · '+result.candidates.join('、')}</p>}</details>;
}

function Editor({id,account,scene,onSaved,editable,latestSurvey,latestRoute}:{id:string;account:string;scene:Scene;editable:boolean;latestSurvey:number;latestRoute:number;onSaved:()=>Promise<void>}) {
  const saved=scene.route;
  const seed=saved??scene.carriedRoute;
  const draft=useTabDraft('sentinel:route:'+JSON.stringify([account,id]),scene.surveyRevision+'/'+scene.routeRevision,{
    stops:seed?.stops??[],offset:String(seed?.panelOffsetM??10),margin:String(seed?.lateralMarginM??1),minimum:String(seed?.minTerrainM??5)
  });
  const {stops,offset,margin,minimum}=draft.values;
  const [trial,setTrial]=useState<Awaited<ReturnType<typeof previewPlan>>|null>(null);
  function change(patch:Partial<typeof draft.values>){draft.change(patch);setTrial(null);setError('');}
  const [selected,setSelected]=useState('');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const catalog=scene.items.filter(i=>i.center);
  const availableIds=new Set(catalog.map(p=>p.id));
  const chosen=catalog.find(i=>i.id===selected);
  const dirty=!saved || JSON.stringify(stops)!==JSON.stringify(saved.stops)||Number(offset)!==saved.panelOffsetM||Number(margin)!==saved.lateralMarginM||Number(minimum)!==saved.minTerrainM;
  const rows=useMemo(()=>surveyedRows(scene.items),[scene.items]);
  const [from,setFrom]=useState(''),[to,setTo]=useState('');
  function generate() {
    let route:string[];
    try{route=rowVisits(rows,from,to);}catch(e){setError(fail(e));return;}
    if(stops.length && !window.confirm('用逐排往返顺序替换当前编辑的航点？'))return;
    change({stops:route});setError('');
  }
  async function save(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();setBusy(true);setError('');
    const trialOnly=((e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement)?.value!=='save';
    try {if(trialOnly){setTrial(await previewPlan(id,scene.surveyRevision,scene.routeRevision,stops,Number(offset),Number(margin),Number(minimum)));return;}
      await savePlan(id,scene.surveyRevision,scene.routeRevision,stops,Number(offset),Number(margin),Number(minimum));draft.clear();await onSaved();}
    catch(e){setError(fail(e));}finally{setBusy(false);}
  }
  function move(i:number,d:number){const next=[...stops];[next[i],next[i+d]]=[next[i+d],next[i]];change({stops:next});}
  const sameTrial=trial&&JSON.stringify(trial.stops)===JSON.stringify(stops)&&trial.panelOffsetM===Number(offset)&&trial.lateralMarginM===Number(margin)&&trial.minTerrainM===Number(minimum);
  const checked=(sameTrial?trial:null)??(!dirty?saved:null);
  const m=checked?.metrics;
  const issues=m?.issues??[];
  const locked=busy||!!draft.stale||latestSurvey!==scene.surveyRevision||latestRoute!==scene.routeRevision;
  return <div className="sp-editor"><div>
    <SurveyScene items={scene.items} stops={stops} selected={selected} offset={Number(offset)||0} issues={issues} onSelect={setSelected}/>
    <div className="sp-card"><h2>组件与转折点</h2><Field label="按测绘编号查找"><input list="sp-ids" value={selected} onChange={e=>setSelected(e.target.value)} placeholder="输入编号，或点选图中组件"/></Field><datalist id="sp-ids">{catalog.map(p=><option key={p.id} value={p.id}/>)}</datalist>
    {chosen&&<p><strong>{chosen.id}</strong> · {chosen.kind==='panel'?chosen.row+' 排 / '+chosen.position+' 位':'测绘转折点'}<br/>经度 {chosen.coordinate![0].toFixed(7)}°　纬度 {chosen.coordinate![1].toFixed(7)}°<br/>{chosen.coordinate![2]==null?'高程待测':'椭球高 '+chosen.coordinate![2].toFixed(2)+' m'}</p>}
    <Button disabled={locked||!chosen||stops.length>=2000||stops[stops.length-1]===selected} onClick={()=>change({stops:[...stops,selected]})}>加入航线末尾</Button>
    <Locate id={id} scene={scene} onSelect={setSelected}/></div>
    </div><section className="sp-card sp-route"><header><h2>任务航线</h2><Status tone={dirty?'warn':'info'}>{dirty?'规划草稿':'已存 v'+scene.routeRevision}</Status></header>
    <p>每个组件对应一个观察点。可在两块板之间加入实测转折点，再调整顺序。</p>
    <DraftNotice draft={draft} label="航线"/><form onSubmit={save}><fieldset disabled={locked}><div className="sp-controls"><Field label="高于组件中心（m）"><input type="number" required step="any" min=".01" max="500" value={offset} onChange={e=>change({offset:e.target.value})}/></Field>
    <Field label="水平预留距离（m）"><input type="number" required step="any" min=".01" max="500" value={margin} onChange={e=>change({margin:e.target.value})}/></Field><Field label="最低地形净空（m）"><input type="number" required min=".01" max="500" step="any" value={minimum} onChange={e=>change({minimum:e.target.value})}/></Field></div>
    <details><summary>按巡检范围分批</summary><div className="sp-controls">{([['起始排',from,setFrom],['结束排',to,setTo]] as const).map(([label,value,setter])=><Field key={label} label={label}><select value={value} onChange={e=>setter(e.target.value)}><option value="">{label==='起始排'?'首排':'末排'}</option>{rows.map(row=><option key={row.id} value={row.id}>{row.id} · {row.panels.length} 块</option>)}</select></Field>)}</div></details>
    <Button onClick={generate}>按排生成往返顺序</Button>
    <ol className="sp-list">{stops.map((key,i)=><li key={i}><button type="button" onClick={()=>setSelected(key)}>{key}{!availableIds.has(key)&&' · 新底图已移除'}</button><span><button type="button" aria-label={'上移航点 '+(i+1)} disabled={!i} onClick={()=>move(i,-1)}>↑</button><button type="button" aria-label={'下移航点 '+(i+1)} disabled={i===stops.length-1} onClick={()=>move(i,1)}>↓</button><button type="button" aria-label={'移除航点 '+(i+1)} onClick={()=>change({stops:stops.filter((_,j)=>i!==j)})}>移除</button></span></li>)}</ol>
    {error&&<p className="form-error" role="alert">{error}</p>}<Button type="submit" value="preview" disabled={stops.length<2}>试算当前草稿</Button> <Button variant="primary" type="submit" value="save" loading={busy} disabled={!editable||!dirty||stops.length<2||scene.latestSurvey!==scene.surveyRevision}>保存并校核航线</Button></fieldset></form>
    {m&&<div className="sp-result" role="status"><h3>{sameTrial?'试算 · ':''}{m.issues.length?m.issues.length+' 段需要调整':'已通过已录入的平面约束检查'}</h3><p>水平 {m.horizontalM} m · 三维 {m.spatialM===null?'缺少高程':m.spatialM+' m'}<br/>计划到访 {m.targets} / {m.panelCount} 块 · 最大检查余量 {m.marginM.toFixed(2)} m</p>
    <p>已测地形最低名义净空 {m.minSampledClearanceM==null?'未知':m.minSampledClearanceM+' m'}。{m.terrainMissing?.length?'有 '+m.terrainMissing.length+' 段缺少连续地形或航点高程（航段 '+m.terrainMissing.slice(0,12).join('、')+(m.terrainMissing.length>12?' 等':'')+'）。':'测绘地形覆盖全部规划航段。'}{m.verticalErrorM==null?' 垂直误差未核定。':''}</p>
    {m.issues.length>0&&<ul>{m.issues.map(issue=><li key={issue.segment}>第 {issue.segment} 段（{stops[issue.segment-1]} → {stops[issue.segment]}） · {issue.message} {chosen?.kind==='waypoint'&&<Button disabled={locked||stops.length>=2000||[stops[issue.segment-1],stops[issue.segment]].includes(chosen.id)} onClick={()=>change({stops:[...stops.slice(0,issue.segment),chosen.id,...stops.slice(issue.segment)]})}>在此插入 {chosen.id}</Button>}</li>)}</ul>}
    {!sameTrial&&saved&&<Button disabled={busy} onClick={async()=>{setBusy(true);try{const visits=await getVisits(id,scene.routeRevision);downloadHandoff(id,scene,saved,latestSurvey,latestRoute,visits);}catch(e){setError(fail(e));}finally{setBusy(false);}}}><Download/>下载现场交接单</Button>}
    {!sameTrial&&<Button onClick={()=>downloadJson(id+'-route-v'+scene.routeRevision+'.json',{missionId:id,site:scene.site,surveyRevision:scene.surveyRevision,routeRevision:scene.routeRevision,metadata:scene.metadata,purpose:'inspection_planning_draft',heightReference:'WGS84 ellipsoid metres',...saved})}><Download/>导出校核记录</Button>}</div>}
    <p className="sp-note">里程只统计列表中的航段。起降、返航、地形净空、线缆和当前空域需在现场与地面站核验。</p></section></div>;
}

export default function SpatialPlannerPage(){
  const id=useParams().id!;
  const [params]=useSearchParams();
  const snapshotPanel=params.get('panel');
  const pinned=Number(params.get('survey'));
  const snapshot=!!snapshotPanel&&Number.isSafeInteger(pinned)&&pinned>0;
  const [revision,setRevision]=useState<number>();
  const version=snapshot?pinned:revision;
  const [archive,setArchive]=useState('1');
  const identity=useQuery({queryKey:['identity'],queryFn:getIdentity});
  const editable=['admin','operator'].includes(identity.data?.role??'');
  const cache=useQueryClient();
  const query=useQuery({queryKey:['site-scene',id,version],queryFn:()=>getScene(id,version),refetchOnWindowFocus:false});
  const [error,setError]=useState(''),[busy,setBusy]=useState(false);
  const file=useRef<HTMLInputElement>(null);
  const scene=query.data;
  const versions=useQuery({queryKey:['spatial-versions',id],queryFn:()=>surveyVersions(id),enabled:!!scene,refetchInterval:30000});
  const changed=scene&&versions.data&&(versions.data.latestSurvey>scene.latestSurvey||versions.data.routeRevision>scene.routeRevision);
  async function refresh(){await Promise.all([cache.invalidateQueries({queryKey:['site-scene',id]}),cache.invalidateQueries({queryKey:['spatial-versions',id]}),cache.invalidateQueries({queryKey:['mission-library']})]);}
  async function importFile(value:File) {
    if(!scene)return;
    setBusy(true);setError('');
    try{if(value.size>8*1024*1024)throw Error('文件超过 8 MB，请按场区拆分');
      let document:unknown;try{document=JSON.parse(await value.text());}catch{throw Error('文件不是有效的 GeoJSON 文本，请检查编码与 JSON 语法');}
      if(scene.latestSurvey>0&&!window.confirm('为 '+scene.site+' 新增一版测绘资料？同场站任务可使用新版，已保存航线保留原底图。'))return;
      const saved=await uploadSurvey(id,scene.latestSurvey,document);await refresh();setRevision(saved.revision);
    }catch(e){setError(fail(e));}finally{setBusy(false);if(file.current)file.current.value='';}
  }
  return <div className="page sp-page"><Link className="text-action" to={'/missions?mission='+encodeURIComponent(id)}><ArrowLeft/>任务记录</Link>
    <header className="workbench-heading field-heading field-survey"><div><h1>场站与航线</h1><p>{scene?scene.site+' · '+scene.mission:id}</p></div></header>
    {query.isError?<p role="alert">{fail(query.error)} <Button onClick={()=>void query.refetch()}>重新读取</Button></p>:!scene?<p role="status">正在读取测绘底图…</p>:<>
    {snapshot?<><section className="sp-card"><h2>派单位置 · {snapshotPanel}</h2><p>{scene.site} · 派单底图 v{pinned} · 当前场站底图 v{scene.latestSurvey}</p><p>{scene.items.some(i=>i.id===snapshotPanel&&i.kind==='panel')?'橙色描边标出派单时人工核实的组件。':'此版本未找到该组件，请核对工单。'}</p>{params.get('order')&&<Link className="text-action" to={'/work-orders?order='+encodeURIComponent(params.get('order')!)}>返回工单</Link>}</section><SurveyScene key={snapshotPanel} items={scene.items} stops={[]} selected={snapshotPanel} offset={0} initialFocus onSelect={()=>{}}/></>:<>
    <section className="sp-card"><header><div><h2>{scene.metadata?'场站底图 v'+scene.surveyRevision:'尚未登记场站底图'}</h2><p>{scene.metadata?(scene.metadata.kind==='example'?'教学示例 · ':'')+scene.metadata.source+' · '+scene.metadata.surveyedOn:'导入带编号的组件四角、场界和已知限制区。场站名称须与任务一致。'}</p></div><div className="sp-tools"><Button onClick={()=>downloadJson('site-survey-example.geojson',exampleSurvey(scene.site))}><Download/>示例文件</Button>{editable&&<Button loading={busy} onClick={()=>file.current?.click()}><Upload/>导入测绘资料</Button>}</div></header>
    <input ref={file} type="file" hidden accept=".geojson,.json" aria-label="测绘 GeoJSON" onChange={e=>{if(e.target.files?.[0])void importFile(e.target.files[0]);}}/>
    {error&&<p className="form-error" role="alert">{error}</p>}
    {scene.metadata&&<p>WGS84 · 来源声明水平误差 {scene.metadata.horizontalErrorM} m · 垂直误差 {scene.metadata.verticalErrorM==null?'未知':scene.metadata.verticalErrorM+' m'}</p>}
    {scene.recordedBy&&<p>{scene.revisionNote} · {scene.recordedBy} · 登记于 {scene.recordedAt?.slice(0,10)}</p>}
    {scene.metadata&&<Button onClick={async()=>{try{downloadJson('site-v'+scene.surveyRevision+'.geojson',await surveyFile(id,scene.surveyRevision));}catch(e){setError(fail(e));}}}><Download/>导出本版底图</Button>}
    {editable&&<FieldSurveyEditor account={identity.data!.id} key={identity.data!.id+'-'+id+'-'+scene.surveyRevision} mission={id} scene={scene} updated={async v=>{await refresh();setRevision(v);}}/>}
    <a className="text-action" href="/docs/site-survey.txt" target="_blank" rel="noreferrer">查看测绘字段与采集说明</a>
    {scene.latestSurvey!==scene.surveyRevision&&<p>本航线使用旧底图，新登记的环境变化尚未校核。 <Button onClick={()=>setRevision(scene.latestSurvey)}>使用 v{scene.latestSurvey} 重新规划</Button></p>}
    {scene.routeSurvey&&scene.routeSurvey!==scene.surveyRevision&&<p><Button onClick={()=>setRevision(scene.routeSurvey!)}>查看旧版已存航线（底图 v{scene.routeSurvey}）</Button></p>}</section>
    {changed&&<p role="status">其他人员已更新场站或航线。<Button onClick={()=>{if(window.confirm('读取最新记录并放弃本页未保存的修改？')){setRevision(undefined);void refresh();}}}>读取最新记录</Button></p>}
    {scene.routeRevision>0&&<details className="sp-card"><summary>历史航线与底图</summary><div className="sp-controls"><Field label="历史航线版本"><input type="number" min="1" max={scene.routeRevision} value={archive} onChange={e=>setArchive(e.target.value)}/></Field><Button disabled={Number(archive)<1||Number(archive)>scene.routeRevision||!Number.isInteger(Number(archive))} onClick={async()=>{try{downloadJson(id+'-archive-v'+archive+'.json',await archivedPlan(id,Number(archive)));}catch(e){setError(fail(e));}}}>下载当时航线与底图</Button></div></details>}
    {identity.data&&scene.metadata&&<Editor latestSurvey={Math.max(scene.latestSurvey,versions.data?.latestSurvey??0)} latestRoute={Math.max(scene.routeRevision,versions.data?.routeRevision??0)} account={identity.data.id} editable={editable} key={[identity.data.id,id,scene.surveyRevision,scene.routeRevision].join('/')} id={id} scene={scene} onSaved={refresh}/>}
    {scene.route&&scene.metadata?.kind==='survey'&&identity.data&&<PanelVisits key={[identity.data.id,id,scene.routeRevision].join('/')} account={identity.data.id} mission={id} scene={scene} editable={editable}/>}</>}</>}</div>;
}

