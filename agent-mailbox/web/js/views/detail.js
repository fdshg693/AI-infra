import { idPerContent } from '../api.js';
import {
  bodyText,
  errorText,
  facts,
  field,
  h,
  statusBadges,
  time,
  whileDisabled,
} from '../dom.js';
import {
  actionsFor,
  answerTarget,
  canDelete,
  deleteMessageText,
  editableFields,
  hidesText,
  KIND_LABELS,
  messageToRead,
  omittedTargetText,
  partyText,
  REPLY,
  STATUS_LABELS,
  targetText,
  timeFromInput,
} from '../logic.js';
import { issueField, requestFields, targetFields, timeField } from './form.js';

export function detailView({ api, root, alive, go, report, route, changed }) {
  const { id } = route;
  const head = h('section', { class: 'card' }, h('p', { class: 'muted' }, '読み込み中…'));
  const issueCard = h('section', { class: 'card', hidden: true });
  const hiding = hidingCard({ snooze, undo, fail: (place, error) => fail(place, error) });
  const thread = h('ol', { class: 'thread' });
  const buttons = h('div', { class: 'buttons' });
  const message = h('div');
  const text = h('textarea', { name: 'message', rows: 5 });
  const addressing = addressingFields(() => api.devices().then((result) => result.devices));
  const ids = idPerContent();
  const snoozeIds = idPerContent();
  const readIds = new Set(); // この画面で既読にしたメッセージ
  const cards = new Map(); // メッセージの ID ごとの {element, notice}
  const editingMessages = new Set();
  let request = null;
  let messages = [];
  let answer = null; // 質問への返信の宛先。下の説明に出したものを、そのまま送る
  let issue = null; // 属するイシュー。{id, title, missing}
  let editing = false;
  let editingIssue = false;
  let latest = 0;

  const composer = h(
    'form',
    { class: 'card', hidden: true, onsubmit: (event) => event.preventDefault() },
    field('メッセージ', text, '完了と却下には、結果や理由が必要です。'),
    addressing.elements,
    message,
    buttons,
  );
  root.replaceChildren(
    h('p', {}, h('a', { href: '#/' }, '← 一覧')),
    head,
    issueCard,
    hiding.element,
    thread,
    composer,
  );

  const fail = (place, error) => {
    if (alive() && !report(error)) place.replaceChildren(errorText(error));
  };

  async function load() {
    const turn = ++latest;
    try {
      const detail = await api.detail(id);
      if (!alive() || turn !== latest) return;
      ({ request, messages } = detail);
      // 入力中の欄は作り直さない。編集中の食い違いは保存のときに分かる
      if (!editing) renderHead();
      renderThread();
      renderButtons();
      hiding.show(detail.hidden, request.status === 'claimed');
      answer = answerTarget(request, messages);
      addressing.explain(omittedTargetText(request, answer));
      composer.hidden = false;
      loadIssue();
      await markRead(detail.notice_message_id);
    } catch (error) {
      if (turn !== latest) return;
      if (!request) fail(head, error);
      else fail(message, error);
    }
  }

  async function markRead(noticeId) {
    const item = messageToRead(messages, noticeId);
    if (!item || readIds.has(item.id)) return;
    const result = await api.markRead(id, [item.id]);
    // 時刻付きで 0 件なら、サーバーの時計ではまだ時刻前かもしれない。次の取り直しで送り直す
    if (result.read || !item.not_before) readIds.add(item.id);
    if (result.read) changed();
  }

  function renderHead() {
    head.replaceChildren(
      h(
        'div',
        { class: 'heading' },
        h('h1', {}, request.title),
        h('span', { class: 'badges' }, statusBadges(request)),
      ),
      facts(
        [
          ['宛先', targetText(request.target)],
          request.not_before && ['受信可能', time(request.not_before)],
          ['送信', [partyText(request.sender), ' · ', time(request.created_at)]],
          request.claimer && [
            '着手',
            [partyText(request.claimer), ' · ', time(request.claimer.claimed_at)],
          ],
          request.expires_at && [
            '自動削除',
            time(new Date(request.expires_at * 1000).toISOString()),
          ],
        ].filter(Boolean),
      ),
      bodyText(request.body),
      h(
        'div',
        { class: 'buttons' },
        h('button', { type: 'button', onclick: () => edit(request) }, '編集'),
        h('button', { type: 'button', class: 'danger', onclick: remove }, '削除'),
      ),
    );
  }

  /** 依頼の応答にイシューの件名は無いので、イシューが変わったときだけ読み足す。 */
  async function loadIssue() {
    const wanted = request.issue_id;
    if ((issue?.id ?? null) !== wanted) {
      issue = wanted && { id: wanted, title: `イシュー ${wanted.slice(0, 8)}` };
    }
    renderIssue();
    if (!wanted || issue.loaded) return;
    try {
      const found = (await api.issue(wanted)).issue;
      if (issue?.id === wanted) issue = { id: wanted, title: found.title, loaded: true };
    } catch (error) {
      // イシューの削除が途中で止まると、消えたイシューを指したまま残る
      if (error.status === 404 && issue?.id === wanted) {
        issue = { id: wanted, title: '削除済みのイシュー', missing: true, loaded: true };
      } else if (alive()) report(error);
    }
    if (alive()) renderIssue();
  }

  function renderIssue() {
    if (editingIssue) return;
    let name = h('span', { class: 'muted' }, 'なし');
    if (issue?.missing) name = h('span', { class: 'muted' }, issue.title);
    else if (issue) name = h('a', { href: `#/i/${issue.id}` }, issue.title);
    issueCard.replaceChildren(
      h(
        'div',
        { class: 'heading' },
        h('span', { class: 'issue-name' }, 'イシュー: ', name),
        h('button', { type: 'button', onclick: editIssue }, '変更'),
      ),
    );
    issueCard.hidden = false;
  }

  function editIssue() {
    editingIssue = true;
    const before = request.issue_id;
    const choice = issueField(api, issue);
    const notice = h('div');
    const close = () => {
      editingIssue = false;
      renderIssue();
    };
    const form = h(
      'form',
      {
        onsubmit: (event) => {
          event.preventDefault();
          notice.replaceChildren();
          const issueId = choice.read();
          if (issueId === before) return close();
          whileDisabled(form, async () => {
            await api.setIssue(id, issueId);
            editingIssue = false;
            if (alive()) await load();
          }).catch((error) => fail(notice, error));
        },
      },
      choice.elements,
      notice,
      h(
        'div',
        { class: 'buttons' },
        h('button', { class: 'primary' }, '保存'),
        h('button', { type: 'button', onclick: close }, 'やめる'),
      ),
    );
    issueCard.replaceChildren(form);
    choice.focus();
  }

  /** 編集中のメッセージの要素には触らず、ほかだけを新しくする。 */
  function renderThread() {
    const ids = new Set(messages.map((item) => item.id));
    for (const [messageId, card] of cards) {
      if (ids.has(messageId) || editingMessages.has(messageId)) continue;
      card.element.remove();
      cards.delete(messageId);
    }
    for (const item of messages) {
      if (editingMessages.has(item.id)) continue;
      const card = messageCard(item);
      const old = cards.get(item.id);
      if (old) old.element.replaceWith(card.element);
      else thread.append(card.element);
      cards.set(item.id, card);
    }
  }

  function messageCard(item) {
    const notice = h('div');
    const element = h(
      'li',
      { class: item.author.kind === 'web' ? 'card mine' : 'card' },
      h(
        'p',
        { class: 'meta' },
        h('span', { class: 'badge' }, KIND_LABELS[item.kind] ?? item.kind),
        h('span', {}, partyText(item.author)),
        time(item.created_at),
        item.target && h('span', {}, `宛先: ${targetText(item.target)}`),
        item.not_before && h('span', {}, '受信可能: ', time(item.not_before)),
        item.until && h('span', {}, '期限: ', time(item.until)),
        item.edited_at && h('span', {}, '編集済み: ', time(item.edited_at)),
      ),
      item.body && bodyText(item.body),
      notice,
      h(
        'div',
        { class: 'buttons message-actions' },
        h('button', { type: 'button', onclick: () => editMessage(item) }, '編集'),
        canDelete(item, messages, request) &&
          h(
            'button',
            { type: 'button', class: 'danger', onclick: () => removeMessage(item) },
            '削除',
          ),
      ),
    );
    return { element, notice };
  }

  function removeMessage(item) {
    if (!confirm(deleteMessageText(item.kind))) return;
    whileDisabled(cards.get(item.id).element, async () => {
      await api.removeMessage(id, item.id, request.version);
      changed();
      if (alive()) await load();
    }).catch(async (error) => {
      // 最新を出してから知らせる。取り直しでカードが変わるので、置き場所はその後に決める
      if (error.status === 409 && alive()) await load();
      fail(cards.get(item.id)?.notice ?? message, error);
    });
  }

  function editMessage(base) {
    editingMessages.add(base.id);
    let { version } = request;
    const can = editableFields(base.kind);
    const body = h('textarea', { name: 'body', rows: 6, required: Boolean(base.body) || !can.target });
    body.value = base.body ?? '';
    const target =
      can.target &&
      targetFields(
        base.target ?? {},
        api.devices().then((result) => result.devices),
        '宛先（変えてすべて空にすると、どこでも）',
      );
    const notBefore = can.time && timeField(base.not_before);
    const read = () => ({
      body: body.value.trim(),
      ...(target && { target: target.read() }),
      ...(notBefore && { not_before: notBefore.read() }),
    });
    const initial = read();
    // 宛先か時刻を送ると知らせ直しになるので、変えた項目だけを送る
    const changes = () =>
      Object.fromEntries(
        Object.entries(read()).filter(
          ([name, value]) => JSON.stringify(value) !== JSON.stringify(initial[name]),
        ),
      );
    const fieldNames = can.time ? '宛先か受信可能時刻' : '宛先';
    const tellsAgain = messages.at(-1)?.id === base.id && base.kind !== 'released';
    const notice = h('div');
    const save = h('button', { class: 'primary' }, '保存');
    const close = () => {
      editingMessages.delete(base.id);
      renderThread();
    };
    const form = h(
      'form',
      {
        onsubmit: (event) => {
          event.preventDefault();
          notice.replaceChildren();
          const edited = changes();
          if (!Object.keys(edited).length) return close();
          whileDisabled(form, () => api.editMessage(id, base.id, { version, ...edited })).then(
            () => {
              changed();
              if (!alive()) return;
              editingMessages.delete(base.id);
              readIds.delete(base.id); // 知らせ直しになっていれば、もう一度既読にする
              load();
            },
            async (error) => {
              fail(notice, error);
              if (!error.latest || !alive()) return;
              // 入力は残し、最新の内容を並べて見せる。次の保存は、それを見たうえでの上書きになる
              version = error.latest.version;
              await load();
              const now = messages.find((item) => item.id === base.id);
              save.disabled = !now;
              save.textContent = '入力した内容で上書きする';
              notice.append(
                now ? latestMessage(now) : h('p', {}, 'このメッセージは削除されています。'),
              );
            },
          );
        },
      },
      h('h2', {}, `${KIND_LABELS[base.kind] ?? base.kind}を編集`),
      field('メッセージ', body),
      target && target.element,
      notBefore && notBefore.element,
      can.target &&
        h(
          'p',
          { class: 'muted' },
          tellsAgain
            ? `${fieldNames}を変えると、未読として知らせ直します。`
            : `${fieldNames}を変えても、記録が直るだけで、知らせ直しません。`,
        ),
      notice,
      h(
        'div',
        { class: 'buttons' },
        save,
        h('button', { type: 'button', onclick: close }, 'やめる'),
      ),
    );
    const element = h('li', { class: 'card' }, form);
    cards.get(base.id).element.replaceWith(element);
    cards.set(base.id, { element, notice });
    body.focus();
  }

  function renderButtons() {
    buttons.replaceChildren(
      ...[REPLY, ...actionsFor(request.status)].map((action) =>
        h(
          'button',
          {
            type: 'button',
            class: action === REPLY && 'primary',
            onclick: () => write(action),
          },
          action.label,
        ),
      ),
    );
  }

  function write(action) {
    const body = text.value.trim();
    message.replaceChildren();
    if (action.needsBody && !body) {
      message.replaceChildren(errorText(new Error('メッセージを入力してください。')));
      text.focus();
      return;
    }
    const extra = addressing.read();
    const problem =
      (!extra && addressing.problem()) ||
      (extra.target && !action.takesTarget && `「${action.label}」では宛先を指定できません。`) ||
      (extra.not_before &&
        !action.takesTime &&
        `「${action.label}」では受信可能時刻を指定できません。`);
    if (problem) {
      message.replaceChildren(errorText(new Error(problem)));
      addressing.open();
      return;
    }
    if (action.confirm && !confirm(action.confirm)) return;
    const addressed = action === REPLY && answer ? { target: answer, ...extra } : extra;
    whileDisabled(composer, async () => {
      await api.write(id, action.name, {
        message_id: ids.of([action.name, body, addressed]),
        body,
        ...addressed,
      });
      ids.sent();
      changed();
      addressing.clear(extra);
      if (text.value.trim() === body) text.value = '';
      if (alive()) await load();
    }).catch((error) => {
      fail(message, error);
      // 状態が変わっていたら、今できる操作を出し直す。エラーの表示は残る
      if (error.status === 409 && alive()) load();
    });
  }

  /** 見ていた内容の番号を送る。その後に付いた返信を、知らせないまま隠さないため。 */
  async function snooze(content) {
    const { version, message_count } = request;
    try {
      await api.snooze(id, {
        message_id: snoozeIds.of(content),
        ...content,
        version,
        message_count,
      });
    } catch (error) {
      if (error.status === 409 && alive()) load();
      throw error;
    }
    snoozeIds.sent();
    changed();
    if (alive()) await load();
  }

  async function undo(scope) {
    await api.undoDismiss(id, scope);
    changed();
    if (alive()) await load();
  }

  function remove() {
    if (!confirm('この依頼とやり取りを削除しますか？ 元に戻せません。')) return;
    whileDisabled(head, async () => {
      await api.remove(id);
      if (alive()) go('#/');
    }).catch((error) => fail(message, error));
  }

  function edit(base) {
    editing = true;
    let version = base.version;
    const fields = requestFields(
      base,
      api.devices().then((result) => result.devices),
      { withTime: base.status === 'open' },
    );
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
          whileDisabled(form, () => api.edit(id, { version, ...fields.read() })).then(
            () => {
              changed();
              if (!alive()) return;
              editing = false;
              load();
            },
            (error) => {
              fail(notice, error);
              if (!error.latest || !alive()) return;
              // 入力は残し、最新の内容を並べて見せる。次の保存は、それを見たうえでの上書きになる
              version = error.latest.version;
              if (error.latest.status !== 'open') fields.dropTime();
              save.textContent = '入力した内容で上書きする';
              notice.append(latestContent(error.latest));
              load();
            },
          );
        },
      },
      h('h1', {}, '依頼を編集'),
      fields.elements,
      base.status !== 'open' &&
        h('p', { class: 'muted' }, '宛先を変えても、着手者と、知らせる相手は変わりません。'),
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

