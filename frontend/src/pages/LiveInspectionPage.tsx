import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import type Hls from 'hls.js';
import { isAxiosError } from 'axios';
import { submitAnalysis } from '../lib/analysisTasks';
import { createRequestId } from '../lib/requestId';
import { ArrowRight, Camera, CheckCircle2, FileVideo, MapPinned, Maximize2, Pause, Play, Radio, Save, ScanLine, Unplug, Upload, Video } from 'lucide-react';
import { Button, Drawer, Field, IconButton, Status } from '../components/ui';
import { getApiErrorMessage } from '../lib/api';
import { analyzeFrame, closeMediaSession, openMediaSession, dispatchObservation, getLiveMissions, getObservation, getObservationPage, recordReview, decisionText,
  type CandidateDecision, type LiveModality, type LivePrediction, type Observation, type SourceKind } from '../lib/liveInspection';
import { getScene, type SiteItem } from '../lib/spatial';
import './live-inspection.css';

interface FrozenFrame {
  blob: Blob; image: string; prediction: LivePrediction; capturedAt: string; mediaTime: number;
  missionId: string; modality: LiveModality; sourceName: string; kind: SourceKind; confidence: number; roundTripMs: number;
}
const timeText = (seconds: number) => [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, Math.floor(seconds) % 60].map(value => String(value).padStart(2,'0')).join(':');
const newReview = () => {
  const deadline = new Date(Date.now() + 24 * 60 * 60 * 1000);
  const localDate = new Date(deadline.getTime() - deadline.getTimezoneOffset() * 60_000);
  return { reopen:false, action:'dispatch' as 'dispatch'|'dismissed'|'recapture', panel:undefined as {panelId:string;surveyRevision:number}|undefined, detection_index:0, location:'', review_note:'', owner:'', reviewer:'', priority:'中', due_at:localDate.toISOString().slice(0,16) };
};

function candidateState(item:Observation,index:number):CandidateDecision {
  if(item.candidateOrders?.some(link=>link.detectionIndex===index))return 'dispatched';
  return item.candidateReviews?.find(entry=>entry.detectionIndex===index)?.decision??'pending';
}
function recordLabel(item:Observation) {
  const r=item.reviewSummary;
  if(item.workOrderId&&!item.candidateOrders?.length)return '历史整帧工单';
  if(!item.count)return '无候选';
  if(!r)return item.workOrderId?'已有工单':'待复核';
  return [[r.pending,'待复核'],[r.recapture,'待补拍'],[r.dismissed,'已排除'],[r.dispatched,'已派单']]
    .filter(([count])=>!!count).map(([count,label])=>label+' '+count).join(' · ');
}

function PanelPicker({panels,revision,value,onChange}:{panels:SiteItem[];revision:number;value:string;onChange:(item?:SiteItem)=>void}) {
  const [search,setSearch]=useState('');
  const matches=useMemo(()=>{
    const terms=search.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
    return panels.filter(p=>terms.every(term=>[p.id,p.row,p.position].join(' ').toLocaleLowerCase().includes(term)));
  },[panels,search]);
  const visible=matches.slice(0,50);
  const pinned=panels.find(p=>p.id===value);
  if(pinned&&!visible.some(p=>p.id===value))visible.unshift(pinned);
  return <div>
    {panels.length>50?<Field label="查找实测组件"><input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="组件编号、排号或位置"/>
      <small>{matches.length} 个匹配{matches.length>50?' · 显示前 50 个，可继续输入缩小范围':''}</small></Field>:null}
    <Field label={'实测组件 · 底图 v'+revision+'（须人工核实）'}><select aria-label="实测组件" value={value} onChange={e=>onChange(panels.find(p=>p.id===e.target.value))}>
      <option value="">手动填写位置</option>{visible.map(p=><option key={p.id} value={p.id}>{p.id} · {p.row} 排 {p.position} 位</option>)}
    </select></Field>
  </div>;
}

function CandidateCrop({image,prediction,index}:{image:string;prediction:LivePrediction;index:number}) {
  const box=prediction.detections[index]?.box;
  if(!box)return null;
  const {width,height}=prediction.image;
  const padding=Math.max(8, .4*Math.max(box.x2-box.x1,box.y2-box.y1));
  const x=Math.max(0,box.x1-padding),y=Math.max(0,box.y1-padding);
  const w=Math.min(width,box.x2+padding)-x,h=Math.min(height,box.y2+padding)-y;
  if(!(w>0&&h>0))return null;
  return <details className="live-crop"><summary>放大查看候选 #{index+1}</summary>
    <svg role="img" aria-label={'原图局部与候选框 '+(index+1)} viewBox={[x,y,w,h].join(' ')}><image href={image} width={width} height={height}/>
      <rect x={box.x1} y={box.y1} width={box.x2-box.x1} height={box.y2-box.y1} fill="none" stroke="#ffd054" strokeWidth="2" vectorEffect="non-scaling-stroke"/></svg>
  </details>;
}

