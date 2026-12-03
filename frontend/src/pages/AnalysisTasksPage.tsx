import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowRight, Download, Layers2, Plus, RefreshCw, ScanSearch, X } from 'lucide-react';
import { Button, Field, IconButton, Status } from '../components/ui';
import { getApiErrorMessage } from '../lib/api';
import { downloadBlob, downloadJson } from '../lib/actions';
import { createRequestId } from '../lib/requestId';
import { getLiveMissions, type LiveModality } from '../lib/liveInspection';
import { changeAnalysis, hasTimeConflict, exportAnalysis, getFieldPackage, getAnalysis, listAnalysis, submitAnalysis, getAnalysisOriginal, type PairPoint, type TaskState } from '../lib/analysisTasks';
import { PairedUpload, type RegistrationMode } from '../components/analysis/PairedUpload';
import PairedAnalysisResult, { readablePairReason } from '../components/analysis/PairedAnalysisResult';
import './analysis-tasks.css';
import '../components/analysis/paired-analysis.css';

const stateText:Record<TaskState,string> = {queued:'排队中',running:'检测中',cancel_requested:'取消待确认',cancelled:'已取消',succeeded:'检测完成',failed:'执行失败'};
const active = (state:TaskState) => ['queued','running','cancel_requested'].includes(state);
const tone = (state:TaskState) => state==='failed'?'danger':state==='succeeded'?'good':state==='running'?'info':'neutral';
const reasons:Record<string,string> = {
  CAPTURE_SOURCE_CONFLICT:'文件内时差与声明时差冲突，请核对原图及设备时钟记录', CAPTURE_CLOCK_UNVERIFIED:'设备采集时钟未校验', CAPTURE_SKEW_EXCEEDED:'采集时间差超过 120 ms',
  REGISTRATION_UNVERIFIED:'缺少配准质量证明', REGISTRATION_ERROR_EXCEEDED:'配准误差超过 3 px',
  MAPPING_MISSING:'缺少 RGB → Thermal 坐标映射', MAPPING_DEGENERATE:'坐标映射退化', MAPPING_POLE:'坐标映射包含无效区域',
  PAIR_NOT_PROVIDED:'单通道检测', MODALITY_UNAVAILABLE:'一个通道未能执行，保留另一通道结果',
  FRAME_METADATA_INVALID:'采集时间记录不完整，需核对原始记录', REGISTRATION_INVALID:'配准记录格式无效，需重新标定',
  ASSOCIATION_UNAVAILABLE:'空间关联未完成，两个通道结果已独立保留',
  ASSOCIATION_AMBIGUOUS:'存在多个近似位置候选，未强行配对，需人工比对',
  TARGET_BELOW_REGISTRATION_RESOLUTION:'目标尺寸不足以消除配准误差，需更清晰的原图或更准确的标定',
  INVALID_OR_OUTSIDE_GEOMETRY:'部分候选几何无效或超出有效视场，已跳过关联',
  DETECTION_LIMIT_EXCEEDED:'候选数量超过关联上限，需检查检测配置',
};
const failureText:Record<string,string> = {
  FRAME_HAS_NO_SPATIAL_DETAIL:'画面为单一颜色，没有可检测的纹理。请检查镜头、视频信号或重新上传原图。',
  INPUT_HASH_MISMATCH:'原图完整性校验失败，请重新提交原始文件',
  INPUT_DIMENSION_MISMATCH:'原图尺寸与留档记录不一致，请重新提交',
  MODEL_SNAPSHOT_MISMATCH:'部署模型与提交时版本不一致，请确认模型后重新提交；重试不会更换锁定版本',
  MODEL_RESULT_INVALID:'模型输出未通过尺寸或版本校验，请检查检测服务',
  MODEL_UNAVAILABLE:'模型不可用，请检查权重、依赖或重启检测服务',
  INPUT_OR_MODEL_INVALID:'原图或模型输入无效，请核对文件和采集记录',
  MODEL_EXECUTION_FAILED:'模型执行失败，请检查服务日志后重试',
  INVALID_TASK_CONFIG:'任务检测配置无效，请重新提交任务',
  EVIDENCE_MISSING:'原图或配对记录缺失，请重新提交任务',
  EVIDENCE_RELATION_INVALID:'证据与巡检任务不对应，请核对来源后重新提交',
  EXECUTION_FAILED:'任务执行未完成，请检查服务日志后重试',
};
const dateText=(value:string|null)=>value?new Date(value).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'—';