/** 返信などの宛先と受信可能時刻。閉じておき、初めて開いたときに端末の一覧を取る。 */
function addressingFields(devices) {
  const label = h('summary');
  const hint = h('p', { class: 'muted' });
  const inputs = h('div', { class: 'addressing' });
  const details = h('details', { ontoggle: fill, oninput: summarize }, label, inputs);
  let fields = null;

  function fill() {
    if (!details.open || fields) return;
    fields = {
      target: targetFields({}, devices(), '宛先（指定すると、省いたときの届け先の代わりになります）'),
      time: timeField(null),
    };
    inputs.replaceChildren(fields.target.element, fields.time.element);
  }

  const invalid = () =>
    [...inputs.querySelectorAll('input, select')].find((input) => !input.validity.valid);

  /** 指定したものだけを返す。空の宛先は「どこでも」になるので送らない。入力が足りなければ null。 */
  function read() {
    if (!fields) return {};
    if (invalid()) return null;
    const target = fields.target.read();
    const notBefore = fields.time.read();
    return {
      ...(Object.keys(target).length && { target }),
      ...(notBefore && { not_before: notBefore }),
    };
  }

  // 閉じていても、指定が残っていることが分かるようにする
  function summarize() {
    const extra = read();
    const given = !extra || Object.keys(extra).length > 0;
    label.textContent = `宛先と受信可能時刻（${given ? '指定あり' : '任意'}）`;
  }

  summarize();
  return {
    elements: [hint, details],
    read,
    /** `read` が null のときの理由。 */
    problem: () =>
      invalid().validity.customError
        ? invalid().validationMessage
        : '受信可能時刻を最後まで入力するか、空にしてください。',
    explain: (text) => {
      hint.textContent = text;
    },
    open: () => {
      details.open = true;
    },
    /** 送った内容のままなら空に戻す。送る間に直した入力は残す。 */
    clear: (sent) => {
      if (JSON.stringify(read()) !== JSON.stringify(sent)) return;
      fields = null;
      inputs.replaceChildren();
      details.open = false;
      summarize();
    },
  };
}

