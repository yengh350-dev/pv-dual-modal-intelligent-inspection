import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { RefreshCw } from 'lucide-react';
import { Button, Status } from '../ui';
import { getApiErrorMessage } from '../../lib/api';
import { getAnalysisFrame, hasTimeConflict, getAnalysisFusionImage, releaseURLs, type AnalysisTask, type FusionRegion } from '../../lib/analysisTasks';
import { decisionText, type LiveModality } from '../../lib/liveInspection';

type Result = NonNullable<AnalysisTask['result']>;
type Selection = {rgbIndex:number|null;thermalIndex:number|null};
const channels:LiveModality[]=['RGB','THERMAL'];
const label={RGB:'可见光 RGB',THERMAL:'热红外 Thermal'};
const stateText={accepted:'配准已通过',needs_review:'配准待复核',rejected:'配准未通过'};
const reasonText:Record<string,string>={
  CAPTURE_CLOCK_UNVERIFIED:'采集时间未校验；空间关联不证明同步采集。', CAPTURE_SKEW_EXCEEDED:'两张图的采集时间差超出允许范围。',
  REGISTRATION_UNVERIFIED:'缺少经过验证的配准记录。',REGISTRATION_ERROR_EXCEEDED:'配准误差超出允许范围。',
  INSUFFICIENT_FEATURES:'可匹配特征不足，可改用手动对应点。',INSUFFICIENT_MATCHES:'可靠匹配点不足，可改用手动对应点。',
  INSUFFICIENT_INLIERS:'有效匹配点不足，请检查两张图是否来自同一场景。',
  LOW_OVERLAP:'两张图的有效重叠区域不足。',MAPPING_DEGENERATE:'坐标映射退化，请选择分散且不共线的对应点。',
  REGISTRATION_FAILED:'配准未完成，请核对同场景原图或设置对应点。',
  REGISTRATION_POLICY_CHANGED:'配准验收规则已变更，请用原图重新提交以验证配准。',
  REGISTRATION_MODEL_CHANGED:'配准模型与留档版本不一致，请用原图重新提交以验证配准。',
  INSUFFICIENT_GEOMETRY_SUPPORT:'可靠匹配点不足，请在共同可见的组件区域设置对应点。',
  INSUFFICIENT_IMAGE_OVERLAP:'两张图的有效重叠区域不足，请核对同场景原图。',
  LOW_SPATIAL_COVERAGE:'有效对应点过于集中或接近共线，请在共同可见的区域分散选点。',
  BLANK_OR_LOW_TEXTURE_IMAGE:'图像纹理不足，无法可靠自动配准；可设置手动对应点。',
  SPATIAL_HOLDOUT_REQUIRES_REVIEW:'分区验证未通过，请在不同排组件上选取同名点，并用独立检查点核对局部错位。',
  AUTOMATIC_CANDIDATES_DISAGREE:'自动配准候选不一致，请人工复核或改用手动对应点。',
  INDEPENDENT_CHECK_FAILED:'独立检查点未通过，请核对对应位置并重新配置。',
  INDEPENDENT_CHECK_REQUIRES_REVIEW:'独立检查点误差需要人工复核。',
  FIT_RESIDUAL_EXCEEDED:'拟合误差超限，请核对原图和对应点。',
  FIT_RESIDUAL_REQUIRES_REVIEW:'拟合误差需要人工复核。',
  FIT_OUTLIERS_REQUIRE_REVIEW:'部分拟合点被排除，请核对对应关系。',
  CONTROL_POINTS_INVALID:'对应点无效，请重新设置。',
  CONTROL_POINTS_NOT_INDEPENDENT:'检查点与拟合点不独立，请选择不同位置。',
  CHECK_POINTS_NOT_DISPERSED:'检查点过于集中，请选择不同区域的独立位置。',
  HOMOGRAPHY_DEGENERATE:'配准映射退化，请重新选择对应点。',
  HOMOGRAPHY_IMPLAUSIBLE:'配准映射形变不合理，请核对同场景原图。',
  HOMOGRAPHY_INVALID:'配准映射无效，请重新配置。',
  HOMOGRAPHY_POLE:'配准映射存在无效区域，请重新配置。',
  HOMOGRAPHY_NEAR_POLE:'配准映射接近退化，请重新配置。',
  REGISTRATION_NUMERICAL_FAILURE:'配准计算未完成，请检查原图或设置手动对应点。',
  CAPTURE_SOURCE_CONFLICT:'原图时间与声明的设备时差冲突，请核对两张原图的拍摄记录。',
  ASSOCIATION_NEAR_THRESHOLD:'当前重叠低于关联门槛，配准偏移可能改变判断。请分别核对两路原图的组件位置。',
  INVALID_OR_OUTSIDE_GEOMETRY:'候选超出有效视场或框坐标无效，请回到原图核对。',
  ASSOCIATION_SHIFT_SENSITIVE:'按当前配准残差移动检测框，重叠可能跌破门槛。请在候选附近核对同名点。',
  ASSOCIATION_AMBIGUOUS:'附近有竞争候选，请核对组件边缘与编号后再判定对应关系。',
  TARGET_BELOW_REGISTRATION_RESOLUTION:'候选尺寸接近配准误差，请查看原图或补拍更近的照片。',
  ASSOCIATION_POLICY_CHANGED:'任务提交后关联规则已更新，请用原图重新分析。',
  THERMAL_DIMENSIONS_UNKNOWN:'缺少热红外原图尺寸，请重新导入原图。',
  OUTSIDE_REGISTRATION_SUPPORT:'候选位于有效配准区域外，保留本通道检测，不做跨模态定位。',
};
export function readablePairReason(code:string) { return reasonText[code]??`需核对配准或采集条件（${code}）`; }

