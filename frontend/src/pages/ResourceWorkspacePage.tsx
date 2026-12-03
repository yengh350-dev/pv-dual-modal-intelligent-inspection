import { lazy, Suspense, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { BrainCircuit, Database, FileChartColumn, HardDrive } from 'lucide-react';
import { useQuery } from '@tanstack/react-query';
import { Button } from '../components/ui';
import { api, getApiErrorMessage } from '../lib/api';
import './resource-workspace.css';
import './station-energy.css';

const OperationsPage = lazy(() => import('./OperationsPage'));
const ResearchPage = lazy(() => import('./ResearchPage'));
const DataCatalogPage = lazy(() => import('./DataCatalogPage'));
const ReportArchivePage = lazy(() => import('./ReportArchivePage'));

function MeterRegister() {
  const [params,setParams]=useSearchParams();
  const [search,setSearch]=useState(params.get('q')??'');
  const [page,setPage]=useState(1);
  const sites=useQuery({queryKey:['energy-sites'],queryFn:async()=>(await api.get<{data:string[]}>('/energy/sites')).data.data});
  const selected=params.get('site');
  const site=selected ? (sites.data?.includes(selected)?selected:'') : sites.data?.[0]??'';
  const capabilities=useQuery({queryKey:['scene-cap',site],enabled:!!site,queryFn:async()=>
    (await api.get<{data:{enabled:string[]}}>('/scenarios/station',{params:{site}})).data.data});
  const engineering = [['roof','屋顶改造'],['retirement','退役追溯']].filter(([kind])=>capabilities.data?.enabled.includes(kind));
  const meters=useQuery({queryKey:['energy-meters',site,search,page],enabled:!!site,queryFn:async({signal})=>
    (await api.get<{data:{code:string;asset:string;diagnosis:string|null}[];hasMore:boolean}>('/energy/meters',{params:{site,q:search,page},signal})).data});
  return <div className="energy-page"><section className="energy-sheet"><h2>现场计量台账</h2><p>按场站查询发电诊断中已登记的待查表和对照表。</p>
    <div className="energy-fields"><label>计量场站<select value={site} onChange={e=>{
      setPage(1);setSearch('');setParams({view:'meters',site:e.target.value});
    }}><option value="" disabled>选择授权场站</option>{sites.data?.map(x=><option key={x}>{x}</option>)}</select></label>
    <label>查找表号或设备<input type="search" value={search} maxLength={120} onChange={e=>{setSearch(e.target.value);setPage(1);}}/></label></div>
    {sites.isError||meters.isError?<p role="alert">{getApiErrorMessage(sites.error||meters.error,'读取失败，请重试')}</p>
    :sites.isPending?<p role="status">正在读取场站…</p>:!site?<p>请选择已授权的场站。</p>
    :meters.isPending?<p role="status">正在读取表计…</p>:<><ul className="energy-list">{meters.data.data.map(m=><li key={m.code}>
      {m.diagnosis?<Link to={'/overview?'+new URLSearchParams({view:'energy',site,case:m.diagnosis})}><strong>{m.code}</strong><span>{m.asset}</span><span>最近诊断与工单 →</span></Link>
      :<p><strong>{m.code}</strong> · {m.asset} · 对照表</p>}</li>)}</ul>
      {!meters.data.data.length&&<p>{search?'没有匹配的表计。':'本站尚无导入的计量资产。'}</p>}
      {(page>1||meters.data.hasMore)&&<div><Button disabled={page===1} onClick={()=>setPage(page-1)}>上一页</Button> 第 {page} 页 <Button disabled={!meters.data.hasMore} onClick={()=>setPage(page+1)}>下一页</Button></div>}
      <Link className="button" to={'/overview?'+new URLSearchParams({view:'energy',site})}>打开发电诊断</Link>
      {engineering.map(([kind,label])=><Link key={kind} className="button" to={'/overview?'+new URLSearchParams({view:'scenarios',kind,site})}>{label}</Link>)}
      {capabilities.isError&&<p role="alert">{getApiErrorMessage(capabilities.error,'本站工程入口未能加载')}</p>}</>}
  </section></div>;
}

export default function ResourceWorkspacePage({ mode }: { mode: 'assets' | 'data' }) {
  const [params] = useSearchParams();
  const tabs = mode === 'assets'
    ? [{ id: 'meters', label: '现场表计', icon: Database }, { id: 'register', label: '组件样例台账', icon: HardDrive }, { id: 'reports', label: '报告归档', icon: FileChartColumn }]
    : [{ id: 'datasets', label: '数据目录', icon: Database }, { id: 'models', label: '模型验证', icon: BrainCircuit }];
  const view = tabs.find(item => item.id === params.get('view'))?.id ?? (mode==='assets'&&params.has('component')?'register':tabs[0].id);
  return <div className="page resource-workspace" data-resource-view={view}>
    <header className={'resource-heading field-heading '+(mode==='assets'?'field-service':'field-sensor')}><div><h1>{mode === 'assets' ? '资产与报告' : '数据与模型'}</h1><p>{mode==='assets'?'按组件查找巡检记录、处置工单与交付报告。':'按检测任务核对数据来源、模型版本与验证结果。'}</p></div></header>
    <nav className="resource-tabs" aria-label={mode === 'assets' ? '资产与报告视图' : '数据与模型视图'}>
      {tabs.map(({ id, label, icon: Icon }) => {
        const next = new URLSearchParams(params);
        next.set('view', id);
        next.delete('component');
        return <Link key={id} to={`/${mode}?${next}`} aria-current={view === id ? 'page' : undefined}><Icon />{label}</Link>;
      })}
    </nav>
    <section className="resource-body" aria-label={tabs.find(item => item.id === view)?.label}>
      <Suspense fallback={<p role="status">正在读取工作区…</p>}>
        {mode === 'assets' ? view === 'reports' ? <ReportArchivePage /> : view === 'meters' ? <MeterRegister/> : <OperationsPage mode="assets" embedded />
          : view === 'models' ? <ResearchPage mode="models" embedded /> : <DataCatalogPage />}
      </Suspense>
    </section>
  </div>;
}
