// 件名・本文・宛先の入力欄。作成と編集で使う。

import { field, h } from '../dom.js';
import { targetFrom } from '../logic.js';

/** `devices` は端末の一覧を返す Promise。届く前でも、届かなくても入力できる。 */
export function requestFields(initial, devices) {
  const target = initial.target ?? {};
  const title = h('input', { name: 'title', required: true, maxlength: 200, autocomplete: 'off' });
  const body = h('textarea', { name: 'body', required: true, rows: 10 });
  const repo = h('input', {
    name: 'repo',
    placeholder: 'owner/name',
    autocapitalize: 'none',
    spellcheck: 'false',
  });
  const branch = h('input', { name: 'branch', autocapitalize: 'none', spellcheck: 'false' });
  const device = h('select', { name: 'device' }, h('option', { value: '' }, '指定しない'));
  const addDevice = (name) => device.append(h('option', { value: name }, name));

  title.value = initial.title ?? '';
  body.value = initial.body ?? '';
  repo.value = target.repo ?? '';
  branch.value = target.branch ?? '';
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

  return {
    elements: [
      field('件名', title),
      field('本文', body, '受け手は会話を知りません。目的・対象のブランチ・期待する結果を書いてください。'),
      h(
        'fieldset',
        {},
        h('legend', {}, '宛先（すべて任意。空ならどの環境でも受けられます）'),
        field('リポジトリ', repo),
        field('端末', device),
        hint,
        field('ブランチ', branch),
      ),
    ],
    focus: () => title.focus(),
    read: () => ({
      title: title.value.trim(),
      body: body.value.trim(),
      target: targetFrom({ repo: repo.value, device: device.value, branch: branch.value }),
    }),
  };
}