function useAnalysisImage(id:string,channel:LiveModality|'fusion',enabled:boolean) {
  const [attempt,setAttempt]=useState(0);
  const identity=`${id}:${channel}:${attempt}`;
  const [state,setState]=useState<{key:string;url?:string;error?:string}>();
  useEffect(()=>{
    if(!enabled)return;
    const controller=new AbortController();let url:string|undefined;
    const load=channel==='fusion'?getAnalysisFusionImage(id,controller.signal):getAnalysisFrame(id,channel,controller.signal);
    void load.then(blob=>{
      if(controller.signal.aborted)return;
      url=URL.createObjectURL(blob);setState({key:identity,url});
    }).catch(error=>{
      if(!controller.signal.aborted)setState({key:identity,error:getApiErrorMessage(error,'图像暂不可读取，请重试。')});
    });
    return ()=>{controller.abort();releaseURLs([url]);};
  },[id,channel,enabled,identity]);
  return {url:enabled&&state?.key===identity?state.url:undefined,error:enabled&&state?.key===identity?state.error:undefined,retry:()=>setAttempt(value=>value+1)};
}

function canLinkChannels(result:Result) {
  return result.registration?.state==='accepted' && result.fusion.state==='associated'
    && !hasTimeConflict(result.fusion);
}

export default function PairedAnalysisResult({taskId,missionId,result,reviews,onReconfigure,busy}: {taskId:string;missionId:string;result:Result;reviews?:AnalysisTask['reviews'];onReconfigure:()=>void;busy:boolean}) {
  const [selection,setSelection]=useState<Selection|null>(null), [opacity,setOpacity]=useState(.5);
  const registration=result.registration, accepted=registration?.state==='accepted';
  const holdout=registration?.metrics.spatialHoldout;
  const canOverlay=canLinkChannels(result);
  const selectedRegion=selection ? result.fusion.regions?.find(region=>region.rgbIndex===selection.rgbIndex && region.thermalIndex===selection.thermalIndex) : undefined;
  const selectedStability=selection && result.fusion.matchStability?.find(pair=>pair.rgbIndex===selection.rgbIndex && pair.thermalIndex===selection.thermalIndex);
  const scopeWarnings=[...new Set([...(result.pairSummary?.modelScopeWarnings??[]),
    ...channels.flatMap(channel=>{
      const prediction=result.predictions[channel];
      if(!prediction)return [];
      return prediction.aerialDomainValidated===false?[prediction.boundary||`${label[channel]}模型尚未验证航拍场景适用性，零候选不代表组件健康。`]:[];
    })])];
  const [pendingOnly,setPendingOnly]=useState(false);
  const decisions=Object.fromEntries(channels.map(channel=>{
    const record=reviews?.find(entry=>entry.modality===channel);
    const byIndex=new Map(record?.candidateReviews?.map(item=>[item.detectionIndex,item.decision]));
    for(const order of record?.candidateOrders??[])byIndex.set(order.detectionIndex,'dispatched');
    return [channel,byIndex];
  }));
  const rgb=useAnalysisImage(taskId,'RGB',true), thermal=useAnalysisImage(taskId,'THERMAL',true);
  const fusion=useAnalysisImage(taskId,'fusion',canOverlay&&!!rgb.url&&!!thermal.url);
  const select=(channel:LiveModality,index:number)=>{
    const key=channel==='RGB'?'rgbIndex':'thermalIndex';
    const linked=canOverlay?(result.fusion.regions?.find(region=>region[key]===index)??result.fusion.matches.find(match=>match[key]===index)):undefined;
    setSelection(linked?{rgbIndex:linked.rgbIndex,thermalIndex:linked.thermalIndex}:{rgbIndex:channel==='RGB'?index:null,thermalIndex:channel==='THERMAL'?index:null});
  };
  return <section className="paired-results" aria-label="双模态检测结果">
    <div className="paired-result-heading"><h3>双模态证据</h3>{registration?<Status tone={accepted?'good':registration.state==='rejected'?'danger':'warn'}>{stateText[registration.state]}</Status>:<Status tone="neutral">旧版配准记录 · 独立展示</Status>}
      <Button disabled={busy} data-testid="correct-pair" onClick={onReconfigure}>校正这组照片</Button>
    </div>
    {result.pairSummary?.conclusion&&!(result.fusion.state==='associated'&&!canOverlay)?<p className="paired-conclusion">{result.pairSummary.conclusion}</p>:null}
    {scopeWarnings.length?<details className="paired-model-scope"><summary>模型适用范围提醒 · 当前结果不能作为组件健康结论</summary><ul>{scopeWarnings.map((warning,index)=><li key={index}>{warning}</li>)}</ul>{channels.map(channel=>result.predictions[channel]?.trainingScope?<p key={channel}>{label[channel]}训练范围：{result.predictions[channel].trainingScope}</p>:null)}</details>:null}
    {registration?<><p className="paired-help">方法：{registration.method} · 配准残差（红外像素）：{registration.rmsePx==null?'未记录':registration.rmsePx.toFixed(3)+' px'}。残差不代表真实定位精度。</p>{registration.reasons.length?<ul className="analysis-reasons">{registration.reasons.map((reason,index)=><li key={index}>{readablePairReason(reason)}</li>)}</ul>:null}<p className="analysis-boundary">单应性映射仅适用于近似平面的共同支持区域；重复板纹理和视差可能造成错配。几何通过不保证实际对齐，须人工检查叠加结果。</p><details className="paired-registration-boundary"><summary>配准适用边界</summary><p className="analysis-boundary">{registration.boundary}</p></details></>:<p className="paired-help">此任务没有自动或手动配准验证结果，保留两路原图与检测结果。可用原图重新配置后提交新分析。</p>}
    {holdout?<div className="paired-help">
      <p>分区留出验证{holdout.status==='passed'?'通过':'待复核'}，共检查 {holdout.testedCount} / {holdout.totalCount} 对图像特征点。</p>
      {holdout.folds?.filter(fold=>fold.status==='unstable').map(fold=><p key={fold.sector}>优先核对 RGB 特征分布的{['左上','右上','左下','右下'][fold.sector]}区域。{fold.medianThermalPx==null?'其余区域拟合的映射无法预测这里的位置。':`留出的 ${fold.testCount} 对特征点，中位偏差为 ${fold.medianThermalPx.toFixed(1)} 个红外像素。`}</p>)}
    </div>:null}
    {result.fusion.warnings?.length?<ul className="analysis-reasons" aria-label="融合提示">{result.fusion.warnings.map((warning,index)=><li key={index}>{readablePairReason(warning)}</li>)}</ul>:null}
    {result.fusion.temporalStatus?<p className="paired-help">时间校验：{({unverified:'未校验',source_conflict:'文件内时差与声明时差冲突',outside_tolerance:'采集时间差超限',declared_within_tolerance:'声明的采集时间差在容差内',verified:'已校验',synchronized:'已确认同步',exceeded:'采集时间差超限',mismatch:'采集时间不一致'} as Record<string,string>)[result.fusion.temporalStatus]??`需核对（${result.fusion.temporalStatus}）`}</p>:null}
    {result.fusion.fileClockCheck?<p className="paired-help">RGB 相对热红外的文件时差 {result.fusion.fileClockCheck.fileRgbMinusThermalMs} ms
      {result.fusion.fileClockCheck.declaredRgbMinusThermalMs!=null?'，声明时差 '+result.fusion.fileClockCheck.declaredRgbMinusThermalMs+' ms，核对容差 '+result.fusion.fileClockCheck.comparisonToleranceMs+' ms。':'。尚无可比较的共同设备时钟记录。'}</p>:null}
    {accepted && !canOverlay?<p className="analysis-alert">两路证据的关联已暂停。请分别复核原图，并检查上方提示后重新提交。</p>:null}
    {canOverlay?<p className="paired-help">仅在有效配准区域内叠加/定位，区域外保持透明。青色虚线标出支持区域；黄色实线为本通道候选，黄色虚线为另一通道的投影参考。</p>:null}
    <div className="evidence-readout" aria-label="本次分析概况">
      {channels.map(channel=><div key={channel}><span>{label[channel]}候选</span><strong>{result.predictions[channel]?.detections.length??'—'}</strong></div>)}
      <div><span>跨通道关联</span><strong>{canOverlay?result.fusion.matches.length:'待核对'}</strong></div>
      {reviews?.length?<label><input type="checkbox" checked={pendingOnly} onChange={event=>setPendingOnly(event.target.checked)} />只看待复核候选</label>:null}
    </div>
    <div className="paired-columns">{channels.map(channel=><section key={channel} className="paired-channel" aria-label={label[channel]+'检测结果'}>
      <h4>{label[channel]}</h4><ImagePane image={channel==='RGB'?rgb:thermal} label={label[channel]+'原图'}>
        <AnalysisOverlay result={result} channel={channel} selection={selection} onSelect={select} onRegion={region=>setSelection({rgbIndex:region.rgbIndex,thermalIndex:region.thermalIndex})} />
      </ImagePane>
      {result.predictions[channel]?<div className="analysis-prediction"><p>{result.predictions[channel].modelId} · {result.predictions[channel].detections.length} 个候选</p>{result.predictions[channel].detections.length?<ol aria-label={label[channel]+'候选列表'}>{result.predictions[channel].detections.map((item,index)=>{
        const selected=selection?.[channel==='RGB'?'rgbIndex':'thermalIndex']===index;
        const decision=decisions[channel].get(index);
        if(pendingOnly&&decision&&decision!=='pending')return null;
        return <li key={index}><button type="button" aria-pressed={selected} onClick={()=>select(channel,index)}><span>{index+1} · {item.className}{decision&&decision!=='pending'?' · '+decisionText[decision]:''}</span><strong>{(item.confidence*100).toFixed(1)}%</strong></button></li>;
      })}{pendingOnly&&result.predictions[channel].detections.every((_,i)=>{const decision=decisions[channel].get(i);return decision&&decision!=='pending';})&&<li>本通道候选均已有复核记录。</li>}</ol>:<p>未检出超过阈值的候选，不代表无故障。</p>}</div>:<p className="paired-help">此通道没有可用检测结果，原图仍可独立查看。</p>}
    </section>)}</div>
    <p className="paired-help" role="status">{selection?`已选：RGB ${selection.rgbIndex==null?'无关联候选':'#'+(selection.rgbIndex+1)} · Thermal ${selection.thermalIndex==null?'无关联候选':'#'+(selection.thermalIndex+1)}`:'选择候选或图中区域，查看两路空间关联。'}</p>
    {selectedRegion?.reviewReasons?.length?<ul className="analysis-reasons" aria-label="当前候选的复核提示">{selectedRegion.reviewReasons.map(reason=><li key={reason}>{readablePairReason(reason)}</li>)}</ul>:null}
    {selectedStability?<p className="paired-help">按本次配准误差尺度{result.fusion.sensitivityRadiusPx!=null?`（${result.fusion.sensitivityRadiusPx.toFixed(1)} 个红外像素）`:null}移动时，该对应的保守重叠范围为 {selectedStability.lowerIoU.toFixed(2)}–{selectedStability.upperIoU.toFixed(2)} IoU，其他候选的重叠上界为 {selectedStability.competitorUpperIoU.toFixed(2)}。</p>:null}
    {selection?<div className="analysis-detail-actions">{result.reviewObservations?.map(observation=>{
      const index=observation.modality==='RGB'?selection.rgbIndex:selection.thermalIndex;
      if(index==null||index>=observation.count)return null;
      const search=new URLSearchParams({mission:missionId,observation:observation.id,candidate:String(index)});
      return <Link key={observation.id} to={'/command-center?'+search}>复核{label[observation.modality]}候选 #{index+1}</Link>;
    })}</div>:null}
    {canOverlay?<section className="paired-fusion" aria-label="融合叠加"><div className="paired-result-heading"><h4>配准叠加 · Thermal → RGB</h4><label>热红外不透明度 <output>{Math.round(opacity*100)}%</output><input type="range" min="0" max="100" step="1" aria-label="热红外叠加不透明度" value={Math.round(opacity*100)} disabled={!fusion.url||!rgb.url} onChange={event=>setOpacity(Number(event.target.value)/100)} /></label></div>
      {fusion.error?<p className="analysis-alert" role="alert">{fusion.error}<Button onClick={fusion.retry}><RefreshCw />重读融合图</Button></p>:!fusion.url?<p className="paired-help" role="status">正在读取融合图…</p>:null}
      <ImagePane image={rgb} label="融合叠加的 RGB 原图">{fusion.url?<img className="paired-fusion-layer" src={fusion.url} style={{opacity}} alt="已配准到 RGB 的热红外图像" />:null}<AnalysisOverlay result={result} channel="RGB" selection={selection} onSelect={select} onRegion={region=>setSelection({rgbIndex:region.rgbIndex,thermalIndex:region.thermalIndex})} /></ImagePane>
      <p className="analysis-boundary">{result.pairSummary?.boundary??'叠加用于空间比对；热红外图像的颜色不代表可测温数据，候选仍需人工复核。'}</p>
    </section>:null}
  </section>;
}