export default function AnalysisTasksPage() {
  const [params]=useSearchParams();
  return <AnalysisWorkspace key={params.get('mission')??''} />;
}

function AnalysisWorkspace() {
  const [params,setParams]=useSearchParams(), cache=useQueryClient();
  const missionFilter=params.get('mission')??'', selectedId=params.get('task');
  const missions=useQuery({queryKey:['live-missions'],queryFn:getLiveMissions});
  const tasks=useQuery({queryKey:['analysis-tasks',missionFilter],queryFn:()=>listAnalysis(missionFilter),
    refetchInterval:query=>query.state.data?.some(item=>active(item.state))?2000:false});
  const selected=useQuery({queryKey:['analysis-task',selectedId],queryFn:()=>getAnalysis(selectedId!),enabled:!!selectedId,
    refetchInterval:query=>query.state.data && active(query.state.data.state)?1500:false});
  const followId=params.get('followObservation');
  const followIndex=params.get('followCandidate'), followRevision=params.get('followRevision');
  const hasFollowup=['followObservation','followCandidate','followRevision'].some(key=>params.has(key));
  const followup=followId&&followIndex!==null&&/^\d+$/.test(followIndex)&&followRevision&&/^[1-9]\d*$/.test(followRevision)
    ?{observationId:followId,detectionIndex:Number(followIndex),revision:Number(followRevision)}:undefined;
  function clearSubmission(next:URLSearchParams) {
    for(const key of ['submit','followObservation','followCandidate','followRevision'])next.delete(key);
  }
  const createOpen=params.get('submit')==='1';
  const setCreateOpen=(value:boolean|((current:boolean)=>boolean))=>{
    const next=new URLSearchParams(params);
    if(typeof value==='function'?value(createOpen):value)next.set('submit','1');else clearSubmission(next);
    setParams(next);
  };
  const [busy,setBusy]=useState(false), [error,setError]=useState('');
  const [image,setImage]=useState<File|null>(null), [pair,setPair]=useState<File|null>(null);
  const [mission,setMission]=useState(missionFilter), [modality,setModality]=useState<LiveModality>('RGB');
  const missionOptions=missions.data??[];
  const requestedMission=followup?missionFilter:mission || missionFilter || (missionOptions.length===1?missionOptions[0].id:'');
  const submissionMission=missionOptions.some(item=>item.id===requestedMission)?requestedMission:'';
  const [uploadMode,setUploadMode]=useState<'paired'|'single'>('paired');
  const [registrationMode,setRegistrationMode]=useState<RegistrationMode>('auto');
  const [points,setPoints]=useState<PairPoint[]>([]);
  const [inputVersion,setInputVersion]=useState(0);
  const [confidence,setConfidence]=useState(.4), [registration,setRegistration]=useState('');
  const [clock,setClock]=useState(''), [capture,setCapture]=useState(''), [pairCapture,setPairCapture]=useState('');
  const key=useRef(createRequestId());
  useEffect(()=>{key.current=createRequestId();},[image,pair,mission,modality,confidence,registration,clock,capture,pairCapture,uploadMode,registrationMode,points,followId,followIndex,followRevision]);
  const select=(id:string|null)=>{const next=new URLSearchParams(params);if(id)next.set('task',id);else next.delete('task');setParams(next);};
  const fileChanged=(channel:'image'|'pair',file:File|null)=>{
    setError('');setPoints([]);setRegistration('');setClock('');setCapture('');setPairCapture('');
    if(file&&(file.size>8*1024*1024||!['image/jpeg','image/png'].includes(file.type))){
      setError('请选择不超过 8 MB 的 JPG 或 PNG 原图。');file=null;
    }
    if(channel==='image')setImage(file);else setPair(file);
  };
  const changeUploadMode=(mode:'paired'|'single')=>{
    setUploadMode(mode);setModality(mode==='paired'?'RGB':'THERMAL');
    setImage(null);setPair(null);setPoints([]);setRegistration('');setRegistrationMode('auto');
    setClock('');setCapture('');setPairCapture('');setError('');setInputVersion(value=>value+1);
  };
  const reconfigure=async()=>{
    if(!selected.data||busy)return;
    const task=selected.data;setBusy(true);setError('');
    try {
      const [rgb,thermal]=await Promise.all([getAnalysisOriginal(task.id,'RGB'),getAnalysisOriginal(task.id,'THERMAL')]);
      setUploadMode('paired');setModality('RGB');setMission(task.missionId);
      const rgbMeta=task.result?.lineage.find(frame=>frame.modality==='RGB')?.metadata;
      const thermalMeta=task.result?.lineage.find(frame=>frame.modality==='THERMAL')?.metadata;
      const originalFile=(blob:Blob,channel:string,source:unknown)=>new File([blob],
        typeof source==='string'&&source?source:task.id+'-'+channel+(blob.type==='image/jpeg'?'.jpg':'.png'),{type:blob.type});
      setImage(originalFile(rgb,'RGB',rgbMeta?.source_name));
      setPair(originalFile(thermal,'THERMAL',thermalMeta?.source_name));
      setRegistration('');setRegistrationMode('control_points');setPoints([]);setInputVersion(value=>value+1);
      const sameClock=rgbMeta?.timestamp_kind==='device_capture'&&thermalMeta?.timestamp_kind==='device_capture'&&typeof rgbMeta.clock_id==='string'&&rgbMeta.clock_id===thermalMeta.clock_id&&typeof rgbMeta.captured_at==='string'&&typeof thermalMeta.captured_at==='string';
      setClock(sameClock?String(rgbMeta?.clock_id):'');setCapture(sameClock?String(rgbMeta?.captured_at):'');setPairCapture(sameClock?String(thermalMeta?.captured_at):'');
      if(task.config?.confidence!=null)setConfidence(task.config.confidence);
      key.current=createRequestId();setCreateOpen(true);
      window.requestAnimationFrame(()=>document.querySelector('.analysis-submit')?.scrollIntoView({block:'start'}));
    } catch(caught){setError(getApiErrorMessage(caught,'原图读取失败，请重试或重新选择两张原图。'));}
    finally{setBusy(false);}
  };
  const enoughPoints=points.filter(point=>point.role==='fit').length>=6&&points.filter(point=>point.role==='check').length>=2&&points.length<=40;
  const submit=async(event:FormEvent)=>{
    event.preventDefault(); if(!image||busy)return;setBusy(true);setError('');
    try {
      if(hasFollowup&&(!followup||!missionFilter))throw new Error('补拍来源不完整，请从原候选重新进入。');
      if(!submissionMission)throw new Error('请选择本次采集对应的巡检任务。');
      let mapping:Record<string,unknown>={};
      if(uploadMode==='paired'&&!pair)throw new Error('请选择同一场景的 RGB 和 Thermal 两张原图。');
      if(pair&&registrationMode==='control_points'&&!enoughPoints)throw new Error('手动配准需要至少 6 对拟合点和 2 对独立检查点，最多 40 对。');
      if(pair&&registrationMode==='advanced') {
        if(!registration.trim())throw new Error('请填写已有配准记录，或切换为自动配准。');
        try { mapping=JSON.parse(registration); } catch { throw new Error('标定记录的 JSON 格式有误，请核对括号、引号和逗号。'); }
        if(!mapping||typeof mapping!=='object'||Array.isArray(mapping))throw new Error('配准记录应为 JSON 对象。');
        if(!Array.isArray(mapping.homography)||mapping.homography.length!==9||!mapping.reference||mapping.rmse_px==null)throw new Error('请提供完整的九项矩阵、标定记录标识和红外像素误差。');
      }
      const hasClock=!!clock.trim()&&!!capture&&!!pairCapture;
      if (pair && (clock.trim()||capture||pairCapture) && !hasClock) throw new Error('请完整填写共同设备时钟及两张图的采集时间，或全部留空。');
      const task=await submitAnalysis({image,pairedImage:pair??undefined,missionId:submissionMission,modality,confidence,key:key.current,followup,
        metadata:{source_kind:'upload',source_name:image.name.slice(0,120),timestamp_kind:hasClock?'device_capture':'unknown',...(hasClock?{clock_id:clock.trim(),captured_at:capture}:{})},
        pairedMetadata:pair?{source_kind:'upload',source_name:pair.name.slice(0,120),timestamp_kind:hasClock?'device_capture':'unknown',...(hasClock?{clock_id:clock.trim(),captured_at:pairCapture}:{})}:undefined,
        registration:mapping,pairOptions:pair&&registrationMode!=='advanced'?{mode:registrationMode, ...(registrationMode==='control_points'?{points}:{} )}:undefined});
      const next=new URLSearchParams(params); if(missionFilter)next.set('mission',submissionMission);next.set('task',task.id);clearSubmission(next);setParams(next);key.current=createRequestId();
      await cache.invalidateQueries({queryKey:['analysis-tasks']});
    } catch(caught){setError(getApiErrorMessage(caught,caught instanceof Error?caught.message:'任务未提交，请重试。'));}
    finally{setBusy(false);}
  };
  const action=async(id:string,command:'cancel'|'retry')=>{
    if(busy)return;setBusy(true);setError('');
    try{await changeAnalysis(id,command);await cache.invalidateQueries({queryKey:['analysis-tasks']});await cache.invalidateQueries({queryKey:['analysis-task',id]});}
    catch(caught){setError(getApiErrorMessage(caught));}finally{setBusy(false);}
  };
  const exportResult=async(asPackage=false)=>{
    if(!selectedId||busy)return;setBusy(true);setError('');
    try{
      if(asPackage)downloadBlob('inspection-'+selectedId+'.zip',await getFieldPackage(selectedId));
      else downloadJson('analysis-'+selectedId+'.json',await exportAnalysis(selectedId));
    }
    catch(caught){setError(getApiErrorMessage(caught));}finally{setBusy(false);}
  };
  const result=selected.data?.result, observation=selected.data?.observation;
  const timeConflict=!!result&&hasTimeConflict(result.fusion);
  const startWaitMs=result?.timing.submissionToAttemptStartMs??result?.timing.queueWaitMs;
  const registrationResidual=result?.registration?result.registration.rmsePx:result?.fusion.registrationRmsePx;
  return <div className="page analysis-tasks">
    <header className="analysis-heading field-heading field-sensor"><div><h1>证据分析队列</h1><p>原图检测、双通道关联与复核留档</p></div><div><Link to={missionFilter?'/command-center?mission='+encodeURIComponent(missionFilter):'/command-center'}><ArrowRight />视频巡检</Link><Button onClick={()=>void tasks.refetch()} disabled={tasks.isFetching}><RefreshCw />刷新</Button><Button variant="primary" aria-expanded={createOpen} onClick={()=>setCreateOpen(value=>!value)} disabled={busy}><Plus />{createOpen?'收起上传表单':'提交原图'}</Button></div></header>
    {error?<div className="analysis-alert" role="alert">{error}</div>:null}
    {missions.isError?<div className="analysis-alert" role="alert">任务库暂不可达，不能提交新分析。<Button onClick={()=>void missions.refetch()}><RefreshCw />重读任务库</Button></div>:null}
    {createOpen?<form className="analysis-submit" onSubmit={submit}>
      {hasFollowup?<p role="status">{followup?'正在补拍候选 #'+(followup.detectionIndex+1)+' · 第 '+followup.revision+' 版复核要求。请提交这次现场采集的照片。':'补拍来源不完整，请从原候选重新进入。'}</p>:null}
      <div className="analysis-form-grid">
        <Field label="巡检任务"><select required value={submissionMission} disabled={busy||hasFollowup} onChange={event=>setMission(event.target.value)}><option value="" disabled>选择本次采集所属任务</option>{missions.data?.map(item=><option key={item.id} value={item.id}>{item.id} · {item.name}</option>)}</select></Field>
        <Field label="分析方式"><select value={uploadMode} disabled={busy} onChange={event=>changeUploadMode(event.target.value as 'paired'|'single')}><option value="paired">同场景 RGB + Thermal</option><option value="single">单通道原图</option></select></Field>
        {uploadMode==='single'?<><Field label="原图通道"><select value={modality} disabled={busy} onChange={event=>{setModality(event.target.value as LiveModality);setImage(null);setInputVersion(value=>value+1);}}><option value="THERMAL">热红外</option><option value="RGB">可见光 RGB</option></select></Field><Field label="原始图像 · 不超过 8 MB"><input key={inputVersion} type="file" required accept="image/jpeg,image/png" disabled={busy} onChange={event=>fileChanged('image',event.target.files?.[0]??null)} /></Field></>:null}
        <Field label="候选置信度阈值"><input type="number" min=".05" max=".95" step=".05" value={confidence} disabled={busy} onChange={event=>setConfidence(Number(event.target.value))} /></Field>
      </div>
      {uploadMode==='paired'?<PairedUpload key={inputVersion} rgb={image} thermal={pair} onRgb={file=>fileChanged('image',file)} onThermal={file=>fileChanged('pair',file)} mode={registrationMode} onMode={setRegistrationMode} points={points} onPoints={setPoints} disabled={busy} />:null}
      {pair?<details className="analysis-calibration" open={registrationMode==='advanced'||undefined}><summary><Layers2 />设备时间{registrationMode==='advanced'?'与已有配准记录':'（可选）'}</summary><div className="analysis-form-grid"><Field label="共同设备时钟 ID"><input value={clock} disabled={busy} maxLength={80} onChange={event=>setClock(event.target.value)} /></Field><Field label="RGB 采集时间（含时区）"><input value={capture} disabled={busy} placeholder="2026-10-05T08:00:00+08:00" onChange={event=>setCapture(event.target.value)} /></Field><Field label="Thermal 采集时间（含时区）"><input value={pairCapture} disabled={busy} placeholder="2026-10-05T08:00:00+08:00" onChange={event=>setPairCapture(event.target.value)} /></Field></div>{registrationMode==='advanced'?<Field label="配准 JSON · RGB 归一化坐标 → Thermal 归一化坐标"><textarea value={registration} disabled={busy} onChange={event=>setRegistration(event.target.value)} placeholder={'{"homography":[...9个数],"reference":"标定记录ID","rmse_px":1.5}'} /></Field>:<p className="paired-help">未知可留空，空间配准与采集时间校验分别展示。</p>}</details>:null}
      <div className="analysis-submit-footer"><span>模型原生检测配置 · 结果须人工复核{uploadMode==='paired'?' · 配准通过后提供空间叠加':''}</span><Button onClick={()=>setCreateOpen(false)} disabled={busy}>收起</Button><Button type="submit" variant="primary" disabled={!image||!submissionMission||(uploadMode==='paired'&&(!pair||(registrationMode==='control_points'&&!enoughPoints)))} loading={busy}><ScanSearch />进入分析队列</Button></div>
    </form>:null}
    <div className="analysis-scope"><label>任务范围<select aria-label="分析任务范围" value={missionFilter} disabled={createOpen||busy} onChange={event=>{setMission(event.target.value);const next=new URLSearchParams();if(event.target.value)next.set('mission',event.target.value);setParams(next);}}><option value="">全部任务</option>{missions.data?.map(item=><option key={item.id} value={item.id}>{item.id}</option>)}</select></label><span role="status">{tasks.isPending?'正在读取队列':tasks.isError?'服务不可达':`最近 ${tasks.data?.length??0} 条 · ${tasks.data?.filter(item=>active(item.state)).length??0} 条处理中`}</span></div>
    {tasks.isError?<div className="analysis-empty" role="alert"><p>{getApiErrorMessage(tasks.error)}</p><Button onClick={()=>void tasks.refetch()}><RefreshCw />重新读取</Button></div>:tasks.data?.length?<div className="analysis-table-scroll"><table><thead><tr><th>证据任务</th><th>通道</th><th>提交时间</th><th>状态</th><th>执行次数</th><th>操作</th></tr></thead><tbody>{tasks.data.map(item=><tr key={item.id} className={item.id===selectedId?'selected':''}><td><button className="analysis-row-title" onClick={()=>select(item.id)}><strong>{item.missionId}</strong><small>{item.id.slice(0,8)}</small></button></td><td>{item.paired?'RGB + Thermal':'单通道'}</td><td><time>{dateText(item.createdAt)}</time></td><td><Status tone={tone(item.state)}>{stateText[item.state]}</Status></td><td>{item.attempts} / 3</td><td><Button variant="ghost" onClick={()=>select(item.id)}>详情<ArrowRight /></Button>{active(item.state)&&item.state!=='cancel_requested'?<IconButton label="取消分析任务" disabled={busy} onClick={()=>void action(item.id,'cancel')}><X /></IconButton>:item.state==='failed'&&item.attempts<3?<IconButton label="重试失败任务" disabled={busy} onClick={()=>void action(item.id,'retry')}><RefreshCw /></IconButton>:null}</td></tr>)}</tbody></table></div>:<div className="analysis-empty"><ScanSearch /><h2>{tasks.isPending?'正在读取…':'暂无分析任务'}</h2><p>原图检测记录和视频留档任务会显示在这里。</p></div>}
    {selectedId?<section className="analysis-detail" aria-label="分析任务详情"><header><h2>分析详情</h2><IconButton label="收起分析详情" onClick={()=>select(null)}><X /></IconButton></header>
      {selected.isError?<p role="alert">{getApiErrorMessage(selected.error)}</p>:!selected.data?<p role="status">正在读取…</p>:<>
        <div className="analysis-detail-status"><Status tone={result?.outcome==='partial'?'warn':tone(selected.data.state)}>{result?.outcome==='partial'?'部分完成':stateText[selected.data.state]}</Status><span>{selected.data.id}</span>{selected.data.state==='cancel_requested'?<p>当前推理结束后确认取消，不会发布此次结果。</p>:null}</div>
        {selected.data.error&&!Object.keys(result?.failures??{}).length?<p className="analysis-alert" role="alert">{selected.data.error==='WORKER_RESTART_LIMIT'?'任务恢复次数达到上限，请检查服务日志。':'模型或输入暂不可用，请检查权重与原图后重试。'}</p>:null}
        {result?<><dl className="analysis-facts"><div><dt>{selected.data.attempts>1?'提交至本次启动':'排队耗时'}</dt><dd>{startWaitMs==null?'未记录':startWaitMs.toFixed(0)+' ms'}</dd></div><div><dt>处理耗时</dt><dd>{result.timing.processingMs.toFixed(0)} ms</dd></div><div><dt>关联状态</dt><dd>{timeConflict?'采集时间冲突，分别复核':result.fusion.state==='associated'?(result.fusion.matches.length?'已找到空间对应':'未找到可关联候选'):result.fusion.state==='held'?'质量门控暂停融合':result.fusion.state==='degraded'?'单通道降级':'单通道检测'}</dd></div><div><dt>空间匹配</dt><dd>{timeConflict?'暂停关联':result.fusion.matches.length+' 对'}</dd></div><div><dt>设备采集时间差</dt><dd>{result.fusion.captureSkewMs==null?'未校验':result.fusion.captureSkewMs.toFixed(1)+' ms'}</dd></div><div><dt>{result.registration?'配准残差（红外像素）':'声明的配准误差'}</dt><dd>{registrationResidual==null?'未记录':registrationResidual.toFixed(3)+' px'}</dd></div></dl>
          {result.fusion.reasons.length?<ul className="analysis-reasons">{result.fusion.reasons.map(reason=><li key={reason}>{reasons[reason]??readablePairReason(reason)}</li>)}</ul>:null}
          {Object.keys(result.failures).length?<section className="analysis-alert" role="alert" aria-label="检测失败原因"><strong>{selected.data.state==='succeeded'?'部分结果不可用':'未完成检测'}</strong><ul>{Object.entries(result.failures).map(([channel,code])=><li key={channel}>{channel==='task'?'任务':channel==='RGB'?'可见光':'热红外'}：{failureText[code]??'执行异常，请核查检测服务（'+code+'）'}</li>)}</ul></section>:null}
          {selected.data.paired?<PairedAnalysisResult key={selected.data.id+':'+selected.data.attempts} taskId={selected.data.id} missionId={selected.data.missionId} result={result} reviews={selected.data.reviews} onReconfigure={()=>void reconfigure()} busy={busy} />:<div className="analysis-output-grid">{observation?.imageData&&observation.prediction?<div className="analysis-result-image" style={{aspectRatio:observation.prediction.image.width/observation.prediction.image.height}}><img src={observation.imageData} alt="正式检测原始帧" /><svg viewBox={`0 0 ${observation.prediction.image.width} ${observation.prediction.image.height}`} aria-label="正式检测候选框">{observation.prediction.detections.map((item,index)=><rect key={index} x={item.box.x1} y={item.box.y1} width={item.box.x2-item.box.x1} height={item.box.y2-item.box.y1} />)}</svg></div>:null}<div>{Object.entries(result.predictions).map(([channel,prediction])=><section className="analysis-prediction" key={channel}><h3>{channel==='RGB'?'可见光':'热红外'} · {prediction.count} 个候选</h3><p>{prediction.modelId}</p>{prediction.detections.length?<ol>{prediction.detections.map((item,index)=><li key={index}><span>{index+1} · {item.className}</span><strong>{item.confidence.toFixed(3)}</strong></li>)}</ol>:<p>未检出超过阈值的候选，不代表无故障。</p>}</section>)}</div></div>}
          <details className="analysis-lineage"><summary>原图哈希与来源追溯</summary>{result.lineage.map(frame=><dl key={frame.frameId}><dt>{frame.modality} · {frame.width} × {frame.height}</dt><dd>{frame.sha256}</dd><dt>来源</dt><dd>{String(frame.metadata.source_name)}</dd><dt>时间来源</dt><dd>{frame.metadata.timestamp_kind==='device_capture'?'声明的设备采集时间':frame.metadata.timestamp_kind==='browser_sample'?'浏览器取帧时间':'采集时间未知'}{frame.metadata.timestamp_kind!=='unknown'&&typeof frame.metadata.captured_at==='string'?' · '+frame.metadata.captured_at:''}</dd>
            {frame.fileCaptureTime?<><dt>文件内相机时间</dt><dd>{frame.fileCaptureTime.localTime} {frame.fileCaptureTime.utcOffset??'时区未知'} · 时钟同步未独立校验</dd></>:null}</dl>)}</details><p className="analysis-boundary">{result.boundary}</p>
        </>:null}
        {selected.data.config?.followupOf?<Link to={'/command-center?'+new URLSearchParams({mission:selected.data.missionId,observation:selected.data.config.followupOf.observationId,candidate:String(selected.data.config.followupOf.detectionIndex)})}>返回补拍来源 · 候选 #{selected.data.config.followupOf.detectionIndex+1}</Link>:null}
        {selected.data.reviews?.some(r=>r.reviewSummary.dismissed||r.reviewSummary.recapture||r.reviewSummary.dispatched||r.reviewSummary.legacyFrameOrder)?<div className="analysis-reasons" aria-label="人工复核进度">{selected.data.reviews.map(r=><p key={r.observationId}><strong>{r.modality==='RGB'?'可见光':'热红外'}</strong> · {r.reviewSummary.legacyFrameOrder?'历史整帧工单':[
          [r.reviewSummary.pending,'待复核'],[r.reviewSummary.recapture,'待补拍'],[r.reviewSummary.dismissed,'已排除'],[r.reviewSummary.dispatched,'已派单']
        ].filter(([n])=>!!n).map(([n,label])=>label+' '+n).join(' · ')||'无候选'}</p>)}</div>:null}
        <footer className="analysis-detail-actions">{selected.data.state==='succeeded'?<><Button variant="primary" onClick={()=>void exportResult(true)} disabled={busy}><Download />下载现场证据包</Button><Button onClick={()=>void exportResult()} disabled={busy}>导出分析 JSON</Button></>:null}{selected.data.paired&&result?.reviewObservations?result.reviewObservations.filter(item=>item.count>0).map(item=><Link key={item.id} to={'/command-center?'+new URLSearchParams({mission:selected.data!.missionId,observation:item.id}).toString()}>{item.modality==='RGB'?'复核 RGB 候选':'复核热红外候选'}<ArrowRight /></Link>):observation?.workOrderId&&!observation.candidateOrders?.length?<Link to={'/work-orders?order='+observation.workOrderId}>查看已派工单<ArrowRight /></Link>:selected.data.observationId?<Link to={'/command-center?mission='+selected.data.missionId+'&observation='+selected.data.observationId}>人工复核与工单<ArrowRight /></Link>:null}</footer>
      </>}
    </section>:null}
  </div>;
}