function FrameView({ image, prediction, selectedIndex }: { image: string; prediction: LivePrediction; selectedIndex?:number }) {
  return <div className="live-frozen-image" style={{ aspectRatio: prediction.image.width / prediction.image.height }}>
    <img src={image} alt="模型分析所对应的冻结帧" />
    <svg viewBox={`0 0 ${prediction.image.width} ${prediction.image.height}`} aria-label="冻结帧检测框" style={{fontSize:Math.max(18,prediction.image.width/28)}}>
      {prediction.detections.map((item, index) => <g key={index} className={selectedIndex===undefined?undefined:index===selectedIndex?'chosen-box':'other-box'}><rect x={item.box.x1} y={item.box.y1} width={item.box.x2-item.box.x1} height={item.box.y2-item.box.y1} /><text textAnchor={item.box.x1>prediction.image.width/2?'end':'start'} x={item.box.x1>prediction.image.width/2?Math.min(prediction.image.width-8,item.box.x2):Math.max(8,item.box.x1)} y={Math.max(prediction.image.width/28+4,item.box.y1-6)}>{index + 1} · {item.confidence.toFixed(2)}</text></g>)}
    </svg>
  </div>;
}

export default function LiveInspectionPage({ activeSite }: { activeSite: string }) {
  const navigate = useNavigate();
  const [params,setParams] = useSearchParams();
  const cache = useQueryClient();
  const missions = useQuery({ queryKey: ['live-missions'], queryFn: getLiveMissions });
  const missionId = params.get('mission') || missions.data?.find(item => item.site === activeSite)?.id || missions.data?.[0]?.id || '';
  const mission = missions.data?.find(item => item.id === missionId);
  const [recaptureOnly,setRecaptureOnly]=useState(false);
  const observations=useInfiniteQuery({queryKey:['live-observations',missionId,recaptureOnly], initialPageParam:null as string|null,
    queryFn:({pageParam})=>getObservationPage(missionId,pageParam,recaptureOnly), getNextPageParam:last=>last.nextCursor, enabled:!!missionId});
  const records=observations.data?.pages.flatMap(page=>page.items)??[];
  const videoRef = useRef<HTMLVideoElement>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const epoch = useRef(0);
  const request = useRef<AbortController | null>(null);
  const analyzing = useRef(false);
  const nextSampleAt = useRef(0);
  const submissionKey = useRef(createRequestId());
  const [skipped,setSkipped] = useState(0);
  const [source, setSource] = useState<{ url: string; name: string; kind: SourceKind; air3?: boolean } | null>(null);
  const [connecting,setConnecting] = useState(false);
  const [sourceOpen,setSourceOpen] = useState(false);
  const [url,setUrl] = useState('');
  const [modality,setModality] = useState<LiveModality>('RGB');
  const [intervalSeconds,setIntervalSeconds] = useState(10);
  const [confidence,setConfidence] = useState(.4);
  const [mediaState,setMediaState] = useState<'disconnected'|'loading'|'playing'|'paused'|'buffering'|'error'>('disconnected');
  const [running,setRunning] = useState(false);
  const [busy,setBusy] = useState(false);
  const [saving,setSaving] = useState(false);
  const [error,setError] = useState('');
  const [frame,setFrame] = useState<FrozenFrame | null>(null);
  const [selected,setSelected] = useState<Observation | null>(null);
  const [reviewOpen,setReviewOpen] = useState(false);
  const [reviewError,setReviewError] = useState('');
  const [draft,setDraft] = useState(newReview);
  const scene=useQuery({queryKey:['site-scene',selected?.missionId,undefined],queryFn:()=>getScene(selected!.missionId),enabled:reviewOpen&&!!selected});
  const assets=useMemo(()=>scene.data?.metadata?.kind==='survey'?scene.data.items.filter(p=>p.kind==='panel'):[],[scene.data]);
  const drafts = useRef(new Map<number,ReturnType<typeof newReview>>());
  const openSequence = useRef(0);
  const selectedOrder = selected?.candidateOrders?.length
    ? selected.candidateOrders.find(link=>link.detectionIndex===draft.detection_index)?.workOrderId
    : selected?.workOrderId;
  const verdict=selected?.candidateReviews?.find(entry=>entry.detectionIndex===draft.detection_index);
  const closedDecision=verdict?.decision==='dismissed'||verdict?.decision==='recapture';
  function switchCandidate(index:number) {
    drafts.current.set(draft.detection_index,draft);
    setDraft(drafts.current.get(index)??{...newReview(),detection_index:index});
    setReviewError('');
  }
  function mayLeaveReview() {
    if(saving)return false;
    const filled=[draft,...drafts.current.values()].some(item=>item.review_note||item.location||item.owner||item.reviewer);
    return !filled||window.confirm('关闭后会放弃本次未提交的复核内容，是否继续？');
  }
  function closeReview() {
    if(mayLeaveReview())setReviewOpen(false);
  }
  const [now,setNow] = useState(Date.now());
  const stateLabels = { disconnected:'未接入视频', loading:'连接中', playing:'视频播放中', paused:'画面已暂停', buffering:'视频缓冲中', error:'视频不可用' };

  useEffect(() => { const timer=window.setInterval(()=>setNow(Date.now()),1000); return ()=>window.clearInterval(timer); },[]);
  useEffect(() => {
    epoch.current += 1; request.current?.abort(); setRunning(false); setFrame(null); setError(''); setSkipped(0); nextSampleAt.current=0;
  },[missionId,modality,source]);
  useEffect(() => {
    const video = videoRef.current;
    if (!source || !video) { setMediaState('disconnected'); return; }
    let hls: Hls | undefined;
    let disposed = false;
    setMediaState('loading');
    video.crossOrigin = 'anonymous';
    if (source.kind === 'hls') {
      void import('hls.js').then(({default:Player}) => {
        if (disposed) return;
        // Prefer MSE for consistent canvas sampling; use native HLS on Safari-only devices.
        if (!Player.isSupported()) {
          if (video.canPlayType('application/vnd.apple.mpegurl')) { video.src = source.url; return; }
          setMediaState('error'); setError('当前浏览器不支持 HLS，请更换浏览器或上传录像。'); return;
        }
        hls = new Player({ lowLatencyMode:true, maxBufferLength:10 });
        hls.on(Player.Events.ERROR, (_,data) => { if (data.fatal) { setMediaState('error'); setRunning(false); setError('视频连接失败，请检查推流状态、跨域设置和地址后重新连接。'); hls?.destroy(); } });
        hls.loadSource(source.url); hls.attachMedia(video);
      }).catch(()=>{if(!disposed){setMediaState('error');setError('HLS 播放模块加载失败，请刷新后重试。');}});
    } else video.src = source.url;
    return () => { disposed = true; hls?.destroy(); video.pause(); video.removeAttribute('src'); video.load(); if (source.kind==='recording') URL.revokeObjectURL(source.url); };
  },[source]);
  useEffect(() => () => { epoch.current += 1; request.current?.abort(); },[]);
  useEffect(() => {
    if (!source?.air3) return;
    let disposed = false;
    const timer = window.setInterval(() => {
      void openMediaSession().catch(caught => {
        if (disposed) return;
        epoch.current += 1; request.current?.abort(); setRunning(false); videoRef.current?.pause();
        setMediaState('error'); setError(getApiErrorMessage(caught,'观看授权已失效，请重新登录并连接 Air 3S。'));
      });
    }, 120_000);
    return () => { disposed = true; window.clearInterval(timer); };
  },[source]);
  useEffect(() => {
    const suspend = () => { if (document.hidden) setRunning(false); };
    document.addEventListener('visibilitychange',suspend);
    return ()=>document.removeEventListener('visibilitychange',suspend);
  },[]);

  const sample = async () => {
    const video=videoRef.current;
    if (!video || !source || !mission || video.readyState<2) return;
    if (analyzing.current || Date.now()<nextSampleAt.current) { setSkipped(value=>value+1); return; }
    const currentEpoch=epoch.current;
    const currentSource=source;
    analyzing.current=true; setBusy(true); setError('');
    const controller=new AbortController(); request.current=controller;
    try {
      const canvas=document.createElement('canvas');
      if (video.videoWidth*video.videoHeight>16_000_000) throw new Error('视频帧超过 1600 万像素，请更换较低分辨率的视频源。');
      canvas.width=video.videoWidth; canvas.height=video.videoHeight;
      const context=canvas.getContext('2d'); if (!context) throw new Error('无法采样');
      context.drawImage(video,0,0,canvas.width,canvas.height);
      const capturedAt=new Date().toISOString(), mediaTime=video.currentTime;
      const blob=await new Promise<Blob>((resolve,reject)=>{try {canvas.toBlob(value=>value?resolve(value):reject(new Error('无法读取视频帧')), 'image/jpeg',.9);} catch(caught){reject(caught);}});
      const preview=document.createElement('canvas'), scale=Math.min(1,1280/canvas.width);
      preview.width=Math.round(canvas.width*scale); preview.height=Math.round(canvas.height*scale);
      preview.getContext('2d')?.drawImage(canvas,0,0,preview.width,preview.height);
      const image=preview.toDataURL('image/jpeg',.9);
      const previewBlob=await new Promise<Blob>((resolve,reject)=>preview.toBlob(value=>value?resolve(value):reject(new Error('无法读取预览帧')),'image/jpeg',.9));
      const requestStart=performance.now();
      const prediction=await analyzeFrame(previewBlob,modality,confidence,controller.signal);
      if (currentEpoch===epoch.current) {
        submissionKey.current=createRequestId();
        setFrame({blob,image,prediction,capturedAt,mediaTime,missionId,modality,sourceName:currentSource.name,kind:currentSource.kind,confidence,roundTripMs:performance.now()-requestStart});
      }
    } catch(caught) {
      if (!controller.signal.aborted && currentEpoch===epoch.current) {
        if (isAxiosError(caught) && caught.response?.status===429) {
          nextSampleAt.current=Date.now()+5000; setSkipped(value=>value+1); return;
        }
        setRunning(false);
        setError(caught instanceof DOMException && caught.name==='SecurityError' ? '视频服务器未允许跨域采样。可播放不代表可分析，请配置 CORS 或先上传录像。' : getApiErrorMessage(caught,'分析失败，请检查视频帧与模型服务后重试。'));
      }
    } finally { analyzing.current=false; setBusy(false); }
  };
  useEffect(() => {
    if (!running) return;
    const timer=window.setInterval(()=>{const video=videoRef.current; if (video && !video.paused && !video.ended && video.readyState>=2) void sample();},intervalSeconds*1000);
    return ()=>window.clearInterval(timer);
  },[running,intervalSeconds,missionId,source,modality,confidence]);

  const connect = (event: FormEvent) => {
    event.preventDefault();
    try {
      const parsed=new URL(url);
      if (!['http:','https:'].includes(parsed.protocol) || parsed.username || parsed.password || !parsed.pathname.endsWith('.m3u8')) throw new Error();
      if (window.location.protocol==='https:' && parsed.protocol!=='https:') throw new Error();
      setSource({url:parsed.toString(),name:'HLS 视频源',kind:'hls'}); setSourceOpen(false);
    } catch {setError('请输入无内嵌账号密码的 HLS .m3u8 地址。HTTPS 页面须使用 HTTPS 视频源。RTMP/RTSP 请先由媒体服务转换。');}
  };
  const connectAir3 = async () => {
    if (connecting || saving) return;
    setConnecting(true); setError('');
    try {
      const session = await openMediaSession();
      setModality('RGB');
      setSource({url:new URL(session.playbackUrl,window.location.origin).toString(),name:session.aircraft+' 登记视频通道 · 无飞行遥测',kind:'hls',air3:true});
      setSourceOpen(false);
    } catch(caught) { setError(getApiErrorMessage(caught,'Air 3S 未连接，请检查媒体网关配置。')); }
    finally { setConnecting(false); }
  };
  const keepFrame = async () => {
    if (!frame || saving || busy) return;
    setRunning(false); videoRef.current?.pause(); setSaving(true); setError('');
    try {
      const task=await submitAnalysis({image:frame.blob,missionId:frame.missionId,modality:frame.modality,confidence:frame.confidence,key:submissionKey.current,
        metadata:{source_kind:frame.kind,source_name:frame.sourceName,timestamp_kind:'browser_sample',captured_at:frame.capturedAt,media_time:frame.mediaTime}});
      navigate('/analysis?task='+task.id);
    } catch(caught){setError(getApiErrorMessage(caught,'检测任务未提交，请重试。'));}
    finally{setSaving(false);}
  };
  const openObservation = async (id:string, requestedIndex?:number) => {
    const sequence=++openSequence.current;
    setRunning(false); setSaving(true); setError('');
    try {
      const item=await getObservation(id);
      if(sequence!==openSequence.current)return;
      const firstOpen=item.prediction?.detections.findIndex((_,index)=>candidateState(item,index)===(recaptureOnly?'recapture':'pending'))??0;
      const index=requestedIndex!=null&&Number.isInteger(requestedIndex)&&requestedIndex>=0&&requestedIndex<item.count?requestedIndex:Math.max(0,firstOpen);
      drafts.current.clear();setSelected(item);setDraft({...newReview(),detection_index:index});setReviewError('');setReviewOpen(true);
    } catch(caught){if(sequence===openSequence.current)setError(getApiErrorMessage(caught));}
    finally{if(sequence===openSequence.current)setSaving(false);}
  };
  useEffect(() => {
    const observationId = params.get('observation');
    if (observationId) void openObservation(observationId,params.has('candidate')?Number(params.get('candidate')):undefined);
    return ()=>{openSequence.current++;};
  },[params.get('observation'),params.get('candidate')]);
  const submitReview = async (event:FormEvent) => {
    event.preventDefault();
    if (!selected || saving || (closedDecision&&!draft.reopen)) return;
    setSaving(true); setReviewError('');
    const index=draft.detection_index, revision=verdict?.revision??0;
    try {
      if (!closedDecision && draft.action==='dispatch') {
        const {action, reopen, ...fields}=draft;
        const result=await dispatchObservation(selected.id,{...fields,review_revision:revision,due_at:new Date(draft.due_at).toISOString()});
        void cache.invalidateQueries({queryKey:['workflow-orders']});
        void cache.invalidateQueries({predicate:query=>String(query.queryKey[0]).startsWith('workspace')});
        navigate('/work-orders?order='+result.id);
      } else {
        const decision=closedDecision?'pending':draft.action;
        if(decision==='dispatch')return;
        const snapshot=await recordReview(selected.id,index,decision,draft.review_note.trim(),revision);
        setSelected({...selected,...snapshot});
        drafts.current.delete(index);
        setDraft({...newReview(),detection_index:index});
      }
      void cache.invalidateQueries({queryKey:['live-observations',selected.missionId]});
      void cache.invalidateQueries({queryKey:['analysis-task',selected.prediction?.analysisTaskId]});
    } catch(caught){
      setReviewError(getApiErrorMessage(caught,'保存失败，已保留本次填写的内容。'));
      if(isAxiosError(caught)&&caught.response?.status===409){
        try {setSelected(await getObservation(selected.id));setDraft(current=>({...current,reopen:false}));} catch { /* Keep the draft available for retry. */ }
      }
    } finally {setSaving(false);}
  };
  const disconnect = () => {setRunning(false); request.current?.abort(); if(source?.air3) void closeMediaSession().catch(()=>{}); setSource(null);};
  const loadTestClip = () => {setModality('THERMAL'); setSource({ url:'/media/dataset-still-test.mp4', name:'数据集静帧循环测试 · 非飞行录像', kind:'recording' });};
  const freshSeconds=frame?Math.max(0,Math.floor((now-new Date(frame.capturedAt).getTime())/1000)):null;
  const buffered=videoRef.current?.buffered;
  const bufferLag=source?.kind==='hls' && buffered?.length ? Math.max(0,buffered.end(buffered.length-1)-(videoRef.current?.currentTime??0)) : null;

  return <div className="page live-inspection">
    <header className="live-heading"><div><h1>视频巡检指挥台</h1><p>{mission?mission.site+' · 任务登记设备：'+mission.aircraft:'等待选择任务'}</p></div><div><Button onClick={()=>navigate('/command-center?mode=map')}><MapPinned />演示态势图</Button><Button onClick={()=>setSourceOpen(true)} disabled={saving}><Radio />接入视频</Button><IconButton label="全屏视频巡检" onClick={()=>{void document.querySelector('.live-inspection')?.requestFullscreen().catch(()=>setError('全屏未打开，请检查浏览器权限。'));}}><Maximize2 /></IconButton></div></header>
    <div className="live-context"><label>巡检任务<select aria-label="巡检任务" disabled={busy||saving} value={missionId} onChange={event=>{const next=new URLSearchParams(params);next.set('mission',event.target.value);setParams(next);}}>{missions.data?.map(item=><option key={item.id} value={item.id}>{item.id} · {item.name}</option>)}</select></label><label>视频通道<select aria-label="视频通道" disabled={busy||saving||source?.air3} value={modality} onChange={event=>setModality(event.target.value as LiveModality)}><option value="THERMAL">热红外</option><option value="RGB">可见光 RGB</option></select></label><Status tone={mediaState==='playing'?'good':mediaState==='error'?'danger':'neutral'}>{stateLabels[mediaState]}</Status><span>{source?.air3?'Air 3 登记通道 · 无飞行遥测，设备身份未独立校验':source?.kind==='recording'?'本地录像回放，不是无人机直播':source?'HLS 接入，设备身份尚未校验':'无人机尚未连接'}</span></div>
    {error || missions.isError ? <div className="live-error" role="alert">{error || getApiErrorMessage(missions.error,'任务服务不可达，请刷新。')}</div>:null}
    <div className="live-workspace">
      <section className="live-monitor"><div className="live-player">
        <video ref={videoRef} controls onLoadedData={() => setMediaState(videoRef.current?.paused ? "paused" : "playing")} playsInline muted crossOrigin="anonymous" onPlaying={()=>setMediaState('playing')} onPause={()=>setMediaState('paused')} onWaiting={()=>setMediaState('buffering')} onEnded={()=>{setRunning(false);setMediaState('paused');}} onError={()=>{if(source){setMediaState('error');setRunning(false);setError('视频无法播放，请检查格式、跨域设置或更换录像。');}}} />
        {!source?<div className="live-no-source"><Video /><h2>等待视频接入</h2><p>大疆推流接入后显示现场画面。当前未连接设备。</p><div><Button variant="primary" onClick={()=>setSourceOpen(true)}><Radio />接入视频</Button><Button onClick={()=>uploadRef.current?.click()}><Upload />打开巡检录像</Button><Button onClick={loadTestClip}><FileVideo />数据集测试片段</Button></div></div>:<div className="live-source-label"><span>{modality==='THERMAL'?'THERMAL':'RGB'}</span><span>{source.name}</span></div>}
      </div><input ref={uploadRef} className="sr-only" type="file" accept="video/mp4,video/webm,video/quicktime" aria-label="选择巡检录像" onChange={event=>{const file=event.target.files?.[0]; if(file){if(file.size>500*1024*1024){setError('录像不能超过 500 MB，请先截取巡检片段。');}else setSource({url:URL.createObjectURL(file),name:file.name.slice(0,120),kind:'recording'});}event.target.value='';}} />
      <div className="live-monitor-toolbar"><IconButton label={mediaState === "playing" ? "暂停视频" : "播放视频"} disabled={!source || saving || mediaState === "error" || mediaState === "loading"} onClick={() => { const video = videoRef.current; if (video?.paused) void video.play().catch(() => setError("视频未能播放，请点击播放器重试。")); else video?.pause(); }}>{mediaState === "playing" ? <Pause /> : <Play />}</IconButton><Button disabled={!source||busy||saving||!mission||!['playing','paused'].includes(mediaState)} onClick={()=>{setRunning(false);videoRef.current?.pause();void sample();}} loading={busy}><Camera />分析当前帧</Button><Button disabled={!source||saving||mediaState!=='playing'} variant={running?'secondary':'primary'} onClick={()=>setRunning(value=>!value)}>{running?<Pause />:<Play />}{running?'停止连续分析':'连续分析'}</Button><IconButton label="断开视频" disabled={!source||saving} onClick={disconnect}><Unplug /></IconButton><span role="status">{busy?'模型分析中':running?'连续采样中':'按需采样'}</span></div>
      <div className="live-analysis-settings"><label>采样间隔<select aria-label="采样间隔" value={intervalSeconds} onChange={event=>setIntervalSeconds(Number(event.target.value))}><option value="5">5 秒</option><option value="10">10 秒</option><option value="30">30 秒</option></select></label><label>候选阈值<input aria-label="候选阈值" type="range" min=".1" max=".9" step=".05" value={confidence} onChange={event=>setConfidence(Number(event.target.value))} /><output>{confidence.toFixed(2)}</output></label></div>
      <p className="live-boundary">预览采样 320 px · 已跳过 {skipped} 次忙碌采样。{bufferLag!==null?'播放距缓存末端 '+bufferLag.toFixed(1)+' 秒 · ':''}设备采集时间与单程传输延迟未校验；普通视频不提供辐射测温或地理定位。</p>
      </section>
      <aside className="live-analysis"><header><h2>当前帧分析</h2><Status tone={frame?.prediction.count?'warn':'neutral'}>{frame?frame.prediction.count+' 个候选':'尚未分析'}</Status></header>
        {frame?<><FrameView image={frame.image} prediction={frame.prediction}/><dl><div><dt>视频时刻</dt><dd>{timeText(frame.mediaTime)}</dd></div><div><dt>浏览器采样时间</dt><dd>{new Date(frame.capturedAt).toLocaleTimeString('zh-CN')}</dd></div><div><dt>服务推理耗时</dt><dd>{frame.prediction.elapsedMs.toFixed(0)} ms</dd></div><div><dt>请求往返耗时</dt><dd>{frame.roundTripMs.toFixed(0)} ms</dd></div><div><dt>采样距今</dt><dd>{freshSeconds} 秒</dd></div><div><dt>检测配置</dt><dd>快速预览 · 320 px</dd></div></dl><p className="live-model">{frame.prediction.modelId}</p>{frame.prediction.count?<ol className="live-detections">{frame.prediction.detections.map((item,index)=><li key={index}><span>{index+1} · {item.className}</span><strong>{item.confidence.toFixed(2)}</strong></li>)}</ol>:<p>该帧未检出超过阈值的候选，不代表设备无故障。</p>}<Button variant="primary" onClick={()=>void keepFrame()} disabled={busy||saving} loading={saving}><Save />原始帧送高精度检测</Button></>:<div className="live-analysis-empty"><ScanLine /><p>等待视频帧分析</p><span>只在对应冻结帧上显示检测框。</span></div>}
      </aside>
    </div>
    <section className="live-records"><header><h2>任务留档证据</h2><label><input type="checkbox" checked={recaptureOnly} onChange={e=>setRecaptureOnly(e.target.checked)}/>只看待补拍</label><span>已显示 {records.length} 条</span></header>
      {records.length?<div className="live-record-list">{records.map(item=><button key={item.id} disabled={saving} onClick={()=>void openObservation(item.id)}>
        <FileVideo /><div><strong>{item.sourceName}</strong><span>{item.sourceKind==='upload'?'上传原图':timeText(item.mediaTime)} · {item.modality} · {item.count} 个候选</span></div>
        <Status tone={item.reviewSummary?.pending?'warn':'neutral'}>{recordLabel(item)}</Status><ArrowRight /></button>)}</div>
        :!observations.isError?<p>{observations.isPending?'正在读取…':recaptureOnly?'当前任务没有待补拍的候选。':'暂无留档帧。'}</p>:null}
      {observations.isError?<p role="alert">留档记录读取失败。<Button onClick={()=>void (observations.isFetchNextPageError?observations.fetchNextPage():observations.refetch())}>重试</Button></p>:null}
      {observations.hasNextPage&&!observations.isFetchNextPageError?<Button loading={observations.isFetchingNextPage} onClick={()=>void observations.fetchNextPage()}>读取更早记录</Button>:null}
    </section>
    <Drawer open={sourceOpen} title="视频接入" onClose={()=>{if(!connecting)setSourceOpen(false);}}>
      <section className="live-air3-connect"><h2>DJI Air 3S</h2><p>通过已部署的 SRS 网关观看 DJI Fly 推流。仅可见光 RGB，不提供热成像、测温或飞行控制。</p><Button variant="primary" loading={connecting} disabled={saving} onClick={()=>void connectAir3()}><Radio />连接 Air 3S</Button></section>
      <form className="form-stack workflow-create" onSubmit={connect}><Field label="其他 HLS 播放地址"><input aria-label="HLS 播放地址" required type="url" value={url} onChange={event=>setUrl(event.target.value)} placeholder="https://media.example.com/inspection/index.m3u8" /></Field><p>此处填写播放地址，不是 RTMP 推流地址。第三方服务须允许跨域取帧，请勿填写推流密钥或内嵌账号密码。</p>{error?<p role="alert" className="live-error">{error}</p>:null}<Button type="submit" disabled={connecting}><Radio />连接其他视频源</Button><Button type="button" disabled={connecting} onClick={()=>{setSourceOpen(false);uploadRef.current?.click();}}><Upload />打开本地录像</Button></form>
    </Drawer>
    <Drawer open={reviewOpen} title="证据复核与派单" width="wide" onClose={closeReview}>
      {selected ? <p className="live-model">所属任务：{selected.missionId}</p> : null}
      {selected?.prediction&&selected.imageData?<div className="live-review">
        <FrameView image={selected.imageData} prediction={selected.prediction} selectedIndex={draft.detection_index}/>
        <p>{selected.sourceName} · {selected.modality} · {selected.sourceKind==='upload'?'上传原图':timeText(selected.mediaTime)}</p>
        <p>{selected.capturedAt&&selected.timestampKind&&selected.timestampKind!=='unknown'
          ?(selected.timestampKind==='browser_sample'?'浏览器采样时间':'声明的设备采集时间')+' · '+new Date(selected.capturedAt).toLocaleString('zh-CN')
          :'采集时间未知'} · 留档于 {new Date(selected.createdAt).toLocaleString('zh-CN')}</p>
        {selected.count>0&&(!selected.workOrderId||!!selected.candidateOrders?.length)?<Field label="复核候选框">
          <select aria-label="候选框" value={draft.detection_index} disabled={saving} onChange={event=>switchCandidate(Number(event.target.value))}>
            {selected.prediction.detections.map((item,index)=><option key={index} value={index}>#{index+1} · {item.className} · {item.confidence.toFixed(2)} · {decisionText[candidateState(selected,index)]}</option>)}
          </select></Field>:null}
        {selected.count>0?<CandidateCrop image={selected.imageData} prediction={selected.prediction} index={draft.detection_index}/>:null}
        {selected.prediction.analysisTaskId?<Button onClick={()=>{if(mayLeaveReview())navigate('/analysis?'+new URLSearchParams({task:selected.prediction!.analysisTaskId!,mission:selected.missionId}));}} disabled={saving}>查看原始分析与配准依据</Button>:null}
        {selectedOrder?<Button variant="primary" onClick={()=>{if(mayLeaveReview())navigate('/work-orders?order='+selectedOrder);}}><CheckCircle2 />{selected.candidateOrders?.length?'查看此候选工单':'查看历史整帧工单'}</Button>
          :selected.count?<form className="form-stack workflow-create" onSubmit={submitReview}>
            <fieldset disabled={saving} className="live-review-fields">
            {closedDecision&&verdict?<div role="status"><strong>{decisionText[verdict.decision]}</strong><p>{verdict.note}</p><small>{verdict.actorName} · {new Date(verdict.at).toLocaleString('zh-CN')}</small></div>
              :<Field label="复核处置"><select aria-label="复核处置" value={draft.action} onChange={e=>setDraft({...draft,action:e.target.value as typeof draft.action})}>
                <option value="dispatch">派发现场工单</option><option value="dismissed">排除误报</option><option value="recapture">需要补拍</option></select></Field>}
            {(!closedDecision && draft.action==='dispatch')?<>{assets.length>0&&<PanelPicker key={selected.id+':'+draft.detection_index} panels={assets} revision={scene.data!.surveyRevision} value={draft.panel?.panelId??''} onChange={asset=>setDraft({...draft,panel:asset?{panelId:asset.id,surveyRevision:scene.data!.surveyRevision}:undefined,location:asset?(asset.row+' 排 / '+asset.position+' 位 / '+asset.id).slice(0,120):''})}/>}<Field label="人工核实的现场位置"><input aria-label="人工核实的现场位置" required readOnly={!!draft.panel} minLength={3} maxLength={120} value={draft.location} onChange={event=>setDraft({...draft,location:event.target.value})} placeholder="场站 / 方阵 / 组件编号" /></Field><div className="live-review-grid"><Field label="执行负责人"><input required minLength={2} maxLength={80} value={draft.owner} onChange={event=>setDraft({...draft,owner:event.target.value})} /></Field><Field label="验收负责人"><input required minLength={2} maxLength={80} value={draft.reviewer} onChange={event=>setDraft({...draft,reviewer:event.target.value})} /></Field><Field label="要求完成"><input required type="datetime-local" value={draft.due_at} onChange={event=>setDraft({...draft,due_at:event.target.value})} /></Field><Field label="优先级"><select value={draft.priority} onChange={event=>setDraft({...draft,priority:event.target.value})}>{['紧急','高','中','低'].map(value=><option key={value}>{value}</option>)}</select></Field></div></>:null}
            {closedDecision&&!draft.reopen?<div className="live-review-grid">
              {verdict?.decision==='recapture'?<Button variant="primary" onClick={()=>{if(mayLeaveReview())navigate('/analysis?'+new URLSearchParams({
                submit:'1',mission:selected.missionId,followObservation:selected.id,followCandidate:String(draft.detection_index),followRevision:String(verdict.revision)}));}}>提交补拍原图</Button>:null}
              <Button onClick={()=>setDraft({...draft,review_note:'',reopen:true})}>重新复核…</Button></div>:<>
            <Field label={closedDecision?'重新复核的原因':'人工复核说明'}><textarea aria-label={closedDecision?'重新复核的原因':'人工复核说明'} required minLength={5} maxLength={2000} value={draft.review_note} onChange={event=>setDraft({...draft,review_note:event.target.value})}
              placeholder={closedDecision?'填写改判依据':draft.action==='recapture'?'说明缺少哪个角度、通道或组件标识':draft.action==='dismissed'?'填写排除依据，如反光位置与组件边缘一致':'填写候选位置和现场核实依据'}/></Field>
            <Button variant="primary" type="submit" loading={saving} disabled={draft.review_note.trim().length<5||(!closedDecision&&draft.action==='dispatch'&&draft.owner.trim()===draft.reviewer.trim())}>
              {closedDecision?'重新打开复核':draft.action==='dispatch'?'确认复核并派单':draft.action==='recapture'?'保存补拍要求':'确认排除误报'}</Button></>}
            </fieldset></form>:<p>此帧没有模型候选。</p>}
        {selected.followups?.filter(link=>link.detectionIndex===draft.detection_index).map(link=><Button key={link.taskId} disabled={saving} onClick={()=>{if(mayLeaveReview())navigate('/analysis?'+new URLSearchParams({mission:selected.missionId,task:link.taskId}));}}>
          查看补拍任务 · 第 {link.revision} 版 · {{queued:'排队中',running:'检测中',succeeded:'已完成',failed:'失败',cancelled:'已取消',cancel_requested:'正在取消'}[link.state]}</Button>)}
        {reviewError?<p className="live-error" role="alert">{reviewError}</p>:null}
        {selected.reviewHistory?.some(entry=>entry.detectionIndex===draft.detection_index)?<details><summary>此候选的处置记录</summary><ol>
          {selected.reviewHistory.filter(entry=>entry.detectionIndex===draft.detection_index).map(entry=><li key={entry.revision}><strong>{decisionText[entry.decision]}</strong> · {entry.actorName} · {new Date(entry.at).toLocaleString('zh-CN')}<p>{entry.note}</p></li>)}</ol></details>:null}
      </div>:null}
    </Drawer>
  </div>;
}
