import { useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getApiErrorMessage } from '../lib/api';
import { getVisits, postVisit, type Scene, type Visit } from '../lib/spatial';
import { Button,Field } from './ui';
import { useTabDraft,DraftNotice } from './TabDraft';

export default function PanelVisits({mission,account,scene,editable}:{mission:string;account:string;scene:Scene;editable:boolean}){
  const [open,setOpen]=useState(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const revision=scene.routeRevision;
  const visits=useQuery({queryKey:['panel-visits',mission,revision],queryFn:()=>getVisits(mission,revision),enabled:open});
  const draft=useTabDraft('sentinel:visit:'+JSON.stringify([account,mission,revision]),String(revision),
    {panel:'',outcome:'已到场核对',note:'',base:'0'});
  const current=new Map<string,Visit>();
  for(const v of visits.data??[])current.set(v.panelId,v);
  const ids=new Set(scene.route?.stops??[]);
  const panels=scene.items.filter(item=>item.kind==='panel'&&ids.has(item.id));
  const {panel,base,note,outcome}=draft.values;
  const history=visits.data?.filter(v=>v.panelId===panel).reverse()??[];
  const head=current.get(panel)?.revision??0;
  async function submit(e:FormEvent){
    e.preventDefault();if(!panel||busy||Number(base)!==head)return;
    setBusy(true);setError('');
    try{
      await postVisit(mission,revision,{panelId:panel,baseRevision:Number(base),note,outcome});
      draft.discard();await visits.refetch();
    }catch(e){setError(getApiErrorMessage(e));await visits.refetch();}finally{setBusy(false);}
  }
  return <section className="sp-card"><Button aria-expanded={open} onClick={()=>setOpen(!open)}>现场核查回执 · 航线 v{revision}</Button>
    {open&&<><p>已登记 {current.size} / {panels.length} 块。每次回执保留填写人和登记时间。</p>
    {visits.isError&&<p role="alert">{getApiErrorMessage(visits.error)} <Button onClick={()=>void visits.refetch()}>重新读取</Button></p>}
    <DraftNotice draft={draft} label="回执"/><form onSubmit={submit}><fieldset disabled={busy||!visits.data||!!draft.stale}><Field label="核查组件"><select aria-label="核查组件" value={panel} onChange={e=>{
      if(note&&!window.confirm('切换组件会清空当前回执说明，继续？'))return;
      draft.change({panel:e.target.value,base:String(current.get(e.target.value)?.revision??0),note:'',outcome:'已到场核对'});setError('');
    }}><option value="">选择本版航线的组件</option>{panels.map(p=><option key={p.id} value={p.id}>{p.id} · {current.get(p.id)?.outcome??'待登记'}</option>)}</select></Field>
    {panel&&editable&&<><Field label="本次现场结果"><select aria-label="本次现场结果" value={outcome} onChange={e=>draft.change({outcome:e.target.value})}>{['已到场核对','需复查','无法到达'].map(s=><option key={s}>{s}</option>)}</select></Field>
    <Field label="现场回执说明"><textarea rows={2} required minLength={2} maxLength={500} value={note} onChange={e=>draft.change({note:e.target.value})}/></Field>
    {Number(base)!==head&&<p role="status">当前组件已有新回执。<Button onClick={()=>draft.change({base:String(head)})}>已核对下方记录，继续填写</Button></p>}
    <Button type="submit" variant="primary" loading={busy} disabled={!note.trim()||Number(base)!==head}>登记现场回执</Button></>}</fieldset></form>
    {error&&<p role="alert">{error}</p>}{history.map(v=><p key={v.revision}><strong>{v.outcome}</strong> · {v.author} · {new Date(v.recordedAt).toLocaleString()}<br/>{v.note}</p>)}</>}</section>;
}

