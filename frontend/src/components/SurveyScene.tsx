import { useMemo, useState } from 'react';
import { Button } from './ui';
import type { LocalPoint, SiteItem } from '../lib/spatial';

export default function SurveyScene({items, stops, offset, selected, onSelect, issues=[], initialFocus=false}:{
  initialFocus?:boolean; issues?:{segment:number;message:string}[];items:SiteItem[]; stops:string[]; offset:number; selected:string; onSelect:(id:string)=>void;
}) {
  const [oblique,setOblique]=useState(false);
  const [rotation,setRotation]=useState(0);
  const [focus,setFocus]=useState(initialFocus);
  const conflicts=useMemo(()=>new Map(issues.map(issue=>[issue.segment,issue.message])),[issues]);
  const index=useMemo(()=>new Map(items.map(i=>[i.id,i])),[items]);
  const hasZ=items.some(i=>i.vertices[0][2]!=null);
  const three=oblique && hasZ;
  const drawing=useMemo(()=>{
    const angle=three ? rotation*Math.PI/180 : 0;
    let base=Infinity;
    for(const item of items) for(const v of item.vertices) if(v[2]!==null) base=Math.min(base,v[2]);
    function project([e,n,h]:LocalPoint) {
      const x=e*Math.cos(angle)-n*Math.sin(angle);
      const y=e*Math.sin(angle)+n*Math.cos(angle);
      return [x,three ? -y*.57-(h===null?0:h-base)*.82 : -y];
    }
    const shapes=items.map(item=>({item,points:item.vertices.map(project)}));
    const path=stops.map(key=>{
      const i=index.get(key);
      if(!i?.center || (three && i.center[2]===null))return null;
      const [x,y,h]=i.center;
      return project([x,y,h===null?null:h+(i.kind==='panel'?offset:0)]);
    });
    let xMin=Infinity,yMin=Infinity,xMax=-Infinity,yMax=-Infinity;
    function include([x,y]:number[]){xMin=Math.min(xMin,x);xMax=Math.max(xMax,x);yMin=Math.min(yMin,y);yMax=Math.max(yMax,y);}
    const target=shapes.find(s=>s.item.id===selected);
    if(focus&&target) target.points.forEach(include);
    else {for(const s of shapes)s.points.forEach(include);for(const v of path)if(v)include(v);}
    const pad=Math.max((xMax-xMin)*.1,(yMax-yMin)*.1,focus?2:1);
    return {shapes,path,view:[xMin-pad,yMin-pad,xMax-xMin+2*pad,yMax-yMin+2*pad].join(' ')};
  },[items,index,stops,offset,selected,three,rotation,focus]);
  return <section className="sp-map"><header><h2>场站几何</h2><div className="sp-tools"><Button aria-pressed={three} disabled={!hasZ} onClick={()=>setOblique(!oblique)}>{three?'切换俯视':'查看三维'}</Button><Button disabled={!selected} aria-pressed={focus} onClick={()=>setFocus(!focus)}>{focus?'全场范围':'聚焦所选'}</Button></div></header>
    {three&&<label className="sp-rotate">旋转视角<input type="range" min="-180" max="180" step="5" value={rotation} onChange={e=>setRotation(Number(e.target.value))}/>{rotation}°</label>}
    <svg viewBox={drawing.view} aria-label={three?'场站三维轴测图':'场站俯视图，上北右东'} role="img">
      {(['boundary','terrain','panel','exclusion','waypoint'] as const).map(kind=>drawing.shapes.filter(s=>s.item.kind===kind).map(({item,points})=>kind==='waypoint'
        ?<circle key={item.id} cx={points[0][0]} cy={points[0][1]} r=".35" className="sp-turn" onClick={()=>onSelect(item.id)}><title>{item.id}</title></circle>
        :<polygon key={item.id} className={'sp-'+kind+(selected===item.id?' sp-chosen':'')} points={points.map(v=>v.join(',')).join(' ')} onClick={()=>item.center&&onSelect(item.id)}><title>{item.id}</title></polygon>))}
      {drawing.path.map((v,i)=>v&&i>0&&drawing.path[i-1]&&<line key={i} className={conflicts.has(i)?'sp-leg sp-conflict':'sp-leg'} x1={drawing.path[i-1]![0]} y1={drawing.path[i-1]![1]} x2={v[0]} y2={v[1]}><title>航段 {i} {conflicts.get(i)}</title></line>)}
      {drawing.path.map((v,i)=>v&&<circle key={i} className="sp-stop" cx={v[0]} cy={v[1]} r=".18"><title>航点 {i+1} · {stops[i]}</title></circle>)}
    </svg><footer>灰色地形面 · 蓝色组件 · 橙色限制区 · 紫色航线 {issues.length>0&&'· 红色虚线为冲突段'}　{three?'轴测等比例，缺高程轮廓仅作平面参照':'俯视，上北右东'}</footer></section>;
}

