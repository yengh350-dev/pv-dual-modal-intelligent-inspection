import { useState } from 'react';
import { Download, Minus, Plus } from 'lucide-react';
import { Button } from '../components/ui';

export type Kind='charging'|'cold'|'roof'|'retirement';
type Value=string|number|boolean;
type Group=Record<string,Value>;
export interface Inputs { [key:string]:Value|Group[] }
interface Field {key:string;label:string;type:'number'|'text'|'checkbox'|'select'; min?:number; max?:number; optional?:boolean; choices?:[string,string][];}
const num=(key:string,label:string,min=0,max=1e8,optional=false):Field=>({key,label,type:'number',min,max,optional});
const txt=(key:string,label:string,optional=false):Field=>({key,label,type:'text',optional});
const flag=(key:string,label:string):Field=>({key,label,type:'checkbox'});
const slots=[num('pv','光伏余量 kW'),num('capacity','场站可用容量 kW'),num('price','购电价 元/kWh'),num('export','上网价值 元/kWh')];
const vehicles=[txt('vehicle','车辆编号'),txt('charger','预约桩号'),num('arrival','到站偏移 h',0,23),num('departure','离站偏移 h',1,24),num('demand','表侧补电 kWh',0.001),num('power','最大充电 kW',0.001)];
const cold=[txt('room','库房编号'),num('initial','初始库温 °C',-80,60),num('low','温度下限 °C',-80,60),num('high','温度上限 °C',-80,60),num('target','交班目标上限 °C',-80,60),num('warming','自然升温 °C/h'),num('cooling','制冷降温贡献 °C/h',0.001),num('power','制冷机功率 kW',0.001),num('min_run','最短连续运行 h',1,8),flag('sensor_ok','已核对温度探头与现场标定参数')];
const roof=[txt('zone','屋面分区'),num('area','屋面面积 m²',0.01),num('usable','可用面积比例 0–1',0.001,1),num('density','容量密度 kWp/m²',0.001),num('yield_kwh','年等效发电量 kWh/kWp',0.01),num('own_share','自用比例 0–1',0,1),num('buy','自用价值 元/kWh'),num('sell','上网价值 元/kWh'),num('repair','翻修报价 元'),num('solar_cost','增设光伏 元/kWp'),num('downtime','停产损失 元'),num('annual_om','光伏年运维费 元'),num('years','测算年限',1,40),num('rate','年折现率 0–1',0,1),txt('structure','结构签审编号',true),txt('fire','消防签审编号',true),txt('waterproof','防水签审编号',true)];
const modules=[txt('serial','组件序列号'),txt('location','原安装位置'),num('mass','登记重量 kg',0.001),num('power_pct','实测功率 / 标称 %',0,150,true),{key:'insulation',label:'绝缘测试',type:'select',choices:[['unknown','待检测'],['pass','通过'],['fail','未通过']]} as Field,flag('damage','外观破损')];
function blank(fields:Field[]):Group {return Object.fromEntries(fields.map(f=>[f.key,f.type==='checkbox'?false:f.type==='select'?f.choices![0][0]:'']));}
function fieldsFor(k:Kind){return k==='cold'?cold:k==='roof'?roof:k==='retirement'?[txt('destination','计划接收单位'),num('threshold','复用初筛功率比例 %',1,100)]:[];}
function initial(k:Kind):Inputs {
  const base:Inputs=blank(fieldsFor(k));
  if(k==='charging'||k==='cold'){base.start='';base.slots=[blank(k==='cold'?[...slots,flag('defrost','除霜')]:slots)];}
  if(k==='charging')base.vehicles=[blank(vehicles)];
  if(k==='retirement')base.modules=[blank(modules)];
  return base;
}
function Controls({fields,data,change}:{fields:Field[];data:Group;change:(k:string,v:Value)=>void}){
  return <div className="sc-fields">{fields.map(f=><label key={f.key} className={f.type==='checkbox'?'sc-check':''}>
    {f.type==='checkbox'?<><input name={f.key} type="checkbox" checked={!!data[f.key]} onChange={e=>change(f.key,e.target.checked)}/>{f.label}</>:<>{f.label}{f.optional?'（选填）':''}
    {f.type==='select'?<select name={f.key} value={String(data[f.key]??'')} onChange={e=>change(f.key,e.target.value)}>{f.choices!.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select>:
    <input name={f.key} required={!f.optional} type={f.type} min={f.min} max={f.max} maxLength={f.type==='text'?100:undefined} step={['arrival','departure','min_run','years'].includes(f.key)?1:'any'}
      value={String(data[f.key]??'')} onChange={e=>change(f.key,f.type==='number'&&e.target.value!==''?Number(e.target.value):e.target.value)}/>}</>}
    </label>)}</div>;
}
function parseSheet(text:string, fields:Field[], max:number):Group[] {
  const records:string[][]=[];
  let row:string[]=[],cell='',quoted=false,closed=false;
  const input=text.replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n');
  for(let i=0;i<=input.length;i++){
    const ch=i===input.length?'\n':input[i];
    if(quoted){
      if(ch==='"'&&input[i+1]==='"'){cell+='"';i++;}
      else if(ch==='"'){quoted=false;closed=true;}
      else cell+=ch;
    }else if(ch===','||ch==='\n'){
      row.push(cell.trim());cell='';closed=false;
      if(ch==='\n'){if(row.some(Boolean))records.push(row);row=[];}
    }else if(ch==='"'&&!cell&&!closed)quoted=true;
    else if(closed||ch==='"')throw Error('引号位置无效，请使用标准 CSV 导出');
    else cell+=ch;
  }
  if(quoted)throw Error('CSV 引号未闭合');
  const keys=fields.map(f=>f.key);
  if(records.shift()?.join(',')!==keys.join(','))throw Error('表头须与空白模板完全一致');
  if(!records.length||records.length>max)throw Error('有效行数应在 1 至 '+max+' 之间');
  return records.map((cells,i)=>{
    if(cells.length!==keys.length)throw Error('第 '+(i+2)+' 行列数不一致');
    return Object.fromEntries(fields.map((f,j)=>{
      const raw=cells[j],fail=()=>{throw Error('第 '+(i+2)+' 行「'+f.label+'」无效');};
      if(f.type==='checkbox'){
        if(!['true','false','1','0','是','否'].includes(raw))fail();
        return [f.key,['true','1','是'].includes(raw)];
      }
      if(raw===''&&f.optional)return [f.key,''];
      if(!raw)fail();
      if(f.type==='number'){
        const n=Number(raw);
        if(['arrival','departure','min_run','years'].includes(f.key)&&!Number.isInteger(n))fail();
        if(!Number.isFinite(n)||n<(f.min??0)||n>(f.max??1e8))fail();
        return [f.key,n];
      }
      if(f.type==='text'&&raw.length>100)fail();
      if(f.type==='select'&&!f.choices?.some(([v])=>v===raw))fail();
      return [f.key,raw];
    }));
  });
}
function SheetImport({fields,max,change,title}:{fields:Field[];max:number;change:(rows:Group[])=>void;title:string}){
  const [message,setMessage]=useState('');
  function template(){
    const url=URL.createObjectURL(new Blob(['\ufeff'+fields.map(f=>f.key).join(',')+'\r\n'],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=title+'模板.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  return <details className="energy-help"><summary>批量填写{title}</summary><p>{fields.map(f=>f.key+'（'+f.label+'）').join('、')}。{fields.some(f=>f.type==='checkbox')?'布尔值填“是”或“否”。':''}{fields.some(f=>f.key==='insulation')?'绝缘状态填 pass、fail 或 unknown。':''}</p>
    <Button onClick={template}><Download size={14}/>下载表头</Button><label>导入 CSV 并替换本表<input type="file" accept=".csv,text/csv" onChange={async e=>{
      const file=e.currentTarget.files?.[0];e.currentTarget.value='';if(!file)return;
      try{if(file.size>1000000)throw Error('文件超过 1 MB');const rows=parseSheet(await file.text(),fields,max);change(rows);setMessage('已填入 '+rows.length+' 行，保存前可继续核对。');}
      catch(error){setMessage(error instanceof Error?error.message:'文件读取失败');}
    }}/></label>{message&&<p role="status">{message}</p>}</details>;
}
function Rows({title,fields,rows,change,max,copy}:{title:string;fields:Field[];rows:Group[];change:(r:Group[])=>void;max:number;copy?:boolean}){
  return <fieldset className="sc-rows"><legend>{title}</legend><SheetImport fields={fields} max={max} title={title} change={change}/>{rows.map((row,i)=><div key={i} className="sc-entry"><div className="sc-entry-title"><strong>{title} {i+1}</strong>
    {rows.length>1&&<Button aria-label={'移除'+title+(i+1)} onClick={()=>change(rows.filter((_,j)=>i!==j))}><Minus size={14}/></Button>}</div>
    <Controls fields={fields} data={row} change={(key,val)=>change(rows.map((r,j)=>i===j?{...r,[key]:val}:r))}/></div>)}
    <Button disabled={rows.length>=max} onClick={()=>change([...rows,copy?{...rows[rows.length-1]}:blank(fields)])}><Plus size={14}/>添加{title}</Button></fieldset>;
}
export function InputForm({kind,source,submit,pending,error}:{kind:Kind;source?:Inputs;submit:(v:Inputs,title:string)=>void;pending:boolean;error:string}){
  const [v,set]=useState<Inputs>(()=>source?{...source,start:typeof source.start==='string'?new Date(Date.parse(source.start)+8*3600000).toISOString().slice(0,16):''}:initial(kind));
  const [title,setTitle]=useState('');
  function change(key:string,value:Value|Group[]){set(prev=>({...prev,[key]:value}));}
  return <form className="energy-sheet sc-form" onSubmit={e=>{e.preventDefault();const out={...v};if(kind==='cold'||kind==='charging')out.start=String(v.start)+':00+08:00';else delete out.start;
    if(kind==='retirement')out.modules=(v.modules as Group[]).map(m=>m.power_pct===''?Object.fromEntries(Object.entries(m).filter(([k])=>k!=='power_pct')):m);
    submit(out,title);}}>
    <label>方案或批次名称<input required minLength={2} maxLength={120} name="title" value={title} onChange={e=>setTitle(e.target.value)}/></label>
    {(kind==='cold'||kind==='charging')&&<><label>排班开始整点（北京时间）<input required type="datetime-local" name="start" step={3600} value={String(v.start)} onChange={e=>change('start',e.target.value)}/></label>
      <p>每行代表连续一小时。填写扣除基础负荷后的场站总余量，系统再扣除本站其他已采纳计划的占用。</p>
      <Rows title="时段" fields={kind==='cold'?[...slots,flag('defrost','该时段除霜')]:slots} rows={v.slots as Group[]} max={24} copy change={a=>change('slots',a)}/></>}
    {kind==='charging'&&<><p>到离站按相对开始时刻的小时数填写，例如 0 至 2 表示前两个时段。电量使用充电表侧需求，含预计损耗。</p><Rows title="车辆" fields={vehicles} rows={v.vehicles as Group[]} max={40} change={a=>change('vehicles',a)}/></>}
    {kind==='cold'&&<p>按班初停机、可立即启动的单机建立逐时库温模型。升温和制冷贡献取同一运行工况的现场标定值。货品温度与食品放行由现场另行核验。</p>}
    {kind==='roof'&&<p>比较仅翻修和同期增设光伏。输入业主报价及现场测算值；缺少签审资料时可保留测算、派工补勘。</p>}
    <Controls fields={fieldsFor(kind)} data={v as Group} change={change}/>
    {kind==='retirement'&&<Rows title="组件" fields={modules} rows={v.modules as Group[]} max={500} change={a=>change('modules',a)}/>}
    {error&&<p role="alert">{error}</p>}<Button type="submit" variant="primary" loading={pending}>计算并保存方案</Button>
  </form>;
}