/** 通知を止めている環境の一覧と、着手中の依頼の後回し。取り直しで、後回しの入力は消さない。 */
function hidingCard({ snooze, undo, fail }) {
  const list = h('ul', { class: 'hiding' });
  const undoNotice = h('div');
  const until = h('input', {
    name: 'until',
    type: 'datetime-local',
    max: '9999-12-31T23:59',
    required: true,
  });
  const note = h('textarea', { name: 'note', rows: 2 });
  const notice = h('div');
  const form = h(
    'form',
    { onsubmit: submit },
    field('期限', until, 'この時刻まで、着手した環境に知らせません。着手者と宛先は変わりません。'),
    field('メモ（任意）', note),
    notice,
    h('div', { class: 'buttons' }, h('button', { class: 'primary' }, '後回しにする')),
  );
  const details = h('details', {}, h('summary', {}, 'この依頼を後回しにする'), form);
  const element = h('section', { class: 'card', hidden: true }, list, undoNotice, details);

  function submit(event) {
    event.preventDefault();
    notice.replaceChildren();
    const content = { until: timeFromInput(until.value), body: note.value.trim() };
    if (new Date(content.until) <= new Date()) {
      notice.replaceChildren(errorText(new Error('期限には、これからの時刻を入れてください。')));
      return;
    }
    whileDisabled(form, async () => {
      await snooze(content);
      form.reset();
      details.open = false;
    }).catch((error) => fail(notice, error));
  }

  function row({ scope, hides, until: end, by }) {
    const button = h('button', { type: 'button' }, 'また知らせる');
    const item = h(
      'li',
      {},
      h(
        'div',
        {},
        h('strong', {}, targetText(scope)),
        h(
          'p',
          { class: 'meta' },
          h('span', {}, `止めているもの: ${hidesText(hides)}`),
          h('span', {}, '期限: ', end ? time(end) : 'なし'),
          h('span', {}, `操作: ${partyText(by)}`),
        ),
      ),
      button,
    );
    button.addEventListener('click', () => {
      undoNotice.replaceChildren();
      whileDisabled(item, () => undo(scope)).catch((error) => fail(undoNotice, error));
    });
    return item;
  }

  return {
    element,
    show(records, canSnooze) {
      list.replaceChildren(
        ...(records.length ? [h('li', {}, h('h2', {}, 'この環境では通知を止めています'))] : []),
        ...records.map(row),
      );
      details.hidden = !canSnooze;
      element.hidden = !records.length && !canSnooze;
    },
  };
}

const latestContent = (request) =>
  h(
    'section',
    { class: 'latest' },
    h('h2', {}, `最新の内容（${STATUS_LABELS[request.status]}）`),
    facts([
      ['件名', request.title],
      ['宛先', targetText(request.target)],
      ['受信可能', request.not_before ? time(request.not_before) : 'すぐ'],
    ]),
    bodyText(request.body),
  );

const latestMessage = (item) =>
  h(
    'section',
    { class: 'latest' },
    h('h2', {}, '最新の内容'),
    facts([
      ['宛先', item.target ? targetText(item.target) : '—'],
      ['受信可能', item.not_before ? time(item.not_before) : 'すぐ'],
    ]),
    bodyText(item.body ?? ''),
  );
