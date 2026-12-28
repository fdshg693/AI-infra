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
  snoozed: '後回し',
};

export const ISSUE_STATUS_LABELS = { open: '開いている', closed: '閉じた' };

export const AUDIENCE_LABELS = { human: '人間', ai: 'AI' };

export const REPLY = {
  name: 'messages',
  label: '返信する',
  needsBody: true,
  takesTarget: true,
  takesTime: true,
};

// lambda/states.py の ACTIONS のうち UI ができるもの。takes… は TAKES_TARGET と TAKES_TIME
const ACTIONS = [
  {
    name: 'done',
    label: '完了にする',
    from: ['open', 'claimed'],
    needsBody: true,
    takesTarget: true,
  },
  { name: 'release', label: '解放する', from: ['claimed'], takesTarget: true, takesTime: true },
  {
    name: 'decline',
    label: '却下する',
    from: ['open', 'claimed'],
    needsBody: true,
    takesTarget: true,
  },
  {
    name: 'cancel',
    label: '取り消す',
    from: ['open', 'claimed'],
    confirm: 'この依頼を取り消しますか？ 取り消した依頼は再開できません。',
  },
  { name: 'reopen', label: '再開する', from: ['done', 'declined'] },
];

export const actionsFor = (status) => ACTIONS.filter((action) => action.from.includes(status));

// lambda/mailbox.py の _TARGET_KINDS と _TIME_KINDS
const TARGET_KINDS = ['reply', 'done', 'declined', 'released'];
const TIME_KINDS = ['reply', 'released'];

/** メッセージの編集で、本文のほかに変えられる項目。 */
export const editableFields = (kind) => ({
  target: TARGET_KINDS.includes(kind),
  time: TIME_KINDS.includes(kind),
});

/** 現在の着手のメッセージは消せない。着手者がいれば、最後の「着手」がそれ。 */
export function canDelete(message, messages, request) {
  if (message.kind !== 'claimed' || !request.claimer) return true;
  return messages.findLast((item) => item.kind === 'claimed')?.id !== message.id;
}

export function deleteMessageText(kind) {
  const question = 'このメッセージを削除しますか？ 元に戻せません。';
  if (kind === 'reply') return question;
  if (kind === 'snoozed') return `${question}\n通知は止まったままです。`;
  return `${question}\n依頼の状態は戻りません。`;
}

const FILTERS = ['status', 'repo', 'device', 'branch', 'folder'];

const ISSUE_FILTERS = ['open', 'closed', 'open,closed'];

