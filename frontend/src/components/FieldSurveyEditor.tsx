import { useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTabDraft, DraftNotice } from './TabDraft';
import { Button, Field } from './ui';
import { fieldChange, surveyFile, uploadSurvey, type GeoFeature, type Scene, type SiteItem } from '../lib/spatial';
import { getApiErrorMessage } from '../lib/api';

const kinds:Record<SiteItem['kind'],string>={boundary:'场站边界',panel:'组件四角',exclusion:'限制区',waypoint:'转折点',terrain:'地形三角面'};
function points(text:string) {
  const lines=text.trim().split(/\r?\n/).map(line=>line.trim().split(/[，,\s]+/).map(v=>v.length?Number(v):NaN));
  if(lines.some(v=>v.length<2||v.length>3||v.some(n=>!Number.isFinite(n))))throw Error('每行填写一个点，使用“经度 纬度 [椭球高]”');
  return lines;
}
function makeFeature(id:string,kind:SiteItem['kind'],lines:string,row:string,position:string):GeoFeature {
  const coordinates=points(lines);
  if(kind==='waypoint'&&coordinates.length!==1)throw Error('转折点只填写一行坐标');
  if(kind!=='waypoint'&&coordinates.length<3)throw Error('轮廓至少需要三个顶点');
  if(kind!=='waypoint'&&JSON.stringify(coordinates[0])!==JSON.stringify(coordinates[coordinates.length-1]))coordinates.push(coordinates[0]);
  return {type:'Feature',id:id.trim(),properties:kind==='panel'?{kind,row:row.trim(),position:Number(position)}:{kind},
    geometry:kind==='waypoint'?{type:'Point',coordinates:coordinates[0]}:{type:'Polygon',coordinates:[coordinates]}};
}

