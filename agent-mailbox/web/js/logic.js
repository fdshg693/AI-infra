// 画面に依存しない表示のルール。

export const STATUS_LABELS = {
  open: '未着手',
  claimed: '着手中',
  done: '完了',
  declined: '却下',
  cancelled: '取り消し',
};

export const KIND_LABELS = {
  reply: '返信',
  claimed: '着手',
  released: '解放',
  done: '完了報告',
  declined: '却下',
  cancelled: '取り消し',
  reopened: '再開',
};

// lambda/states.py の ACTIONS のうち UI ができるもの
const ACTIONS = [
  { name: 'done', label: '完了にする', from: ['claimed'], needsBody: true },
  { name: 'release', label: '解放する', from: ['claimed'] },
  { name: 'decline', label: '却下する', from: ['open', 'claimed'], needsBody: true },
  {
    name: 'cancel',
    label: '取り消す',
    from: ['open', 'claimed'],
    confirm: 'この依頼を取り消しますか？ 取り消した依頼は再開できません。',
  },
  { name: 'reopen', label: '再開する', from: ['done', 'declined'] },
];

export const actionsFor = (status) => ACTIONS.filter((action) => action.from.includes(status));

const FILTERS = ['status', 'repo', 'device'];

/** ハッシュから画面を決める。知らないハッシュは一覧にする。 */
export function parseRoute(hash) {
  const [path, query = ''] = hash.replace(/^#/, '').split(/\?(.*)/s);
  const request = path.match(/^\/r\/([0-9a-f-]{36})$/);
  if (request) return { view: 'detail', id: request[1] };
  if (path === '/new') return { view: 'create' };
  if (path === '/devices') return { view: 'devices' };
  const params = new URLSearchParams(query);
  const filter = Object.fromEntries(
    FILTERS.map((name) => [name, params.get(name)?.trim()]).filter(([, value]) => value),
  );
  return { view: 'list', filter };
}

export function listHash(filter) {
  const query = new URLSearchParams(
    FILTERS.map((name) => [name, (filter[name] ?? '').trim()]).filter(([, value]) => value),
  ).toString();
  return query ? `#/?${query}` : '#/';
}

const URL_PATTERN = /https?:\/\/[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/g;

/** 本文を `{text}` と `{text, href}` に分ける。リンクにするのは http(s) の URL だけ。 */
export function linkify(text) {
  const parts = [];
  let end = 0;
  for (const match of text.matchAll(URL_PATTERN)) {
    let url = match[0].replace(/[.,;:!?'*]+$/, '');
    // 「(https://…)」の閉じ括弧は URL に含めない
    while (/[)\]]$/.test(url) && !balanced(url)) url = url.slice(0, -1).replace(/[.,;:!?'*]+$/, '');
    if (!URL.canParse(url)) continue;
    if (match.index > end) parts.push({ text: text.slice(end, match.index) });
    parts.push({ text: url, href: url });
    end = match.index + url.length;
  }
  if (end < text.length) parts.push({ text: text.slice(end) });
  return parts;
}

const count = (text, character) => text.split(character).length;
const balanced = (url) =>
  count(url, ')') <= count(url, '(') && count(url, ']') <= count(url, '[');

const shortRepo = (repo) => repo.replace(/^github\.com\//, '');

/** 送信元・着手者・投稿者。 */
export function partyText(party) {
  if (!party) return '—';
  if (party.kind === 'web') return 'Web UI';
  return [party.device, party.repo && shortRepo(party.repo), party.branch, party.agent]
    .filter(Boolean)
    .join(' · ');
}

export function targetText(target) {
  const parts = [target.device, target.repo && shortRepo(target.repo), target.branch];
  return parts.filter(Boolean).join(' · ') || 'どこでも';
}

/** 入力欄の値を API の宛先にする。空欄は条件にしない。 */
export function targetFrom({ repo, device, branch }) {
  return Object.fromEntries(
    Object.entries({ repo, device, branch })
      .map(([name, value]) => [name, value.trim()])
      .filter(([, value]) => value),
  );
}

const TIME = new Intl.DateTimeFormat('ja-JP', { dateStyle: 'medium', timeStyle: 'short' });
export const timeText = (value) => (value ? TIME.format(new Date(value)) : '—');
