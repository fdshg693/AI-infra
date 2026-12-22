import { bodyText, errorText, facts, h, issueBadge, time, whileDisabled } from '../dom.js';
import { ISSUE_STATUS_LABELS, partyText } from '../logic.js';
import { issueFields } from './issues.js';
import { requestRow } from './list.js';

export function issueView({ api, root, alive, go, report, route }) {
  const { id } = route;
  const head = h('section', { class: 'card' }, h('p', { class: 'muted' }, '読み込み中…'));
  const message = h('div');
  const count = h('h2', { hidden: true });
  const rows = h('ul', { class: 'requests' });
  let issue = null;
  let editing = false;
  let latest = 0;

  root.replaceChildren(
    h('p', {}, h('a', { href: '#/issues' }, '← イシュー一覧')),
    head,
    message,
    count,
    rows,
  );

  const fail = (place, error) => {
    if (alive() && !report(error)) place.replaceChildren(errorText(error));
  };

  async function load() {
    const turn = ++latest;
    try {
      const detail = await api.issue(id);
      if (!alive() || turn !== latest) return;
      issue = detail.issue;
      // 入力中の欄は作り直さない。編集中の食い違いは保存のときに分かる
      if (!editing) renderHead();
      count.textContent = `依頼（${detail.requests.length} 件）`;
      count.hidden = false;
      rows.replaceChildren(...detail.requests.map(requestRow));
    } catch (error) {
      if (turn === latest) fail(issue ? message : head, error);
    }
  }

  /** 失敗したら知らせ、ほかから変わっていたら最新を出し直す。 */
  function run(work) {
    message.replaceChildren();
    whileDisabled(head, work).catch((error) => {
      fail(message, error);
      if (error.status === 409 && alive()) load();
    });
  }

  function renderHead() {
    const next = issue.status === 'open' ? 'closed' : 'open';
    head.replaceChildren(
      h('div', { class: 'heading' }, h('h1', {}, issue.title), issueBadge(issue)),
      facts([
        ['作成', [partyText(issue.sender), ' · ', time(issue.created_at)]],
        ['更新', time(issue.updated_at)],
      ]),
      ...(issue.body ? [bodyText(issue.body)] : []),
      h(
        'div',
        { class: 'buttons' },
        h('button', { type: 'button', onclick: () => edit(issue) }, '編集'),
        h(
          'button',
          { type: 'button', onclick: () => setStatus(next) },
          next === 'closed' ? '閉じる' : '再開する',
        ),
        h('button', { type: 'button', class: 'danger', onclick: remove }, '削除'),
      ),
    );
  }

  function setStatus(status) {
    run(async () => {
      await api.editIssue(id, { version: issue.version, status });
      if (alive()) await load();
    });
  }

  function remove() {
    const question = 'このイシューを削除しますか？ 元に戻せません。\n属する依頼は消えず、イシューから外れます。';
    if (!confirm(question)) return;
    run(async () => {
      await api.removeIssue(id);
      if (alive()) go('#/issues');
    });
  }

  function edit(base) {
    editing = true;
    let version = base.version;
    const fields = issueFields(base);
    const notice = h('div');
    const save = h('button', { class: 'primary' }, '保存');
    const close = () => {
      editing = false;
      renderHead();
    };
    const form = h(
      'form',
      {
        onsubmit: (event) => {
          event.preventDefault();
          notice.replaceChildren();
          whileDisabled(form, () => api.editIssue(id, { version, ...fields.read() })).then(
            () => {
              if (!alive()) return;
              editing = false;
              load();
            },
            (error) => {
              fail(notice, error);
              if (!error.latest || !alive()) return;
              // 入力は残し、最新の内容を並べて見せる。次の保存は、それを見たうえでの上書きになる
              version = error.latest.version;
              save.textContent = '入力した内容で上書きする';
              notice.append(latestContent(error.latest));
              load();
            },
          );
        },
      },
      h('h1', {}, 'イシューを編集'),
      fields.elements,
      notice,
      h(
        'div',
        { class: 'buttons' },
        save,
        h('button', { type: 'button', onclick: close }, 'やめる'),
      ),
    );
    head.replaceChildren(form);
    fields.focus();
  }

  load();
  return { refresh: load };
}

const latestContent = (issue) =>
  h(
    'section',
    { class: 'latest' },
    h('h2', {}, `最新の内容（${ISSUE_STATUS_LABELS[issue.status]}）`),
    facts([['件名', issue.title]]),
    bodyText(issue.body),
  );
