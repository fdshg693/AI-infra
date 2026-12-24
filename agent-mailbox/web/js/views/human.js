import { errorText, h } from '../dom.js';
import { groupAttention } from '../logic.js';
import { requestRow } from './list.js';

/** 人間宛の依頼。内容は main.js がタブの件数と一緒に取り、`attention` に渡す。 */
export function humanView({ root, report }) {
  const message = h('div');
  const sections = h('div', { class: 'sections' }, h('p', { class: 'muted' }, '読み込み中…'));
  let loaded = false;
  root.replaceChildren(h('h1', {}, '人間宛'), message, sections);

  const section = (title, hint, requests) =>
    requests.length > 0 &&
    h(
      'section',
      { class: 'group' },
      h('h2', {}, `${title}（${requests.length} 件）`),
      h('small', {}, hint),
      h('ul', { class: 'requests' }, requests.map(requestRow)),
    );

  function attention({ requests, error }) {
    message.replaceChildren();
    if (error) {
      // 前に取れた一覧は残す
      if (!loaded) sections.replaceChildren();
      if (!report(error)) message.replaceChildren(errorText(error));
      return;
    }
    loaded = true;
    const { waiting, unread } = groupAttention(requests);
    const groups = [
      section(
        '対応待ち',
        '読んでも消えません。「完了にする」か「却下する」で閉じると消えます。',
        waiting,
      ),
      section('未読', '開くと既読になり、ここから消えます。', unread),
    ].filter(Boolean);
    if (!groups.length) groups.push(h('p', { class: 'muted' }, '人間宛の依頼はありません。'));
    sections.replaceChildren(...groups);
  }

  return { attention };
}
