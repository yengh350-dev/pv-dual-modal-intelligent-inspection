import { useEffect, useRef, useState } from 'react';
import { FieldGateExercise, type BranchId, type FilmDecision } from './FieldGateExercise';
import { downloadJson } from '../lib/actions';
import study from './field-film-case.json';
import { PlayCircle, X } from 'lucide-react';
import '../pages/station-scenarios.css';

type FilmId = 'shift' | 'overview';
type RoutineId = 'locate' | 'compare' | 'accept';
type ExerciseId = RoutineId | BranchId;
type Chapter = [number, string];

const films: Record<FilmId, { title: string; file: string; chapters: Chapter[] }> = {
  shift: {
    title: '十八排，七号位',
    file: 'field-shift',
    chapters: [[0.0, "早班到站"], [21.958, "核对资产位置"], [39.042, "首帧异常"], [54.833, "查看阻断依据"], [67.833, "复采与复算"], [83.917, "巡线定位"], [100.542, "双图复核"], [120.25, "签发工单"], [137.667, "现场回填"], [158.542, "退回补测"], [171.917, "同条件复测"], [191.667, "回填可比记录"], [201.917, "独立验收"]],
  },
  overview: {
    title: '从一块组件，到一座电站',
    file: 'platform-tour',
    chapters: [[0, '场站运营'], [15.75, '巡检与航线'], [29.542, '双模态证据'], [44, '计量诊断'], [59.125, '运维处置'], [73.625, '车队充电'], [88.958, '冷库预冷'], [104.875, '工程比选'], [120.542, '检测与交接'], [135.583, '作业核验']],
  },
};

const fieldPhases = [
  { name: '现场采集', first: 0, end: 3 },
  { name: '证据复核', first: 3, end: 7 },
  { name: '工单处置', first: 7, end: 10 },
  { name: '复测与验收', first: 10, end: 13 },
];

function timestamp(seconds: number) {
  const whole = Math.floor(seconds);
  return Math.floor(whole / 60) + ':' + String(whole % 60).padStart(2, '0');
}

function chapterTime(name: string) {
  const entry = films.shift.chapters.find(([, title]) => title === name);
  if (!entry) throw new Error('未知演练章节 ' + name);
  return entry[0];
}

const stops: { time: number; id: ExerciseId }[] = [
  { time: chapterTime('核对资产位置') + 11, id: 'locate' },
  { time: chapterTime('首帧异常') + 12, id: 'gate' },
  { time: chapterTime('双图复核') + 11, id: 'compare' },
  { time: chapterTime('同条件复测') + 7.5, id: 'reading' },
  { time: chapterTime('独立验收') + 6, id: 'accept' },
];
const stepNames: Record<ExerciseId,string> = {locate:'定位组件',gate:'首组证据门控',compare:'双图核对',reading:'复测可比性',accept:'独立验收'};

