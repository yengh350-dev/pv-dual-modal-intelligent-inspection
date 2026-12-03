import { api, type ApiEnvelope } from './api';

export type LocalPoint = [number, number, number | null];
export interface SiteItem {
  id: string;
  kind: 'boundary' | 'panel' | 'waypoint' | 'exclusion' | 'terrain';
  row: string | null;
  position: number | null;
  vertices: LocalPoint[];
  center: LocalPoint | null;
  coordinate: number[] | null;
}
export interface Plan {
  minTerrainM: number; stops: string[];
  panelOffsetM: number;
  lateralMarginM: number;
  metrics: {
    horizontalM: number; spatialM: number | null; targets: number; panelCount: number;
    marginM: number; heightComplete: boolean; issues: { segment: number; message: string }[];
    terrainMissing: number[]; minSampledClearanceM: number | null; verticalErrorM: number | null;
    points: { id: string; xy: number[]; height: number | null; lonLat: number[] }[];
  };
}
export interface Scene {
  site: string; mission: string; latestSurvey: number; surveyRevision: number; routeRevision: number;
  revisionNote?:string; recordedAt?:string; recordedBy?:string; carriedRoute?: Omit<Plan,'metrics'>;
  routeSurvey: number | null; route: Plan | null; items: SiteItem[];
  metadata: null | { source: string; surveyedOn: string; kind: 'survey' | 'example'; horizontalErrorM: number; verticalErrorM: number | null; heightDatum: string };
}
export interface Visit {panelId:string;revision:number;outcome:string;note:string;author:string;recordedAt:string}
export async function getVisits(id:string,revision:number) {
  return (await api.get<ApiEnvelope<Visit[]>>(endpoint(id)+'/archive/'+revision+'/visits')).data.data;
}
export async function postVisit(id:string,revision:number,input:{panelId:string;baseRevision:number;outcome:string;note:string}) {
  return (await api.post<ApiEnvelope<{revision:number}>>(endpoint(id)+'/archive/'+revision+'/visits',input)).data.data;
}
export interface Match { status: 'interior' | 'ambiguous' | 'outside'; candidates: string[]; errorBudgetM: number }
const endpoint = (id: string) => '/missions/' + encodeURIComponent(id) + '/spatial';
export async function surveyVersions(id:string) {
  return (await api.get<ApiEnvelope<{ latestSurvey:number;routeRevision:number }>>(endpoint(id)+'/versions')).data.data;
}
export async function archivedPlan(id:string,revision:number) {
  return (await api.get<ApiEnvelope<unknown>>(endpoint(id)+'/archive/'+revision)).data.data;
}
export async function getScene(id: string, revision?: number) {
  return (await api.get<ApiEnvelope<Scene>>(endpoint(id), { params: { revision } })).data.data;
}
export async function uploadSurvey(id: string, baseRevision: number, document: unknown) {
  return (await api.post<ApiEnvelope<{revision:number}>>(endpoint(id) + '/surveys', { baseRevision, document })).data.data;
}
export async function previewPlan(id:string, surveyRevision:number, baseRevision:number, stops:string[], panelOffsetM:number, lateralMarginM:number, minTerrainM:number) {
  return (await api.post<ApiEnvelope<Plan>>(endpoint(id)+'/preview', { surveyRevision,baseRevision,stops,panelOffsetM,lateralMarginM,minTerrainM })).data.data;
}
export async function savePlan(id: string, surveyRevision: number, baseRevision: number, stops: string[], panelOffsetM: number, lateralMarginM: number, minTerrainM:number) {
  return (await api.post<ApiEnvelope<{revision:number;plan:Plan}>>(endpoint(id) + '/route', { surveyRevision, baseRevision, stops, panelOffsetM, lateralMarginM, minTerrainM })).data.data;
}
export async function locatePanel(id: string, surveyRevision: number, longitude: number, latitude: number, uncertaintyM: number) {
  return (await api.post<ApiEnvelope<Match>>(endpoint(id) + '/locate', { surveyRevision, longitude, latitude, uncertaintyM })).data.data;
}

export interface GeoFeature {type:'Feature'; id:string; properties:{kind:SiteItem['kind'];row?:string;position?:number}; geometry:{type:'Point'|'Polygon';coordinates:number[]|number[][][]}}
export async function surveyFile(id:string,revision:number) {
  return (await api.get<ApiEnvelope<{features:GeoFeature[]}>>(endpoint(id)+'/document',{params:{revision}})).data.data;
}
export async function fieldChange(id:string,change:unknown) {
  return (await api.post<ApiEnvelope<{revision:number}>>(endpoint(id)+'/changes',change)).data.data;
}

// Deliberately synthetic geometry. Its metadata travels with the file through import and review.
export function exampleSurvey(site: string) {
  const xyz = (e:number,n:number,h?:number) => [+(121+e/96000).toFixed(8), +(31+n/111000).toFixed(8), ...(h === undefined ? [] : [h])];
  function rectangle(id:string,kind:string,x:number,y:number,w:number,d:number,row?:string,position?:number) {
    const h = kind==='panel' ? 22+y*.03 : undefined;
    const far = h===undefined ? undefined : h+.4;
    return {type:'Feature',id,properties:{kind,row,position},geometry:{type:'Polygon',coordinates:[[
      xyz(x,y,h),xyz(x+w,y,h),xyz(x+w,y+d,far),xyz(x,y+d,far),xyz(x,y,h)
    ]]}};
  }
  return {type:'FeatureCollection',survey:{site,source:'教学模板 · 虚构局部场景',kind:'example',surveyedOn:'2025-01-01',
    datum:'WGS84',heightDatum:'ellipsoid_m',horizontalErrorM:.08,verticalErrorM:.12},
    features:[rectangle('SITE','boundary',0,0,32,20), ...[0,1].flatMap(row=>[0,1,2].map(i=>
      rectangle('R'+(row+1)+'-0'+(i+1),'panel',4+i*8,4+row*9,2.2,1.5,'R'+(row+1),i+1))),
      rectangle('维护隔离区','exclusion',11,8,4,3),
      ...[[[0,0,18],[32,0,18],[32,20,19]],[[0,0,18],[32,20,19],[0,20,19]]].map((triangle,i)=>({
        type:'Feature',id:'地表-'+(i+1),properties:{kind:'terrain'},geometry:{type:'Polygon',coordinates:[[...triangle,triangle[0]].map(v=>xyz(v[0],v[1],v[2]))]}
      })),
      {type:'Feature',id:'T1',properties:{kind:'waypoint'},geometry:{type:'Point',coordinates:xyz(27,10,34)}}]};
}

