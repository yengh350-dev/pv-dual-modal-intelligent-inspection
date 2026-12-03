import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { RotateCcw, Undo2 } from 'lucide-react';
import { Button, Field } from '../ui';
import { releaseURLs, type PairPoint } from '../../lib/analysisTasks';

export type RegistrationMode = 'auto' | 'control_points' | 'advanced';
type Channel = 'rgb' | 'thermal';
type Position = [number, number];
const label = { rgb:'可见光 RGB', thermal:'热红外 Thermal' };
const clamp = (value:number) => Math.max(0, Math.min(1, value));

function useFileURL(file:File|null) {
  const [preview,setPreview]=useState<{file:File;url:string}|null>(null);
  useEffect(()=>{
    if (!file) { setPreview(null); return; }
    const url=URL.createObjectURL(file); setPreview({file,url});
    return ()=>releaseURLs([url]);
  },[file]);
  return preview?.file===file?preview?.url:undefined;
}

export function PairedUpload({rgb,thermal,onRgb,onThermal,mode,onMode,points,onPoints,disabled}: {
  rgb:File|null; thermal:File|null; onRgb:(file:File|null)=>void; onThermal:(file:File|null)=>void;
  mode:RegistrationMode; onMode:(mode:RegistrationMode)=>void; points:PairPoint[];
  onPoints:(points:PairPoint[])=>void; disabled:boolean;
}) {
  const rgbURL=useFileURL(rgb), thermalURL=useFileURL(thermal);
  return <section className="paired-upload" aria-label="同场景双模态上传">
    <p className="paired-help">上传同一场景、视野重叠的两张原图。自动配准通过后可查看叠加结果；普通热红外图片不提供温度测量。</p>
    <div className="paired-columns">
      <Field label="可见光 RGB 原图 · JPG / PNG，≤ 8 MB"><input data-testid="paired-rgb-file" type="file" required={!rgb} accept="image/jpeg,image/png" disabled={disabled} onChange={event=>onRgb(event.target.files?.[0]??null)} />{rgb?<span className="paired-file-name">已选择：{rgb.name}</span>:null}</Field>
      <Field label="热红外 Thermal 原图 · JPG / PNG，≤ 8 MB"><input data-testid="paired-thermal-file" type="file" required={!thermal} accept="image/jpeg,image/png" disabled={disabled} onChange={event=>onThermal(event.target.files?.[0]??null)} />{thermal?<span className="paired-file-name">已选择：{thermal.name}</span>:null}</Field>
    </div>
    <Field label="配准方式"><select data-testid="pair-registration-mode" value={mode} disabled={disabled} onChange={event=>onMode(event.target.value as RegistrationMode)}>
      <option value="auto">自动配准（默认）</option><option value="control_points">手动对应点</option><option value="advanced">已有配准记录（高级）</option>
    </select></Field>
    {mode==='control_points'?<PointEditor key={(rgbURL??'')+(thermalURL??'')} rgbURL={rgbURL} thermalURL={thermalURL} points={points} onPoints={onPoints} disabled={disabled} />:
      <div className="paired-columns paired-previews">{(['rgb','thermal'] as const).map(channel=><figure key={channel}><figcaption>{label[channel]}</figcaption>{(channel==='rgb'?rgbURL:thermalURL)?<PreviewImage src={(channel==='rgb'?rgbURL:thermalURL)!} alt={label[channel]+'待提交原图'} />:<p className="paired-empty">选择{label[channel]}原图后预览</p>}</figure>)}</div>}
  </section>;
}

function PreviewImage({src,alt}:{src:string;alt:string}) {
  const [failed,setFailed]=useState(false);
  useEffect(()=>setFailed(false),[src]);
  return failed?<p className="analysis-alert" role="alert">无法解码原图，请更换有效的 JPG 或 PNG 文件。</p>:<img src={src} alt={alt} onError={()=>setFailed(true)} />;
}

