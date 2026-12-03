import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { Download, FileChartColumn, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { Button, Drawer, Field, IconButton, Status } from '../components/ui';
import { downloadText, notify } from '../lib/actions';
import { getIdentity, getWorkspace } from '../lib/workspace';
import { getApiErrorMessage } from '../lib/api';
import { createRequestId } from '../lib/requestId';
import { collectReportQueues, queueMarkdown, readReportArchive, type ArchivedReport } from '../lib/reportArchive';

export default function ReportArchivePage() {
  const [params] = useSearchParams();
  const identity = useQuery({ queryKey: ['identity'], queryFn: getIdentity });
  const workspace = useQuery({ queryKey: ['report-scopes'], queryFn: () => getWorkspace({}) });
  const [scope, setScope] = useState(params.get('site') ?? '');
  const [kind, setKind] = useState('运维工作区报告');
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [archive, setArchive] = useState<{ owner: string; records: ArchivedReport[] }>({ owner: '', records: [] });
  const [detail, setDetail] = useState<ArchivedReport | null>(null);
  const owner = identity.data?.id ?? '';
  const storageKey = `sentinel_report_archive_${owner}`;
  const reports = archive.owner === owner ? archive.records : [];
  useEffect(() => {
    if (!owner) return;
    try { setArchive({ owner, records: readReportArchive(localStorage.getItem(storageKey)) }); }
    catch { setArchive({ owner, records: [] }); }
  }, [owner, storageKey]);
  const persist = (records: ArchivedReport[]) => {
    localStorage.setItem(storageKey, JSON.stringify(records));
    setArchive({ owner, records });
  };
  const generate = async () => {
    if (busy || !owner) return;
    setBusy(true); setError('');
    try {
      if (scope && !workspace.data?.sites.includes(scope)) throw new Error('场站范围已失效，请重新选择。');
      const { workspace: state, queues } = await collectReportQueues((queue, page) => getWorkspace({ site: scope || undefined, queue, page }));
      const createdAt = new Date().toISOString();
      const title = `${scope || '全部场站'} · ${kind}`;
      const body = `# ${title}\n\n状态：未发布草稿\n生成时间：${createdAt}\n操作者：${identity.data?.name}\n服务环境：${state.environment}\n服务读取时间：${state.checkedAt}\n\n## 数据范围\n\n本报告来自服务端当前工作区；包含待复核异常、未关闭工单与待办巡检任务，不包含全部历史资产或已关闭工单。${state.environment !== 'production' ? ' 当前为非生产环境，可能包含种子演示数据。' : ''}\n各队列分页读取，计数一致性已检查；不是数据库事务级快照。\n\n## 工作区汇总\n\n待复核：${state.counts.review}\n待派工：${state.counts.dispatch}\n未完成工单：${state.counts.orders}\n待验收：${state.counts.acceptance}\n逾期工单：${state.counts.overdue}\n待办任务：${state.counts.missions}\n\n`;
      const markdown = kind === '未完成工单清单'
        ? body + `## 未完成工单\n\n${queueMarkdown(queues.orders)}\n`
        : body + `## 待复核异常\n\n${queueMarkdown(queues.review)}\n\n## 未完成工单\n\n${queueMarkdown(queues.orders)}\n\n## 待办任务\n\n${queueMarkdown(queues.missions)}\n`;
      const report = { id: createRequestId(), title, scope: scope || '全部场站', createdAt, markdown };
      if (markdown.length >= 1_000_000) throw new Error('报告过大，请缩小场站范围后重试。');
      let archived = true;
      try { persist([report, ...reports].slice(0, 20)); } catch { archived = false; }
      downloadText(`${title}.md`, markdown); setOpen(false);
      notify('报告草稿已生成', archived ? '已下载并保留在当前账号的本机归档中，尚未发布。' : '已下载；浏览器存储空间不足或不可用，未保留本机归档。', archived ? 'success' : 'warning');
    } catch (caught) { setError(getApiErrorMessage(caught, caught instanceof Error ? caught.message : '生成失败，请重试。')); }
    finally { setBusy(false); }
  };
  return <div className="report-archive resource-section">
    <div className="resource-toolbar"><span>本机草稿 · {reports.length} / 20</span><Button variant="primary" disabled={!owner || workspace.isPending || workspace.isError} onClick={() => { setError(''); setOpen(true); }}><Plus />生成报告</Button></div>
    {workspace.isError ? <div className="resource-message" role="alert">场站范围读取失败。<Button onClick={() => void workspace.refetch()}><RefreshCw />重试</Button></div> : null}
    <div className="resource-note"><FileChartColumn /><p>草稿保留在当前浏览器，不等同于正式发布记录；清理浏览器数据前请下载留存。</p></div>
    {reports.length ? <div className="resource-table-wrap"><table className="resource-table"><thead><tr><th>报告</th><th>场站</th><th>生成时间</th><th>操作</th></tr></thead><tbody>{reports.map(report => <tr key={report.id}><td><button className="resource-record" onClick={() => setDetail(report)}>{report.title}</button><small>未发布草稿</small></td><td>{report.scope}</td><td>{new Date(report.createdAt).toLocaleString('zh-CN')}</td><td><div className="resource-row-actions"><IconButton label={`下载 ${report.title}`} onClick={() => downloadText(`${report.title}.md`, report.markdown)}><Download /></IconButton><IconButton label={`移除 ${report.title}`} onClick={() => { if (window.confirm('移除本机草稿？已经下载的文件不会被删除。')) { try { persist(reports.filter(item => item.id !== report.id)); } catch { notify('未能移除草稿', '浏览器存储不可用。', 'error'); } } }}><Trash2 /></IconButton></div></td></tr>)}</tbody></table></div>
      : <div className="resource-empty"><FileChartColumn /><h2>暂无归档草稿</h2><p>当前工作区的异常、工单和巡检任务可生成场站报告。</p></div>}
    <Drawer open={open} title="生成工作区报告" onClose={() => { if (!busy) setOpen(false); }}><form className="form-stack" onSubmit={event => { event.preventDefault(); void generate(); }}><Field label="报告内容"><select value={kind} disabled={busy} onChange={event => setKind(event.target.value)}><option>运维工作区报告</option><option>未完成工单清单</option></select></Field><Field label="场站范围"><select value={scope} disabled={busy} onChange={event => setScope(event.target.value)}><option value="">全部场站</option>{workspace.data?.sites.map(site => <option key={site}>{site}</option>)}</select></Field><Status tone="warn">未发布草稿</Status>{error ? <p role="alert" className="resource-error">{error}</p> : null}<Button type="submit" variant="primary" loading={busy}><Download />生成并下载</Button></form></Drawer>
    <Drawer open={Boolean(detail)} title="报告草稿" onClose={() => setDetail(null)}>{detail ? <><Button onClick={() => downloadText(`${detail.title}.md`, detail.markdown)}><Download />下载草稿</Button><pre className="report-preview">{detail.markdown}</pre></> : null}</Drawer>
  </div>;
}
