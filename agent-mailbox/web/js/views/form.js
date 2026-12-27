// 件名・本文・宛先・受信可能時刻の入力欄。作成と編集で使い、宛先と時刻は返信でも使う。

import { field, h } from '../dom.js';
import { AUDIENCE_LABELS, targetFrom, timeFromInput, timeToInput } from '../logic.js';

/** `devices` は端末の一覧を返す Promise。届く前でも、届かなくても入力できる。 */
export function targetFields(target, devices, legend) {
  // 欄の無い条件も、編集で落とさずに送り直す
  const { audience: _a, repo: _r, device: _d, branch: _b, folder: _f, path: _p, ...others } = target;
  const audience = h(
    'select',
    { name: 'audience' },
    h('option', { value: '' }, '指定しない'),
    Object.entries(AUDIENCE_LABELS).map(([value, label]) => h('option', { value }, label)),
  );
  const text = (name, placeholder) =>
    h('input', { name, placeholder, autocapitalize: 'none', spellcheck: 'false' });
  const repo = text('repo', 'owner/name');
  const branch = text('branch');
  const folder = text('folder');
  const path = text('path');
  const device = h('select', { name: 'device' }, h('option', { value: '' }, '指定しない'));
  const addDevice = (name) => device.append(h('option', { value: name }, name));

  audience.value = target.audience ?? '';
  repo.value = target.repo ?? '';
  branch.value = target.branch ?? '';
  folder.value = target.folder ?? '';
  path.value = target.path ?? '';
  if (target.device) {
    addDevice(target.device);
    device.value = target.device;
  }
  const hint = h('small', {});
  devices.then(
    (list) =>
      list
        .filter((item) => !item.revoked_at && item.name !== target.device)
        .forEach((item) => addDevice(item.name)),
    () => {
      hint.textContent = '端末の一覧を取得できませんでした。';
    },
  );

  const checkPath = () =>
    device.setCustomValidity(
      path.value.trim() && !device.value ? 'パスを指定するときは、端末も選んでください。' : '',
    );

  return {
    element: h(
      'fieldset',
      { oninput: checkPath },
      h('legend', {}, legend),
      field('種別', audience, '人間を選ぶと、AI には知らせず、この画面にだけ表示します。'),
      field('リポジトリ', repo),
      field('端末', device),
      hint,
      field('ブランチ', branch),
      field('フォルダ名', folder, '作業フォルダか、git のルートの名前。'),
      field('パス', path, '絶対パス。そのフォルダか、その下で作業する AI に知らせます。端末も要ります。'),
    ),
    read: () => ({
      ...others,
      ...targetFrom({
        audience: audience.value,
        repo: repo.value,
        device: device.value,
        branch: branch.value,
        folder: folder.value,
        path: path.value,
      }),
    }),
  };
}

export function timeField(initial) {
  // 年が 4 桁を超える入力を防ぐ
  const input = h('input', { name: 'not_before', type: 'datetime-local', max: '9999-12-31T23:59' });
  const shown = timeToInput(initial);
  input.value = shown;
  return {
    element: field('受信可能時刻（任意）', input, 'この時刻まで AI に知らせません。空ならすぐ知らせます。'),
    // 欄は分までなので、触っていなければ元の時刻のまま返す
    read: () => (shown && input.value === shown ? initial : timeFromInput(input.value)),
  };
}

const ISSUE_LIMIT = 100;

/** 依頼を入れるイシュー。`current` は今のイシューで、閉じていても選べるように残す。 */
export function issueField(api, current = null) {
  const select = h('select', { name: 'issue' }, h('option', { value: '' }, 'なし'));
  const add = ({ id, title }) => select.append(h('option', { value: id }, title));
  if (current) {
    add(current);
    select.value = current.id;
  }
  const hint = h('small', {});
  api.issues({ status: 'open', limit: ISSUE_LIMIT }).then(
    (page) => {
      page.issues.filter((issue) => issue.id !== current?.id).forEach(add);
      if (page.next_cursor) {
        hint.textContent = `更新の新しい ${ISSUE_LIMIT} 件だけを出しています。`;
      }
    },
    () => {
      hint.textContent = 'イシューの一覧を取得できませんでした。';
    },
  );
  return {
    elements: [field('イシュー（任意）', select), hint],
    focus: () => select.focus(),
    read: () => select.value || null,
  };
}

/** 受信可能時刻を変えられないときは `withTime` を false にするか、後から `dropTime` を呼ぶ。 */
export function requestFields(initial, devices, { withTime = true } = {}) {
  const title = h('input', { name: 'title', required: true, maxlength: 200, autocomplete: 'off' });
  const body = h('textarea', { name: 'body', required: true, rows: 10 });
  const target = targetFields(
    initial.target ?? {},
    devices,
    '宛先（すべて任意。空ならどの環境でも受けられます）',
  );
  let notBefore = withTime ? timeField(initial.not_before) : null;
  title.value = initial.title ?? '';
  body.value = initial.body ?? '';

  return {
    elements: [
      field('件名', title),
      field('本文', body, '受け手は会話を知りません。目的・対象のブランチ・期待する結果を書いてください。'),
      target.element,
      notBefore?.element,
    ],
    focus: () => title.focus(),
    dropTime: () => {
      notBefore?.element.remove();
      notBefore = null;
    },
    read: () => ({
      title: title.value.trim(),
      body: body.value.trim(),
      target: target.read(),
      ...(notBefore && { not_before: notBefore.read() }),
    }),
  };
}