export default function FieldSurveyEditor({mission,account,scene,updated}:{mission:string;account:string;scene:Scene;updated:(v:number)=>Promise<void>}) {
  const initial=!scene.metadata;
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const draft=useTabDraft('sentinel:survey:'+JSON.stringify([account,mission]),String(scene.surveyRevision),{
    existing:'',id:'',kind:initial?'panel':'exclusion',coords:'',boundary:'',row:'',position:'1',
    source:'',surveyed:'',horizontal:'',vertical:'',note:'',datum:'unknown'
  });
  const {existing,id,coords,boundary,row,position,source,surveyed,horizontal,vertical,note,datum}=draft.values;
  const kind=draft.values.kind as SiteItem['kind'];
  const doc=useQuery({queryKey:['survey-file',mission,scene.surveyRevision],queryFn:()=>surveyFile(mission,scene.surveyRevision),enabled:open&&!initial});
  function choose(key:string) {
    setError('');
    const f=doc.data?.features.find(f=>f.id===key);
    const vertices=f?.geometry.type==='Point'?[f.geometry.coordinates as number[]]:f?(f.geometry.coordinates as number[][][])[0].slice(0,-1):[];
    draft.change({existing:key,id:f?.id??'',kind:f?.properties.kind??'exclusion',row:f?.properties.row??'',
      position:String(f?.properties.position??1),coords:vertices.map(v=>v.join(' ')).join('\n')});
  }
  async function submit(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();setError('');
    const remove=((e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement)?.value==='remove';
    if(remove&&!window.confirm('从新版测绘底图移除 '+existing+'？历史底图会保留。'))return;
    setBusy(true);
    try {
      if(!initial&&!existing&&scene.items.some(i=>i.id===id.trim()))throw Error('该编号已存在。请先选中原对象，再修订坐标。');
      const feature=remove?null:makeFeature(id,kind,coords,row,position);
      const record={source:source.trim(),surveyedOn:surveyed,horizontalErrorM:Number(horizontal),verticalErrorM:vertical?Number(vertical):null};
      const saved=initial?await uploadSurvey(mission,0,{type:'FeatureCollection',survey:{site:scene.site,kind:'survey',datum:'WGS84',heightDatum:datum,...record},
        features:[makeFeature('SITE-BOUNDARY','boundary',boundary,'',''),feature]}):await fieldChange(mission,{baseRevision:scene.surveyRevision,featureId:id.trim(),feature,record,note});
      draft.clear();await updated(saved.revision);setOpen(false);
    }catch(e){setError(getApiErrorMessage(e,e instanceof Error?e.message:'保存失败'));}finally{setBusy(false);}
  }
  return <div className="sp-field-editor"><Button aria-expanded={open} disabled={scene.latestSurvey!==scene.surveyRevision} onClick={()=>setOpen(!open)}>{open?'收起现场登记':initial?'现场建档':'登记现场变更'}</Button>
    <DraftNotice draft={draft} label="现场登记"/>
    {open&&<form onSubmit={submit}><fieldset disabled={busy||!!draft.stale}><h3>{initial?'录入场界和首块组件':'修订一个场站对象'}</h3>
    {initial?<><Field label="高程基准"><select value={datum} onChange={e=>draft.change({datum:e.target.value})}><option value="unknown">仅平面 / 高程未知</option><option value="ellipsoid_m">已核对 WGS84 椭球高（米）</option></select></Field>
    <Field label="场界顶点，每行经度 纬度 [椭球高]"><textarea required rows={4} value={boundary} onChange={e=>draft.change({boundary:e.target.value})}/></Field></>:<Field label="现场对象"><select disabled={!doc.data} value={existing} onChange={e=>choose(e.target.value)}><option value="">新增对象</option>{scene.items.map(i=><option value={i.id} key={i.id}>{kinds[i.kind]} · {i.id}</option>)}</select></Field>}
    {doc.isError&&<p role="alert">{getApiErrorMessage(doc.error)} <Button onClick={()=>void doc.refetch()}>重读原始坐标</Button></p>}
    <div className="sp-controls"><Field label="对象类型"><select value={kind} disabled={initial||!!existing} onChange={e=>draft.change({kind:e.target.value})}>{Object.entries(kinds).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></Field>
    <Field label="现场唯一编号"><input required maxLength={64} readOnly={!!existing} value={id} onChange={e=>draft.change({id:e.target.value})}/></Field></div>
    {kind==='panel'&&<div className="sp-controls"><Field label="方阵 / 排号"><input required maxLength={64} value={row} onChange={e=>draft.change({row:e.target.value})}/></Field><Field label="排内位置"><input required type="number" min="1" max="1000000" value={position} onChange={e=>draft.change({position:e.target.value})}/></Field></div>}
    <Field label={kind==='waypoint'?'转折点经度 纬度 [计划椭球高]':'对象顶点，每行经度 纬度 [椭球高]'}><textarea required rows={4} value={coords} onChange={e=>draft.change({coords:e.target.value})}/></Field>
    <div className="sp-controls"><Field label="测量来源 / 记录号"><input required minLength={2} maxLength={240} value={source} onChange={e=>draft.change({source:e.target.value})}/></Field><Field label="测量日期"><input type="date" required value={surveyed} onChange={e=>draft.change({surveyed:e.target.value})}/></Field></div>
    <div className="sp-controls"><Field label="水平误差上界（m）"><input type="number" required min=".000001" max="100" step="any" value={horizontal} onChange={e=>draft.change({horizontal:e.target.value})}/></Field>
    <Field label="垂直误差上界（m，可留空）"><input type="number" min=".000001" max="100" step="any" value={vertical} onChange={e=>draft.change({vertical:e.target.value})}/></Field></div>
    {!initial&&<Field label="变更原因"><input required minLength={3} maxLength={240} value={note} onChange={e=>draft.change({note:e.target.value})}/></Field>}
    {error&&<p className="form-error" role="alert">{error}</p>}<div className="sp-tools"><Button variant="primary" type="submit" loading={busy}>{initial?'保存首版底图':'保存现场修订'}</Button>{existing&&kind!=='boundary'&&<Button type="submit" value="remove">从新版移除</Button>}</div>
    </fieldset></form>}</div>;
}