/** ハッシュから画面を決める。知らないハッシュは一覧にする。 */
export function parseRoute(hash) {
  const [path, query = ''] = hash.replace(/^#/, '').split(/\?(.*)/s);
  const request = path.match(/^\/r\/([0-9a-f-]{36})$/);
  if (request) return { view: 'detail', id: request[1] };
  const issue = path.match(/^\/i\/([0-9a-f-]{36})$/);
  if (issue) return { view: 'issue', id: issue[1] };
  if (path === '/issues/new') return { view: 'createIssue' };
  if (path === '/human') return { view: 'human' };
  if (path === '/new') return { view: 'create' };
  if (path === '/devices') return { view: 'devices' };
  const params = new URLSearchParams(query);
  if (path === '/issues') {
    const status = params.get('status');
    return { view: 'issues', status: ISSUE_FILTERS.includes(status) ? status : 'open' };
  }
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

// ブランチ名と見分けられるようにする
const folderText = (folder) => `フォルダ ${folder}`;

/** 送信元・着手者・投稿者。 */
export function partyText(party) {
  if (!party) return '—';
  if (party.kind === 'web') return 'Web UI';
  const { device, repo, branch, folder, agent } = party;
  // リポジトリと同じ名前のフォルダは、書いても区別に役立たない
  const named = folder && repo?.split('/').at(-1).toLowerCase() !== folder.toLowerCase();
  return [device, repo && shortRepo(repo), branch, named && folderText(folder), agent]
    .filter(Boolean)
    .join(' · ');
}

export function targetText(target) {
  const parts = [
    AUDIENCE_LABELS[target.audience],
    target.device,
    target.repo && shortRepo(target.repo),
    target.branch,
    target.folder && folderText(target.folder),
    target.path,
  ];
  return parts.filter(Boolean).join(' · ') || 'どこでも';
}

/** 入力欄の値を API の宛先にする。空欄は条件にしない。 */
export function targetFrom(values) {
  return Object.fromEntries(
    Object.entries(values)
      .map(([name, value]) => [name, value.trim()])
      .filter(([, value]) => value),
  );
}

const HIDES_LABELS = { open: '未着手の依頼', claimed: '着手中の依頼', reply: '未読の返信' };

/** 通知を止めている環境で、隠れているもの。 */
export const hidesText = (hides) => hides.map((name) => HIDES_LABELS[name] ?? name).join('・');

const TIME = new Intl.DateTimeFormat('ja-JP', { dateStyle: 'medium', timeStyle: 'short' });
export const timeText = (value) => (value ? TIME.format(new Date(value)) : '—');

/** API の時刻を `datetime-local` の値にする。ブラウザの時間帯で、分まで。 */
export function timeToInput(value) {
  if (!value) return '';
  const date = new Date(value);
  const pad = (number, length = 2) => String(number).padStart(length, '0');
  const day = [pad(date.getFullYear(), 4), pad(date.getMonth() + 1), pad(date.getDate())].join('-');
  return `${day}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** `datetime-local` の値を API の時刻（UTC）にする。空は「すぐ」。 */
export const timeFromInput = (value) => (value ? new Date(value).toISOString() : null);

const isFuture = (value, now) => Boolean(value) && new Date(value) > now;

/** 未着手の依頼に付ける印。保存された値ではなく、今の状態から決まる。 */
export function waitingFor(request, now = new Date()) {
  if (request.status !== 'open') return null;
  if (isFuture(request.not_before, now)) return 'time';
  return request.target.audience === 'human' ? 'human' : null;
}

/** 人間宛の件数を付けた、ブラウザのタブの名前。 */
export const pageTitle = (count) => (count ? `(${count}) agent-mailbox` : 'agent-mailbox');

/** 人間宛のタブの分け方。件数と合うよう、両方に当たる依頼は「対応待ち」にだけ出す。 */
export function groupAttention(requests) {
  const isWaiting = (request) => request.reasons.includes('waiting');
  return {
    waiting: requests.filter(isWaiting),
    unread: requests.filter((request) => !isWaiting(request)),
  };
}

/** 開いたら既読になるメッセージ。`noticeId` は、サーバーが返す、通知の付いているメッセージ。 */
export function messageToRead(messages, noticeId, now = new Date()) {
  const item = messages.find(({ id }) => id === noticeId);
  return item?.target?.audience === 'human' && !isFuture(item.not_before, now) ? item : null;
}

/** 依頼元の端末が自分に宛てた依頼か。lambda/states.py の is_reminder と同じ。 */
function isReminder({ sender, target }) {
  return (
    sender.kind === 'device' &&
    target.audience !== 'human' &&
    target.device === sender.device &&
    (target.repo ?? null) === (sender.repo ?? null) &&
    (!target.branch || target.branch === sender.branch) &&
    (!target.folder || target.folder === sender.folder)
  );
}

/** 端末の環境を指す宛先。リポジトリが不明なときだけ、フォルダ名で絞る。 */
const placeOf = ({ device, repo, folder }) => ({
  audience: 'ai',
  device,
  ...(repo ? { repo } : folder && { folder }),
});

/**
 * 着手者が人間に質問したまま待っているとき、その答えの宛先。それ以外は null。
 * API は省いた宛先を依頼元とみなすので、答えるときは UI がこれを明示して送る。
 */
export function answerTarget({ status, claimer }, messages) {
  if (status !== 'claimed' || !claimer) return null;
  const start = messages.findLastIndex((item) => item.kind === 'claimed');
  if (start < 0) return null;
  // 着手者のリポジトリはサブモジュールの名前のことがある。書いた環境の名前は着手のメッセージにある
  const { author } = messages[start];
  const byClaimer = (party) =>
    party.device === claimer.device &&
    [author.repo, claimer.repo].includes(party.repo) &&
    (party.repo || !party.folder || !author.folder || party.folder === author.folder);
  const last = messages
    .slice(start)
    .findLast((item) => item.kind !== 'snoozed' && byClaimer(item.author));
  const asked = last?.kind === 'reply' && last.target?.audience === 'human';
  return asked ? placeOf(claimer) : null;
}

/**
 * Web UI から宛先を省いて書いたときの届け先。lambda/states.py の default_target と同じ。
 * `answer` は、返信で代わりに送る宛先（`answerTarget`）。
 */
export function omittedTargetText(request, answer = null) {
  const { sender, claimer, target, status } = request;
  const bySender = sender.kind === 'web';
  const party = bySender ? claimer : sender;
  let to = target;
  if (party?.kind === 'web') to = { audience: 'human' };
  else if (party) to = placeOf(party);
  const name = `「${targetText(to)}」`;
  if (!['open', 'claimed'].includes(status)) return `宛先を省くと、返信は${name}に届きます。`;
  const silent = bySender ? !claimer : isReminder(request);
  const replyName = answer ? `「${targetText(answer)}」` : name;
  const replyText = answer ? `質問した${replyName}` : name;
  let text = `宛先を省くと、返信・完了・却下は${name}に届きます。`;
  if (silent) text = `宛先を省くと、返信は${replyText}に届き、完了と却下は誰にも知らせません。`;
  else if (replyName !== name) {
    text = `宛先を省くと、返信は${replyText}に、完了・却下は${name}に届きます。`;
  }
  return status === 'claimed'
    ? `${text}解放は、今の依頼の宛先のまま未着手に戻します。`
    : text;
}
