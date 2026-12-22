import { idPerContent } from '../api.js';
import { errorText, h, whileDisabled } from '../dom.js';
import { issueField, requestFields } from './form.js';

export function createView({ api, root, alive, go, report }) {
  const fields = requestFields(
    {},
    api.devices().then((result) => result.devices),
  );
  const issue = issueField(api);
  const ids = idPerContent();
  const message = h('div');
  const form = h(
    'form',
    { class: 'card', onsubmit: submit },
    fields.elements,
    issue.elements,
    message,
    h(
      'div',
      { class: 'buttons' },
      h('button', { class: 'primary' }, '送る'),
      h('a', { class: 'button', href: '#/' }, 'やめる'),
    ),
  );
  root.replaceChildren(h('h1', {}, '新しい依頼'), form);
  fields.focus();

  function submit(event) {
    event.preventDefault();
    message.replaceChildren();
    whileDisabled(form, async () => {
      const issueId = issue.read();
      const content = { ...fields.read(), ...(issueId && { issue_id: issueId }) };
      const { request } = await api.create({ id: ids.of(content), ...content });
      if (alive()) go(`#/r/${request.id}`);
    }).catch((error) => alive() && !report(error) && message.replaceChildren(errorText(error)));
  }
  // 入力中の画面は、戻ってきても取り直さない
  return {};
}
