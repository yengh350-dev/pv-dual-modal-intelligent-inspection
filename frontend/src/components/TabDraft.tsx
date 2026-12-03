import { useRef, useState } from 'react';
import { Button } from './ui';
import { downloadJson } from '../lib/actions';

type Values = Record<string, string | string[]>;
type Entry<T> = { version: string; values:T };

function read<T extends Values>(key:string, initial:T): Entry<T> | null {
  const raw=sessionStorage.getItem(key);
  if (!raw) return null;
  const entry=JSON.parse(raw);
  if(typeof entry?.version!=='string'||!entry.values) return null;
  for(const [field,base] of Object.entries(initial)) {
    const v=entry.values[field];
    if(Array.isArray(base) ? !Array.isArray(v)||!v.every(x=>typeof x==='string') : typeof v!=='string') return null;
  }
  return entry;
}

// The editor is keyed by account, task and base revision. A changed revision requires reconciliation.
export function useTabDraft<T extends Values>(key:string,version:string,initial:T) {
  const [opening]=useState(()=>{
    try{return {entry:read(key,initial),available:true};}catch{return {entry:null,available:false};}
  });
  const [stale,setStale]=useState(opening.entry&&opening.entry.version!==version?opening.entry:null);
  const recovered=opening.entry?.version===version;
  const [values,setValues]=useState<T>(recovered?opening.entry!.values:initial);
  const latest=useRef(values);
  const [cached,setCached]=useState(recovered);
  const [available,setAvailable]=useState(opening.available);
  function change(patch:Partial<T>) {
    if(stale)return;
    const next={...latest.current,...patch};
    latest.current=next;setValues(next);
    try{sessionStorage.setItem(key,JSON.stringify({version,values:next}));setCached(true);setAvailable(true);}
    catch{setCached(false);setAvailable(false);}
  }
  function clear() {
    try{sessionStorage.removeItem(key);}catch{setAvailable(false);}
    setStale(null);setCached(false);
  }
  function discard() {
    clear();latest.current=initial;setValues(initial);
  }
  return {values,change,clear,discard,stale,cached,available};
}

export function DraftNotice({draft,label}:{draft:{stale:Entry<Values>|null;cached:boolean;available:boolean;clear:()=>void;discard:()=>void};label:string}) {
  if(draft.stale)return <div className="sp-draft-notice" role="status">另有基于旧版 {draft.stale.version} 的{label}草稿。先导出留存，再按当前底图编辑。
    <Button onClick={()=>{downloadJson(label+'-旧版草稿.json',draft.stale);draft.clear();}}>导出旧草稿并继续</Button></div>;
  if(!draft.available)return <p role="alert">此浏览器无法暂存{label}。请在离开页面前提交或复制填写内容。</p>;
  return draft.cached?<p className="sp-draft-notice" role="status">{label}已暂存于本标签页，刷新后可继续。尚未提交到服务器。 <Button onClick={()=>{if(window.confirm('放弃本次未提交的'+label+'修改？'))draft.discard();}}>放弃草稿</Button></p>:null;
}

