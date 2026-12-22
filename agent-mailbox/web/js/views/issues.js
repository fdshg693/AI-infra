import { idPerContent } from '../api.js';
import { errorText, field, h, issueBadge, time, whileDisabled } from '../dom.js';
import { partyText } from '../logic.js';
import { pagedList } from './list.js';

export function issuesView({ api, root, alive, go, report, route }) {
  const { elements, load } = pagedList({
    fetchPage: async (page) => {
      const { issues, next_cursor } = await api.issues({ status: route.status, ...page });
      return { items: issues, next_cursor };
    },
    row,
    empty: 'イシューはありません。',
    alive,
    report,
  });
  const status = h(
    'select',
    { name: 'status' },
    h('option', { value: 'open' }, '開いている'),
    h('option', { value: 'closed' }, '閉じた'),
    h('option', { value: 'open,closed' }, 'すべて'),
  );
  status.value = route.status;
  status.addEventListener('change', () =>
    go(`#/issues?${new URLSearchParams({ status: status.value })}`),
  );

  root.replaceChildren(
    h(
      'div',
      { class: 'heading' },
      h('h1', {}, 'イシュー'),
      h('a', { class: 'button primary', href: '#/issues/new' }, '新しいイシュー'),
    ),
    h('div', { class: 'filter' }, field('状態', status)),
    ...elements,
  );
  load();
  return { refresh: () => load() };
}

const row = (issue) =>
  h(
    'li',
    {},
    h(
      'a',
      { href: `#/i/${issue.id}`, class: 'request' },
      h('span', { class: 'request-title' }, issueBadge(issue), h('strong', {}, issue.title)),
      h(
        'span',
        { class: 'meta' },
        h('span', {}, `作成: ${partyText(issue.sender)}`),
        h('span', {}, '更新: ', time(issue.updated_at)),
      ),
    ),
  );

export function createIssueView({ api, root, alive, go, report }) {
  const fields = issueFields({});
  const ids = idPerContent();
  const message = h('div');
  const form = h(
    'form',
    { class: 'card', onsubmit: submit },
    fields.elements,
    message,
    h(
      'div',
      { class: 'buttons' },
      h('button', { class: 'primary' }, '作る'),
      h('a', { class: 'button', href: '#/issues' }, 'やめる'),
    ),
  );
  root.replaceChildren(h('h1', {}, '新しいイシュー'), form);
  fields.focus();

  function submit(event) {
    event.preventDefault();
    message.replaceChildren();
    whileDisabled(form, async () => {
      const content = fields.read();
      const { issue } = await api.createIssue({ id: ids.of(content), ...content });
      if (alive()) go(`#/i/${issue.id}`);
    }).catch((error) => alive() && !report(error) && message.replaceChildren(errorText(error)));
  }
  // 入力中の画面は、戻ってきても取り直さない
  return {};
}

/** 件名と本文。作成と編集で使う。 */
export function issueFields(initial) {
  const title = h('input', { name: 'title', required: true, maxlength: 200, autocomplete: 'off' });
  const body = h('textarea', { name: 'body', rows: 6 });
  title.value = initial.title ?? '';
  body.value = initial.body ?? '';
  return {
    elements: [field('件名', title), field('本文（任意）', body)],
    focus: () => title.focus(),
    read: () => ({ title: title.value.trim(), body: body.value.trim() }),
  };
}