function FieldExercise({ id, next, skip }: { id: RoutineId; next: () => void; skip: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [hint, setHint] = useState('');
  const [position, setPosition] = useState('');
  const [split, setSplit] = useState(50);
  const [seenRgb, setSeenRgb] = useState(false);
  const [seenThermal, setSeenThermal] = useState(false);
  const [reviewer, setReviewer] = useState('');
  const [checked, setChecked] = useState(false);
  useEffect(() => { heading.current?.focus(); }, []);
  const titles = { locate: '找到巡检员报出的组件', compare: '对照两张影像的组件边缘', accept: '完成本次交接核验' };
  function move(value: number) {
    setSplit(value);
    if (value <= 30) setSeenRgb(true);
    if (value >= 70) setSeenThermal(true);
    setHint('');
  }
  function confirm() {
    if (id === 'locate' && position !== '18-07') return setHint('对讲报位为第 18 排第 07 位，请再核对一次。');
    if (id === 'compare' && (!seenRgb || !seenThermal)) return setHint('分别查看以可见光和热像为主的画面，再核对两侧组件边缘。');
    if (id === 'accept' && (!checked || reviewer !== '张工')) return setHint('请核对复测记录，并选择本单指定的独立验收人。');
    next();
  }
  return <section className="shift-exercise" aria-labelledby={'film-task-' + id}>
    <div className="shift-exercise-head"><span>跟岗练习 · A-03</span><button type="button" onClick={skip}>跳过本次</button></div>
    <h3 id={'film-task-' + id} tabIndex={-1} ref={heading}>{titles[id]}</h3>
    {id === 'locate' && <>
      <p>对讲记录　“十八排，七号位。”</p>
      <div className="shift-array" role="group" aria-label="A-03 方阵局部位置示意">
        {['17-06', '17-07', '17-08', '18-06', '18-07', '18-08'].map(code => <button type="button" key={code}
          aria-pressed={code === position} onClick={() => { setPosition(code); setHint(''); }}>{code}</button>)}
      </div>
    </>}
    {id === 'compare' && <>
      <p>同视场演示帧 FR-018-142。拖动分界线，或点下方按钮切换视角。</p>
      <div className="shift-proof">
        <img src="/assets/evidence-rgb.png" alt="同一排组件的可见光外观" />
        <img src="/assets/evidence-thermal.png" alt="对应的演示热像" style={{ clipPath: 'inset(0 ' + (100 - split) + '% 0 0)' }} />
        <i aria-hidden="true" style={{ left: split + '%' }} />
        <span>热像</span><span>可见光</span>
      </div>
      <label className="shift-range">双图分界线<input type="range" min={0} max={100} value={split} onChange={e => move(Number(e.target.value))} /></label>
      <div className="shift-buttons"><button type="button" onClick={() => move(18)}>查看可见光</button><button type="button" onClick={() => move(82)}>查看热像</button></div>
    </>}
    {id === 'accept' && <>
      <p>李工已提交处置记录。工单指定张工验收。</p>
      <label className="shift-check"><input type="checkbox" checked={checked} onChange={e => { setChecked(e.target.checked); setHint(''); }} />已核对原事件、现场复测记录和处置结论</label>
      <label className="shift-reviewer">本单验收人<select value={reviewer} onChange={e => { setReviewer(e.target.value); setHint(''); }}>
        <option value="">请选择</option><option>李工</option><option>张工</option>
      </select></label>
    </>}
    {hint && <p role="status" className="shift-hint">{hint}</p>}
    <button type="button" className="shift-next" onClick={confirm}>核对并继续观看</button>
  </section>;
}

function FilmDialog({ close }: { close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [film, setFilm] = useState<FilmId>('shift');
  const [at, setAt] = useState(0);
  const [failed, setFailed] = useState(false);
  const [guided, setGuided] = useState(false);
  const [task, setTask] = useState<ExerciseId | null>(null);
  const [decisions, setDecisions] = useState<FilmDecision[]>([]);
  const [finished, setFinished] = useState(false);
  const [notice, setNotice] = useState('');
  const recap = useRef<HTMLHeadingElement>(null);
  const noticeUntil = useRef(0);
  useEffect(() => { if (finished) recap.current?.focus(); }, [finished]);
  const done = useRef(new Set<ExerciseId>());
  const prev = useRef(0);
  const selected = films[film];
  const prefix = '/assets/' + selected.file;
  useEffect(() => { dialog.current?.showModal(); }, []);

  function play() { void video.current?.play().catch(() => {}); }
  function choose(id: FilmId) {
    if (id === film) return;
    setDecisions([]); setFinished(false); setNotice(''); setFilm(id); setTask(null); setGuided(false); setFailed(false); setAt(0); done.current.clear(); prev.current = 0;
  }
  function seek(t: number) {
    const el = video.current;
    if (!el || !Number.isFinite(el.duration)) return;
    setTask(null); setFinished(false); setNotice(''); prev.current = t; el.currentTime = t; play();
  }
  function tick(el: HTMLVideoElement) {
    const t = el.currentTime, from = prev.current;
    prev.current = t; setAt(t);
    if (notice && t >= noticeUntil.current) setNotice('');
    if (!guided || task || el.seeking) return;
    const stop = stops.find(s => from < s.time && t >= s.time && !done.current.has(s.id));
    if (stop) { el.pause(); setTask(stop.id); }
  }
  function toggleGuide() {
    if (guided) { setTask(null); setGuided(false); setFinished(false); setNotice(''); if (task) play(); return; }
    done.current.clear(); setDecisions([]); setFinished(false); setGuided(true); seek(0);
  }
  function logChoice(choice: string) {
    if (!task) return;
    setDecisions(items => [...items, { at: Math.round(at), step: stepNames[task], choice }]);
  }
  function branch(chapter: string, choice: string, repeat = false) {
    if (!task) return;
    logChoice(choice);
    if (!repeat) done.current.add(task);
    const target = chapterTime(chapter);
    seek(target);
    setNotice(choice); noticeUntil.current = target + 4;
  }
  function resume(skipped = false) {
    if (task) {
      logChoice(skipped ? '跳过本次' : '已核对');
      done.current.add(task);
    }
    setTask(null); play();
    requestAnimationFrame(() => video.current?.focus({ preventScroll: true }));
  }
  function chapterButton([time, name]: Chapter, index: number) {
    const next = selected.chapters[index + 1]?.[0] ?? Infinity;
    return <button type="button" key={name} aria-label={name} aria-current={at >= time && at < next}
      onClick={() => seek(time)}>
      {film === 'shift' && <span className="chapter-time" aria-hidden="true">{timestamp(time)}</span>}{name}
    </button>;
  }
  const assetUrl = (ext: string) => prefix + ext + (film === 'shift' ? '?cut=industrial-60' : '');
  return <dialog ref={dialog} className="film-dialog shift-dialog" aria-label="平台介绍影片" onClose={close}
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      const area = event.currentTarget.getBoundingClientRect();
      if (event.clientX < area.left || event.clientX > area.right || event.clientY < area.top || event.clientY > area.bottom) event.currentTarget.close();
    }}>
    <header><div className="shift-title"><small>{film === 'shift' ? '盐城一期 · 模拟作业日' : '平台功能实录'}</small><h2>{selected.title}</h2></div>
      <button type="button" aria-label="关闭影片" onClick={() => dialog.current?.close()}><X size={19}/></button></header>
    <div className="shift-tools"><div role="group" aria-label="选择影片">
      <button type="button" aria-pressed={film === 'shift'} onClick={() => choose('shift')}>现场跟拍</button>
      <button type="button" aria-pressed={film === 'overview'} onClick={() => choose('overview')}>全平台导览</button></div>
      {film === 'shift' && <button type="button" className="shift-guide" aria-pressed={guided} onClick={toggleGuide}>{guided ? '退出跟岗练习' : '从头跟岗练习'}</button>}
    </div>
    <video key={film} className={task ? 'shift-hidden-video' : ''} ref={video} controls playsInline autoPlay preload="metadata" tabIndex={0}
      onEnded={() => { if (guided && film === 'shift') setFinished(true); }}
      poster={assetUrl('.jpg')} onTimeUpdate={e => tick(e.currentTarget)} onSeeking={e => { prev.current = e.currentTarget.currentTime; }}
      onError={() => setFailed(true)}>
      <source src={assetUrl('.mp4')} type="video/mp4" onError={() => setFailed(true)}/>
      <track kind="captions" src={assetUrl('.vtt')} srcLang="zh" label="中文讲解"/>
    </video>
    {failed && <p role="alert">影片加载失败。<a href={assetUrl('.mp4')} download>下载当前影片</a></p>}
    {notice && !task && <p role="status" className="gate-notice">{notice}</p>}
    {task && (task === 'gate' || task === 'reading'
      ? <FieldGateExercise key={task} id={task} choose={branch} skip={() => resume(true)}/>
      : <FieldExercise key={task} id={task} next={() => resume()} skip={() => resume(true)}/>)}
    {finished && guided && <section className="shift-exercise gate-recap">
      <h3 ref={recap} tabIndex={-1}>本班演练复盘</h3>
      <p>盐城一期 · A-03 / 18-07 · 本次观看记录</p>
      {decisions.length ? <ol>{decisions.map((item,i)=><li key={i}><strong>{item.step}</strong>　{item.choice}</li>)}</ol> : <p>本次尚未提交跟岗判断。</p>}
      <button type="button" onClick={() => downloadJson('18-07-跟岗练习记录.json', {
        类型:'离线演练复盘', 资产:'A-03 / 18-07', 版本:study.good.version, 本次操作:decisions, 演练数据:study,
      })}>导出本次练习记录</button>
    </section>}
    <nav className={'film-chapters' + (film === 'shift' ? ' field-chapters' : '')} aria-label="影片章节">
      {film === 'shift' ? fieldPhases.map(phase =>
        <section key={phase.name} aria-label={phase.name}>
          <h3>{phase.name}</h3>
          {selected.chapters.slice(phase.first, phase.end).map((chapter, i) => chapterButton(chapter, phase.first + i))}
        </section>
      ) : selected.chapters.map(chapterButton)}
    </nav>
  </dialog>;
}

export default function PlatformFilm() {
  const [open, setOpen] = useState(false);
  return <><button type="button" className="film-trigger" onClick={() => setOpen(true)}><PlayCircle aria-hidden="true" size={18}/>观看平台介绍</button>
    {open && <FilmDialog close={() => setOpen(false)}/>}</>;
}

