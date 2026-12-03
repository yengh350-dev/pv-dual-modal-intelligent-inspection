import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Button } from '../components/ui';
import { api, getApiErrorMessage } from '../lib/api';

interface Coverage { array: string; whole: boolean; modules: string[] }
export interface Scope { level: string; coverage: Coverage[]; basis: string }
type Entry = {array: string; whole: boolean; codes: string};
const blank = (): Entry => ({array: '', whole: false, codes: ''});
const entries = (scope: Scope) => scope.coverage.map(c => ({...c, codes:c.modules.join('、')}));
const levels = ['方阵', '逆变器', '组串', '组件'];

function ScopeEditor({id, revision, current, saved, cancel}: {
  id:string; revision:number; current?:Scope; saved:()=>void; cancel:()=>void;
}) {
  const [level,setLevel] = useState(current?.level ?? '逆变器');
  const [rows,setRows] = useState<Entry[]>(current ? entries(current) : [blank()]);
  const [basis,setBasis] = useState(current?.basis ?? '');
  const previous = useQuery({queryKey:['meter-prior-scope',id], enabled:!current,
    queryFn:async()=>(await api.get<{data:Scope|null}>('/energy/cases/'+id+'/previous-scope')).data.data});
  const update = useMutation({mutationFn:()=>api.post('/energy/cases/'+id+'/scope', {
    revision, level, basis, coverage:rows.map(r=>({array:r.array.trim(),whole:r.whole,
      modules:r.whole?[]:r.codes.split(/[,，、\n]/).map(v=>v.trim()).filter(Boolean)}))
  }),onSuccess:saved});
  function change(index:number,value:Partial<Entry>) {
    setRows(items=>items.map((r,i)=>i===index?{...r,...value}:r));
  }
  return <form className="energy-subform" onSubmit={e=>{e.preventDefault();update.mutate();}}>
    {previous.data && <Button onClick={()=>{
      const prior=previous.data!;
      setRows(entries(prior));setLevel(prior.level);setBasis(prior.basis);
    }}>带入本站同表已登记范围</Button>}
    <label>表计实际测量层级<select value={level} onChange={e=>setLevel(e.target.value)}>{levels.map(v=><option key={v}>{v}</option>)}</select></label>
    {rows.map((r,i)=><fieldset className="energy-fields" key={i}><legend>覆盖位置 {i+1}</legend>
      <label>方阵编号<input required maxLength={32} value={r.array} onChange={e=>change(i,{array:e.target.value})}/></label>
      <label>接线覆盖<select value={r.whole?'all':'list'} onChange={e=>change(i,{whole:e.target.value==='all'})}>
        <option value="list">仅指定组件</option><option value="all">整座方阵</option></select></label>
      {!r.whole&&<label>组件编号（多个用顿号分隔）<textarea required value={r.codes} onChange={e=>change(i,{codes:e.target.value})}/></label>}
      {rows.length>1&&<Button onClick={()=>setRows(items=>items.filter((_,n)=>n!==i))}>移除此位置</Button>}
    </fieldset>)}
    {rows.length<32&&<Button onClick={()=>setRows(items=>[...items,blank()])}>添加方阵</Button>}
    <label>核对依据<textarea required minLength={4} maxLength={300} value={basis} placeholder="填写竣工图编号、接线记录或现场核对结果" onChange={e=>setBasis(e.target.value)}/></label>
    {update.isError&&<p role="alert">{getApiErrorMessage(update.error,'计量范围未保存')}</p>}
    <div className="energy-review-actions"><Button type="submit" variant="primary" loading={update.isPending}>确认计量范围</Button><Button onClick={cancel}>取消</Button></div>
  </form>;
}

export function MeasurementScope({id,revision,scope,meter,asset,canEdit,refresh}:{
  id:string; revision:number; scope?:Scope; meter:string; asset:string; canEdit:boolean; refresh:()=>void;
}) {
  const [editing,setEditing]=useState(false);
  return <section className="energy-help"><h3>计量范围与巡检位置</h3>
    <p>{meter} → {asset}{scope?' · '+scope.level+'级计量':' · 接线范围待核对'}。少发电量按这台表的覆盖范围估算。</p>
    {scope ? <details><summary>查看覆盖位置与核对依据（{scope.coverage.length} 个方阵）</summary>
      <ul>{scope.coverage.map(c=><li key={c.array}>{c.array} · {c.whole?'整座方阵':c.modules.join('、')}</li>)}</ul>
      <p>{scope.basis}</p></details> : <p>按现场接线登记后，派单时可选择范围内的巡检证据。</p>}
    {canEdit&&!editing&&<Button onClick={()=>setEditing(true)}>{scope?'调整计量范围':'登记计量范围'}</Button>}
    {canEdit&&editing&&<ScopeEditor id={id} revision={revision} current={scope} cancel={()=>setEditing(false)} saved={()=>{refresh();setEditing(false);}}/>}
  </section>;
}
