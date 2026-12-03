import { api, type ApiEnvelope, type ThermalPrediction } from './api';

export type LiveModality = 'RGB' | 'THERMAL';
export type SourceKind = 'recording' | 'hls';
export type LivePrediction = Omit<ThermalPrediction, 'modality'> & { modality: string };
export type CandidateDecision = 'dismissed' | 'recapture' | 'pending' | 'dispatched';
export const decisionText:Record<CandidateDecision,string>={pending:'待复核',dispatched:'已派单',dismissed:'已排除',recapture:'待补拍'};
export interface ReviewEntry {
  detectionIndex:number; decision:CandidateDecision; revision:number; note:string;
  actorName:string; actorId:string; at:string;
}
export interface ReviewSummary {
  pending:number|null; dismissed:number; recapture:number; dispatched:number; legacyFrameOrder:boolean;
}
export interface Observation {
  id: string; missionId: string; sourceKind: SourceKind | 'upload'; sourceName: string;
  modality: LiveModality; mediaTime: number; capturedAt: string|null; timestampKind?:'unknown'|'browser_sample'|'device_capture'; createdAt: string;
  count: number; modelId: string; workOrderId: string | null; imageHash: string;
  candidateOrders?: { detectionIndex:number; workOrderId:string }[];
  followups?:{taskId:string;detectionIndex:number;revision:number;state:import('./analysisTasks').TaskState}[];
  reviewSummary?:ReviewSummary; candidateReviews?:ReviewEntry[]; reviewHistory?:ReviewEntry[];
  prediction?: LivePrediction & {analysisTaskId?:string}; imageData?: string;
}
export interface LiveMission { id: string; name: string; site: string; aircraft: string }
export interface MediaSession { playbackUrl: string; aircraft: string; modality: 'RGB'; grantSeconds: number; deviceIdentityVerified: false; telemetryAvailable: false }
export async function openMediaSession() {
  return (await api.post<ApiEnvelope<MediaSession>>('/media/session')).data.data;
}
export async function closeMediaSession() {
  await api.delete('/media/session');
}
export async function getLiveMissions() {
  return (await api.get<ApiEnvelope<LiveMission[]>>('/missions?page_size=100&inspection_only=true')).data.data;
}
export async function getObservationPage(missionId:string, before:string|null,recaptureOnly=false) {
  const response=await api.get<ApiEnvelope<Observation[]> & {nextCursor?:string|null}>('/live/observations',
    {params:{mission_id:missionId,before:before??undefined,recapture_only:recaptureOnly||undefined}});
  return {items:response.data.data, nextCursor:response.data.nextCursor??null};
}
export async function recordReview(id:string,index:number,decision:Exclude<CandidateDecision,'dispatched'>,note:string,revision:number) {
  type Snapshot=Pick<Observation,'reviewSummary'|'candidateReviews'|'reviewHistory'>;
  return (await api.put<ApiEnvelope<Snapshot>>('/live/observations/'+encodeURIComponent(id)+'/candidates/'+index+'/review',
    {decision,note,revision})).data.data;
}
export async function getObservation(id: string) {
  return (await api.get<ApiEnvelope<Observation>>('/live/observations/' + id)).data.data;
}
export async function analyzeFrame(image: Blob, modality: LiveModality, confidence: number, signal: AbortSignal) {
  const data = new FormData(); data.append('image', image, 'frame.jpg');
  data.append('confidence', String(confidence)); data.append('modality', modality);
  return (await api.post<ApiEnvelope<LivePrediction>>(
    '/analysis/preview', data,
    { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60_000, signal })).data.data;
}
export async function saveObservation(image: Blob, metadata: { missionId: string; kind: SourceKind; name: string; modality: LiveModality; mediaTime: number; capturedAt: string; confidence: number }) {
  const data = new FormData();
  data.append('image', image, 'frame.jpg');
  Object.entries({ mission_id: metadata.missionId, source_kind: metadata.kind, source_name: metadata.name,
    modality: metadata.modality, media_time: metadata.mediaTime, captured_at: metadata.capturedAt,
    confidence: metadata.confidence }).forEach(([key,value]) => data.append(key, String(value)));
  return (await api.post<ApiEnvelope<Observation>>('/live/observations', data,
    { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60_000 })).data.data;
}
export async function dispatchObservation(id: string, payload: { detection_index: number; review_revision?:number; location: string; review_note: string; owner: string; reviewer: string; due_at: string; priority: string }) {
  return (await api.post<ApiEnvelope<{ id: string; existing: boolean }>>('/live/observations/' + id + '/dispatch', payload)).data.data;
}
