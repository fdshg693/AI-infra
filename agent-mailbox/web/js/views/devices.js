import { errorText, facts, field, h, time, whileDisabled } from '../dom.js';

export function devicesView({ api, root, alive, report }) {
  // トークンは画面の更新で消えないように、一覧とは別の場所に出す
  const issued = h('div');
  const message = h('div');
  const list = h('ul', { class: 'devices' });
  const name = h('input', {
    name: 'name',
    required: true,
    maxlength: 40,
    pattern: '[a-z0-9][a-z0-9\\-]*',
    title: 'a-z・0-9・- の 40 文字まで',
    autocapitalize: 'none',
    autocomplete: 'off',
    spellcheck: 'false',
  });
  let latest = 0;
  const form = h(
    'form',
    {
      class: 'card inline',
      onsubmit: (event) => {
        event.preventDefault();
        run(form, async () => {
          showToken(await api.registerDevice(name.value.trim()));
          name.value = '';
        });
      },
    },
    field('新しい端末名', name, 'a-z・0-9・- の 40 文字まで'),
    h('button', { class: 'primary' }, '登録'),
  );
  root.replaceChildren(h('h1', {}, '端末'), form, issued, message, list);

  function run(container, work) {
    message.replaceChildren();
    whileDisabled(container, work)
      .then(() => alive() && load())
      .catch((error) => alive() && !report(error) && message.replaceChildren(errorText(error)));
  }

  function showToken({ device, token }) {
    const output = h('output', { class: 'token' }, token);
    const copy = h('button', { type: 'button' }, 'コピー');
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(token);
        copy.textContent = 'コピーしました';
      } catch {
        getSelection().selectAllChildren(output);
      }
    });
    issued.replaceChildren(
      h(
        'section',
        { class: 'card issued', role: 'status' },
        h('h2', {}, `${device.name} のトークン`),
        h('p', {}, 'この画面を離れると二度と表示できません。AI の会話に貼らないでください。'),
        output,
        h('p', {}, 'その端末で ', h('code', {}, 'agent-mailbox init'), ' を実行して入力します。'),
        h(
          'div',
          { class: 'buttons' },
          copy,
          h('button', { type: 'button', onclick: () => issued.replaceChildren() }, '閉じる'),
        ),
      ),
    );
  }

  function item(device) {
    const { name: deviceName } = device;
    const row = h(
      'li',
      { class: 'card' },
      h(
        'div',
        { class: 'heading' },
        h('h2', {}, deviceName),
        h(
          'span',
          { class: device.revoked_at ? 'badge cancelled' : 'badge open' },
          device.revoked_at ? '失効' : '有効',
        ),
      ),
      facts([
        ['最終利用', time(device.last_used_at)],
        ['トークン発行', time(device.token_issued_at)],
        ['登録', time(device.created_at)],
      ]),
      h(
        'div',
        { class: 'buttons' },
        h('button', { type: 'button', onclick: reissue }, 'トークンを再発行'),
        !device.revoked_at &&
          h('button', { type: 'button', class: 'danger', onclick: revoke }, '失効させる'),
      ),
    );
    function reissue() {
      const warning = device.revoked_at ? '失効した端末が再び使えるようになります。' : '今のトークンは使えなくなります。';
      if (!confirm(`${deviceName} のトークンを再発行しますか？ ${warning}`)) return;
      run(row, async () => showToken(await api.reissueToken(deviceName)));
    }
    function revoke() {
      if (!confirm(`${deviceName} を失効させますか？ この端末からは読み書きできなくなります。`)) return;
      run(row, () => api.revokeDevice(deviceName));
    }
    return row;
  }

  async function load() {
    const turn = ++latest;
    try {
      const { devices } = await api.devices();
      if (!alive() || turn !== latest) return;
      list.replaceChildren(...devices.map(item));
      if (!devices.length) list.append(h('li', { class: 'muted' }, '端末はまだありません。'));
    } catch (error) {
      if (alive() && turn === latest && !report(error)) message.replaceChildren(errorText(error));
    }
  }

  load();
  return { refresh: load };
}
