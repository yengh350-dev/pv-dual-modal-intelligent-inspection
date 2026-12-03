import type { Workspace, WorkspaceItem } from './workspace';

export interface ArchivedReport {
  id: string; title: string; scope: string; createdAt: string; markdown: string;
}

export function readReportArchive(raw: string | null): ArchivedReport[] {
  try {
    const parsed: unknown = JSON.parse(raw ?? '[]');
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is ArchivedReport => item && typeof item === 'object'
      && ['id', 'title', 'scope', 'createdAt', 'markdown'].every(key => typeof item[key] === 'string')
      && item.markdown.length < 1_000_000).slice(0, 20);
  } catch { return []; }
}

// Read each full queue; refuse a partial report if counts move while paging.
export async function collectReportQueues(read: (queue: 'review' | 'orders' | 'missions', page: number) => Promise<Workspace>) {
  const queues: Record<string, WorkspaceItem[]> = {};
  let first: Workspace | undefined;
  for (const queue of ['review', 'orders', 'missions'] as const) {
    const items: WorkspaceItem[] = [];
    let total: number | undefined;
    for (let page = 1; page <= 100; page++) {
      const response = await read(queue, page);
      first ??= response;
      if (total !== undefined && total !== response.total) throw new Error('队列在导出期间发生变化，请重新生成。');
      total = response.total;
      items.push(...response.items);
      if (items.length >= total) break;
      if (!response.items.length || page === 100) throw new Error('数据未完整读取，未生成报告。');
    }
    if (items.length !== total || new Set(items.map(item => item.id)).size !== items.length) throw new Error('队列读取不一致，请重新生成。');
    queues[queue] = items;
  }
  const last = await read('review', 1);
  if (JSON.stringify(first!.counts) !== JSON.stringify(last.counts)) throw new Error('工作区状态已变化，请重新生成。');
  return { workspace: last, queues };
}

const escapeCell = (text: string | null) => (text ?? '未记录').replace(/\|/g, '\\|').replace(/[\r\n]/g, ' ');
export function queueMarkdown(items: WorkspaceItem[]) {
  if (!items.length) return '本范围暂无记录。';
  return ['| 编号 | 内容 | 位置 | 状态 | 负责人 | 截止时间 |', '| --- | --- | --- | --- | --- | --- |',
    ...items.map(item => `| ${[item.id, item.title, item.location, item.status, item.owner, item.dueAt].map(escapeCell).join(' | ')} |`)].join('\n');
}
