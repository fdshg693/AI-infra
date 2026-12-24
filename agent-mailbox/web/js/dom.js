// 要素を作る部品。文字列は必ずテキストとして入り、HTML として解釈されない。

import { ISSUE_STATUS_LABELS, linkify, STATUS_LABELS, timeText, waitingFor } from './logic.js';

/** 属性は文字列、`on…` は関数、真偽値は付ける／付けない。子の null と false は無視する。 */
export function h(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, '');
    else if (value !== false && value != null) element.setAttribute(name, value);
  }
  element.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
  return element;
}

export function bodyText(text) {
  return h(
    'div',
    { class: 'body' },
    linkify(text).map((part) =>
      part.href
        ? h('a', { href: part.href, target: '_blank', rel: 'noopener noreferrer' }, part.text)
        : part.text,
    ),
  );
}

export const time = (value) =>
  value ? h('time', { datetime: value }, timeText(value)) : h('span', {}, '—');

/** 依頼の状態と、「対応待ち」「受信待ち」の印。 */
export function statusBadges(request) {
  const waiting = waitingFor(request);
  return [
    waiting === 'human' && h('span', { class: 'badge waiting' }, '対応待ち'),
    waiting === 'time' && h('span', { class: 'badge' }, '受信待ち'),
    h('span', { class: `badge ${request.status}` }, STATUS_LABELS[request.status]),
  ];
}

export const issueBadge = (issue) =>
  h('span', { class: `badge ${issue.status}` }, ISSUE_STATUS_LABELS[issue.status]);

export const field = (label, control, hint) =>
  h('label', { class: 'field' }, h('span', {}, label), control, hint && h('small', {}, hint));

export const facts = (pairs) =>
  h(
    'dl',
    { class: 'facts' },
    pairs.map(([name, value]) => [h('dt', {}, name), h('dd', {}, value)]),
  );

export function errorText(error) {
  return h('p', { class: 'error', role: 'alert' }, error.message);
}

/** 処理の間ボタンを止める。二重送信を防ぐ。 */
export async function whileDisabled(container, work) {
  const buttons = [...container.querySelectorAll('button')].filter((button) => !button.disabled);
  for (const button of buttons) button.disabled = true;
  try {
    return await work();
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}
