import axios from 'axios';
import { api, type ApiEnvelope } from './api';
import type { LiveModality, LivePrediction, Observation } from './liveInspection';

export type TaskState = 'queued' | 'running' | 'cancel_requested' | 'cancelled' | 'succeeded' | 'failed';
export interface PairPoint {
  rgb: [number, number]; thermal: [number, number]; role: 'fit' | 'check';
}
export interface PairOptions { mode: 'auto' | 'control_points'; points?: PairPoint[] }
export interface AnalysisRegistration {
  version: string; method: string; state: 'accepted' | 'needs_review' | 'rejected';
  homography: number[] | null; rmsePx: number | null; reasons: string[];
  metrics: Record<string, unknown> & { spatialHoldout?: { status:string; testedCount:number; totalCount:number; folds?: {sector:number; status:string; testCount:number; medianThermalPx:number|null}[] } }; boundary: string;
  supportPolygons?: { rgb:number[][]; thermal:number[][] } | null;
}
export interface FusionRegion {
  id: string; kind: string; rgbIndex: number | null; thermalIndex: number | null;
  rgbPolygon: number[][] | null; thermalPolygon: number[][] | null; reviewReasons?: string[];
}
export interface FollowupRef { observationId:string; detectionIndex:number; revision:number }
export interface AnalysisTask {
  id: string; missionId: string; state: TaskState; attempts: number; paired: boolean;
  createdAt: string; startedAt: string | null; completedAt: string | null;
  observationId: string | null; error: string | null; observation?: Observation;
  reviews?: {observationId:string;modality:LiveModality;reviewSummary:NonNullable<Observation['reviewSummary']>;candidateReviews:Observation['candidateReviews'];candidateOrders:Observation['candidateOrders']}[];
  config?: { followupOf?:FollowupRef; profile: string; confidence: number; resolutionPolicy: string }; inputDigest?: string;
  result?: {
    schemaVersion: string; outcome?: 'partial'|'candidates'|'no_candidates'|'failed';
    predictions: Record<string, LivePrediction & { boundary?:string; trainingScope?:string; aerialDomainValidated?:boolean }>; failures: Record<string,string>;
    registration?: AnalysisRegistration;
    reviewObservations?: { id:string; modality:LiveModality; count:number }[];
    pairSummary?: { method:string; rgbCandidates:number; thermalCandidates:number; coObservedRegions:number; spatialReady:boolean; temperatureAvailable:boolean; geolocationAvailable:boolean; automaticFaultConclusion:boolean; automaticDispatchEligible:boolean; conclusion:string; boundary:string; modelScopeWarnings?:string[] };
    fusion: { state: string; reasons: string[]; matches: { rgbIndex:number; thermalIndex:number; spatialIoU:number }[]; unmatchedRgb?:number[]; unmatchedThermal?:number[]; captureSkewMs?:number|null; registrationRmsePx?:number|null; warnings?:string[]; temporalStatus?:string; fileClockCheck?:{fileRgbMinusThermalMs:number;declaredRgbMinusThermalMs:number|null;comparisonToleranceMs:number;status:string}; sensitivityRadiusPx?:number; regions?:FusionRegion[]; matchStability?: {rgbIndex:number; thermalIndex:number; lowerIoU:number; upperIoU:number; competitorUpperIoU:number}[] };
    timing: { queueWaitMs: number | null; submissionToAttemptStartMs?:number; processingMs: number }; boundary: string;
    lineage: { frameId:string; modality:string; sha256:string; width:number; height:number; fileCaptureTime?:{localTime:string;utcOffset:string|null}|null; metadata: Record<string,unknown> }[];
  } | null;
}
export function hasTimeConflict(fusion:NonNullable<AnalysisTask['result']>['fusion']) {
  return fusion.temporalStatus==='outside_tolerance'||fusion.temporalStatus==='source_conflict'
    ||fusion.reasons.some(reason=>reason==='CAPTURE_SKEW_EXCEEDED'||reason==='CAPTURE_SOURCE_CONFLICT');
}
export interface FrameMetadata {
  source_kind: 'recording' | 'hls' | 'upload'; source_name: string;
  timestamp_kind: 'device_capture' | 'browser_sample' | 'unknown';
  captured_at?: string; clock_id?: string; media_time?: number;
}
export async function submitAnalysis(input: { image:Blob; pairedImage?:File; missionId:string; modality:LiveModality; confidence:number; key:string; metadata?:FrameMetadata; pairedMetadata?:FrameMetadata; registration?:Record<string,unknown>; pairOptions?:PairOptions; followup?:FollowupRef }) {
  const body = new FormData(); body.append('image', input.image, 'evidence.png');
  if (input.followup) body.append('follow_up', JSON.stringify(input.followup));
  if (input.pairedImage) body.append('paired_image', input.pairedImage);
  if (input.pairOptions) body.append('pair_options', JSON.stringify(input.pairOptions));
  Object.entries({ mission_id:input.missionId, modality:input.modality, confidence:input.confidence, idempotency_key:input.key,
    metadata:JSON.stringify(input.metadata ?? {}), paired_metadata:JSON.stringify(input.pairedMetadata ?? {}), registration:JSON.stringify(input.registration ?? {}) })
    .forEach(([key,value]) => body.append(key,String(value)));
  return (await api.post<ApiEnvelope<AnalysisTask>>('/analysis/tasks',body,{headers:{'Content-Type':'multipart/form-data'},timeout:60_000})).data.data;
}
export async function listAnalysis(missionId?:string) {
  return (await api.get<ApiEnvelope<AnalysisTask[]>>('/analysis/tasks',{params:{mission_id:missionId || undefined}})).data.data;
}
export async function getAnalysis(id:string) {
  return (await api.get<ApiEnvelope<AnalysisTask>>('/analysis/tasks/'+id,{params:{include_pair_snapshot:false}})).data.data;
}
export async function changeAnalysis(id:string, action:'cancel'|'retry') {
  return (await api.post<ApiEnvelope<AnalysisTask>>('/analysis/tasks/'+id+'/'+action)).data.data;
}
export async function exportAnalysis(id:string) {
  return (await api.get('/analysis/tasks/'+id+'/export')).data;
}

// Use the shared Axios instance so protected images carry the current session token.
export async function axiosBlob(path:string, signal?:AbortSignal):Promise<Blob> {
  try {
    return (await api.get<Blob>(path, { responseType:'blob', signal })).data;
  } catch (error) {
    if (axios.isAxiosError(error) && error.response?.data instanceof Blob && error.response.data.type.includes('json')) {
      try { error.response.data = JSON.parse(await error.response.data.text()); } catch { /* Keep the original HTTP error. */ }
    }
    throw error;
  }
}
export function getFieldPackage(id:string) {
  return axiosBlob('/analysis/tasks/'+encodeURIComponent(id)+'/field-package');
}
export function getAnalysisFrame(id:string, channel:LiveModality, signal?:AbortSignal) {
  return axiosBlob('/analysis/tasks/'+encodeURIComponent(id)+'/frames/'+channel, signal);
}
export function getAnalysisOriginal(id:string, channel:LiveModality) {
  return axiosBlob('/analysis/tasks/'+encodeURIComponent(id)+'/frames/'+channel+'?original=true');
}
export function getAnalysisFusionImage(id:string, signal?:AbortSignal) {
  return axiosBlob('/analysis/tasks/'+encodeURIComponent(id)+'/fusion-image', signal);
}
export function releaseURLs(urls:Iterable<string | null | undefined>) {
  for (const url of urls) if (url?.startsWith('blob:')) URL.revokeObjectURL(url);
}