function ImagePane({image,label,children}: {image:ReturnType<typeof useAnalysisImage>;label:string;children:React.ReactNode}) {
  const [failed,setFailed]=useState<string>();
  if(image.error||failed&&failed===image.url)return <div className="paired-empty" role="alert"><p>{image.error??'图像无法解码，请重新读取。'}</p><Button onClick={()=>{setFailed(undefined);image.retry();}}><RefreshCw />重读原图</Button></div>;
  return image.url?<div className="paired-frame"><img src={image.url} alt={label} onError={()=>setFailed(image.url)} />{children}</div>:<div className="paired-empty" role="status">正在读取{label}…</div>;
}

function AnalysisOverlay({result,channel,selection,onSelect,onRegion}: {result:Result;channel:LiveModality;selection:Selection|null;onSelect:(channel:LiveModality,index:number)=>void;onRegion:(region:FusionRegion)=>void}) {
  const prediction=result.predictions[channel];
  const key=channel==='RGB'?'rgbIndex':'thermalIndex', polygonKey=channel==='RGB'?'rgbPolygon':'thermalPolygon';
  const regions=canLinkChannels(result)?(result.fusion.regions??[]).filter(region=>validPolygon(region[polygonKey])):[];
  const outlinedIndices=new Set(regions.map(region=>region[key]));
  const support=canLinkChannels(result)?result.registration?.supportPolygons?.[channel==='RGB'?'rgb':'thermal']:undefined;
  return <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" className="paired-overlay" aria-label={label[channel]+'归一化候选区域'}>
    {validPolygon(support??null)?<polygon className="paired-support" points={support!.map(([x,y])=>`${x*1000},${y*1000}`).join(' ')}><title>有效配准区域</title></polygon>:null}
    {regions.map(region=><polygon key={region.id} points={region[polygonKey]!.map(([x,y])=>`${x*1000},${y*1000}`).join(' ')} className={(region[key]==null?'is-projected ':'')+(selection&&((region.rgbIndex!=null&&region.rgbIndex===selection.rgbIndex)||(region.thermalIndex!=null&&region.thermalIndex===selection.thermalIndex))?'is-selected':'')} role="button" tabIndex={0} aria-label={`${region[key]==null?'投影参考':'关联区域'} ${region.id}`} onClick={()=>onRegion(region)} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onRegion(region);}}}><title>{region[key]==null?'另一通道投影参考':'本通道候选'} · {region.id}</title></polygon>)}
    {prediction?.image.width>0&&prediction?.image.height>0?prediction.detections.map((item,index)=>{
      if(outlinedIndices.has(index))return null;
      const {width,height}=prediction.image, box=item.box;
      return <rect key={index} x={box.x1/width*1000} y={box.y1/height*1000} width={(box.x2-box.x1)/width*1000} height={(box.y2-box.y1)/height*1000} className={selection?.[key]===index?'is-selected':''} role="button" tabIndex={0} aria-label={`${label[channel]}候选 ${index+1}：${item.className}`} onClick={()=>onSelect(channel,index)} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onSelect(channel,index);}}}><title>{index+1} · {item.className}</title></rect>;
    }):null}
  </svg>;
}
function validPolygon(polygon:number[][]|null):polygon is number[][] {
  return !!polygon&&polygon.length>=3&&polygon.every(point=>point.length===2&&point.every(Number.isFinite));
}