function PointEditor({rgbURL,thermalURL,points,onPoints,disabled}: {
  rgbURL?:string;thermalURL?:string;points:PairPoint[];onPoints:(points:PairPoint[])=>void;disabled:boolean;
}) {
  const [role,setRole]=useState<PairPoint['role']>('fit');
  const [pending,setPending]=useState<{channel:Channel;position:Position;role:PairPoint['role']}|null>(null);
  const [message,setMessage]=useState('');
  const fit=points.filter(point=>point.role==='fit').length, check=points.length-fit;
  const rgbRef=useRef<HTMLButtonElement>(null), thermalRef=useRef<HTMLButtonElement>(null);
  const helpId=useId();
  const choose=(channel:Channel,position:Position)=>{
    if(disabled||points.length>=40)return;
    setMessage('');
    if(!pending||pending.channel===channel) {
      setPending({channel,position,role});
      (channel==='rgb'?thermalRef:rgbRef).current?.focus();
      return;
    }
    const point:PairPoint={rgb:channel==='rgb'?position:pending.position,thermal:channel==='thermal'?position:pending.position,role:pending.role};
    if(points.some(previous=>(['rgb','thermal'] as const).some(side=>Math.hypot(previous[side][0]-point[side][0],previous[side][1]-point[side][1])<.001))) {
      setMessage('对应点与已有点重合，请选择独立位置。'); return;
    }
    onPoints([...points,point]);setPending(null);
    rgbRef.current?.focus();
  };
  const undo=()=>{if(pending)setPending(null);else onPoints(points.slice(0,-1));setMessage('');};
  return <div className="paired-point-editor">
    <p id={helpId} className="paired-help">在两张图中依次选择同一位置。至少 6 对拟合点、2 对独立检查点，最多 40 对；在共同可见的组件区域分散选点，不必覆盖整张图；检查点不要复用拟合点。键盘：Tab 聚焦图像，方向键移动 1%，Shift + 方向键移动 0.1%，Enter 放置。</p>
    <div className="paired-point-toolbar"><Field label="下一对点用途"><select value={role} disabled={disabled||!!pending} onChange={event=>setRole(event.target.value as PairPoint['role'])}><option value="fit">拟合点 F</option><option value="check">独立检查点 C</option></select></Field><span role="status">拟合 {fit} / ≥6 · 检查 {check} / ≥2</span><Button disabled={disabled||(!pending&&!points.length)} onClick={undo}><Undo2 />撤销</Button><Button disabled={disabled||(!pending&&!points.length)} onClick={()=>{setPending(null);onPoints([]);setMessage('');}}><RotateCcw />重置</Button></div>
    <p className="paired-help" role="status">{message||(points.length>=40?'已达到 40 对上限，可删除或重置后继续。':pending?`第 ${points.length+1} 对：请在${label[pending.channel==='rgb'?'thermal':'rgb']}图中选择对应位置`:`选择第 ${points.length+1} 对${role==='fit'?'拟合':'独立检查'}点`)}</p>
    <div className="paired-columns">{(['rgb','thermal'] as const).map(channel=><PointCanvas key={channel} channel={channel} url={channel==='rgb'?rgbURL:thermalURL} points={points} pending={pending?.channel===channel?pending:null} disabled={disabled||!rgbURL||!thermalURL||points.length>=40} helpId={helpId} buttonRef={channel==='rgb'?rgbRef:thermalRef} onChoose={position=>choose(channel,position)} />)}</div>
    {points.length?<ol className="paired-point-list" aria-label="已保存对应点">{points.map((point,index)=><li key={index}><strong>{point.role==='fit'?'F':'C'}{index+1} · {point.role==='fit'?'拟合':'检查'}</strong><span>RGB {point.rgb.map(v=>(v*100).toFixed(1)).join(', ')}% · Thermal {point.thermal.map(v=>(v*100).toFixed(1)).join(', ')}%</span><Button variant="ghost" disabled={disabled} onClick={()=>{onPoints(points.filter((_,i)=>i!==index));setPending(null);}} aria-label={`删除第 ${index+1} 对点`}>删除</Button></li>)}</ol>:null}
  </div>;
}

