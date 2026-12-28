import { errorText, field, h, statusBadges, time, whileDisabled } from '../dom.js';
import { listHash, partyText, STATUS_LABELS, targetText } from '../logic.js';

const PAGE = 50;
const MAX_LIMIT = 100;

export function listView({ api, root, alive, go, report, route }) {
  const { filter } = route;
  const { elements, load } = pagedList({
    fetchPage: async (page) => {
      const { requests, next_cursor } = await api.list({ ...filter, ...page });
      return { items: requests, next_cursor };
    },
    row: requestRow,
    empty: '依頼はありません。',
    alive,
    report,
  });

  const notice = h('div');

  root.replaceChildren(
    notice,
    h(
      'div',
      { class: 'heading' },
      h('h1', {}, '依頼'),
      h('a', { class: 'button primary', href: '#/new' }, '新しい依頼'),
    ),
    filterForm(),
    ...elements,
  );

  function filterForm() {
    const status = h(
      'select',
      { name: 'status' },
      h('option', { value: '' }, 'すべて'),
      h('option', { value: 'open,claimed' }, '未完了'),
      Object.entries(STATUS_LABELS).map(([value, label]) => h('option', { value }, label)),
    );
    const text = (name, placeholder) =>
      h('input', { name, placeholder, autocapitalize: 'none', spellcheck: 'false' });
    const repo = text('repo', 'owner/name');
    const device = text('device');
    const branch = text('branch');
    const folder = text('folder');
    status.value = filter.status ?? '';
    if (status.selectedIndex < 0) status.value = '';
    repo.value = filter.repo ?? '';
    device.value = filter.device ?? '';
    branch.value = filter.branch ?? '';
    folder.value = filter.folder ?? '';
    const apply = () =>
      go(
        listHash({
          status: status.value,
          repo: repo.value,
          device: device.value,
          branch: branch.value,
          folder: folder.value,
        }),
      );
    status.addEventListener('change', apply);
    return h(
      'form',
      {
        class: 'filter',
        onsubmit: (event) => {
          event.preventDefault();
          apply();
        },
      },
      field('状態', status),
      field('リポジトリ', repo),
      field('端末', device),
      field('ブランチ', branch),
      field('フォルダ名', folder),
      h('button', {}, '絞り込む'),
    );
  }

  function attention({ count }) {
    notice.replaceChildren(
      ...(count
        ? [h('a', { class: 'attention', href: '#/human' }, `人間宛の依頼が ${count} 件あります`)]
        : []),
    );
  }

  load();
  return { refresh: () => load(), attention };
}

/** 「さらに読み込む」付きの一覧。`fetchPage` は `{items, next_cursor}` を返す。 */
export function pagedList({ fetchPage, row, empty, alive, report }) {
  const rows = h('ul', { class: 'requests' });
  const message = h('div');
  const more = h('div', { class: 'buttons' });
  let shown = 0;
  let latest = 0; // 追い越された応答を捨てる

  async function load(cursor) {
    const turn = ++latest;
    const limit = cursor ? PAGE : Math.min(Math.max(shown, PAGE), MAX_LIMIT);
    try {
      const page = await fetchPage({ limit, ...(cursor && { cursor }) });
      if (!alive() || turn !== latest) return;
      message.replaceChildren();
      if (!cursor) {
        rows.replaceChildren();
        shown = 0;
      }
      rows.append(...page.items.map(row));
      shown += page.items.length;
      if (!shown) message.replaceChildren(h('p', { class: 'muted' }, empty));
      more.replaceChildren();
      if (page.next_cursor) {
        const next = h('button', { type: 'button' }, 'さらに読み込む');
        next.addEventListener('click', () => whileDisabled(more, () => load(page.next_cursor)));
        more.append(next);
      }
    } catch (error) {
      if (alive() && turn === latest && !report(error)) message.replaceChildren(errorText(error));
    }
  }

  return { elements: [message, rows, more], load };
}

export function requestRow(request) {
  return h(
    'li',
    {},
    h(
      'a',
      { href: `#/r/${request.id}`, class: request.unread ? 'request unread' : 'request' },
      h(
        'span',
        { class: 'request-title' },
        request.unread && h('span', { class: 'badge new' }, '未読'),
        statusBadges(request),
        h('strong', {}, request.title),
      ),
      h(
        'span',
        { class: 'meta' },
        h('span', {}, `宛先: ${targetText(request.target)}`),
        request.not_before && h('span', {}, '受信可能: ', time(request.not_before)),
        h('span', {}, `送信: ${partyText(request.sender)}`),
        request.claimer && h('span', {}, `着手: ${partyText(request.claimer)}`),
        h('span', {}, '更新: ', time(request.updated_at)),
      ),
    ),
  );
}