function PointCanvas({channel,url,points,pending,disabled,helpId,buttonRef,onChoose}: {
  channel:Channel;url?:string;points:PairPoint[];pending:{position:Position;role:PairPoint['role']}|null;
  disabled:boolean;helpId:string;buttonRef:React.RefObject<HTMLButtonElement|null>;onChoose:(position:Position)=>void;
}) {
  const [cursor,setCursor]=useState<Position>([.5,.5]);
  const [zoom,setZoom]=useState(100);
  const viewportRef=useRef<HTMLDivElement>(null);
  const [loaded,setLoaded]=useState(false), [failed,setFailed]=useState(false);
  const keyDown=(event:KeyboardEvent<HTMLButtonElement>)=>{
    if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return;
    event.preventDefault();const step=event.shiftKey?.001:.01;
    const next:Position=[clamp(cursor[0]+(event.key==='ArrowLeft'?-step:event.key==='ArrowRight'?step:0)),clamp(cursor[1]+(event.key==='ArrowUp'?-step:event.key==='ArrowDown'?step:0))];
    setCursor(next);
    const viewport=viewportRef.current, canvas=buttonRef.current;
    if(viewport&&canvas){
      const x=next[0]*canvas.offsetWidth,y=next[1]*canvas.offsetHeight;
      if(x<viewport.scrollLeft+20||x>viewport.scrollLeft+viewport.clientWidth-20)viewport.scrollLeft=Math.max(0,x-viewport.clientWidth/2);
      if(y<viewport.scrollTop+20||y>viewport.scrollTop+viewport.clientHeight-20)viewport.scrollTop=Math.max(0,y-viewport.clientHeight/2);
    }
  };
  return <figure><figcaption className="paired-canvas-caption"><span>{label[channel]} · 光标 {(cursor[0]*100).toFixed(1)}%, {(cursor[1]*100).toFixed(1)}%</span><label className="paired-zoom">缩放<select aria-label={label[channel]+'放大比例'} value={zoom} disabled={!url} onChange={event=>setZoom(Number(event.target.value))}><option value={100}>100%</option><option value={200}>200%</option><option value={300}>300%</option></select></label></figcaption>{url?<>
    {failed?<p className="analysis-alert" role="alert">原图无法预览，请更换文件。</p>:null}
    <div ref={viewportRef} className="paired-point-viewport" role="region" aria-label={label[channel]+'图像滚动视口'} tabIndex={0}>
    <button type="button" ref={buttonRef} className="paired-point-canvas" style={{width:zoom+'%'}} data-testid={channel+'-point-canvas'} aria-label={label[channel]+'对应点画布'} aria-describedby={helpId} disabled={disabled||!loaded||failed} onKeyDown={keyDown} onClick={event=>{
      const bounds=event.currentTarget.getBoundingClientRect();
      const point:Position=event.detail===0?cursor:[clamp((event.clientX-bounds.left)/bounds.width),clamp((event.clientY-bounds.top)/bounds.height)];
      setCursor(point);onChoose(point);
    }}>
      <img src={url} alt={label[channel]+'原图，选择对应点'} draggable={false} onLoad={()=>setLoaded(true)} onError={()=>setFailed(true)} />
      {points.map((point,index)=><span key={index} className={'paired-point-mark point-'+point.role} style={{left:point[channel][0]*100+'%',top:point[channel][1]*100+'%'}} aria-hidden="true">{point.role==='fit'?'F':'C'}{index+1}</span>)}
      {pending?<span className="paired-point-mark point-pending" style={{left:pending.position[0]*100+'%',top:pending.position[1]*100+'%'}} aria-hidden="true">{pending.role==='fit'?'F':'C'}{points.length+1}?</span>:null}
      <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden="true"><path className="point-cursor" d={`M ${cursor[0]*1000-16} ${cursor[1]*1000} h 32 M ${cursor[0]*1000} ${cursor[1]*1000-16} v 32`} /></svg>
    </button></div></>:<p className="paired-empty">先选择{label[channel]}原图</p>}</figure>;
}
