import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import {
  actionsFor,
  answerTarget,
  canDelete,
  deleteMessageText,
  editableFields,
  groupAttention,
  hidesText,
  linkify,
  listHash,
  messageToRead,
  omittedTargetText,
  pageTitle,
  parseRoute,
  partyText,
  targetFrom,
  targetText,
  timeFromInput,
  timeToInput,
  waitingFor,
} from '../js/logic.js';

test('状態ごとの操作', () => {
  const names = (status) => actionsFor(status).map((action) => action.name);
  assert.deepEqual(names('open'), ['done', 'decline', 'cancel']);
  assert.deepEqual(names('claimed'), ['done', 'release', 'decline', 'cancel']);
  assert.deepEqual(names('done'), ['reopen']);
  assert.deepEqual(names('declined'), ['reopen']);
  assert.deepEqual(names('cancelled'), []);
});

test('ハッシュと画面', () => {
  const id = '01234567-89ab-cdef-0123-456789abcdef';
  assert.deepEqual(parseRoute(`#/r/${id}`), { view: 'detail', id });
  assert.deepEqual(parseRoute('#/r/../devices'), { view: 'list', filter: {} });
  assert.deepEqual(parseRoute(`#/i/${id}`), { view: 'issue', id });
  assert.deepEqual(parseRoute('#/issues'), { view: 'issues', status: 'open' });
  assert.deepEqual(parseRoute('#/issues?status=closed'), { view: 'issues', status: 'closed' });
  assert.deepEqual(parseRoute('#/issues?status=x'), { view: 'issues', status: 'open' });
  assert.deepEqual(parseRoute('#/issues/new'), { view: 'createIssue' });
  assert.deepEqual(parseRoute('#/human'), { view: 'human' });
  assert.deepEqual(parseRoute('#/new'), { view: 'create' });
  assert.deepEqual(parseRoute('#/devices'), { view: 'devices' });
  assert.deepEqual(parseRoute(''), { view: 'list', filter: {} });
  const filter = { status: 'open,claimed', repo: 'owner/name', branch: 'a/b', folder: '作業' };
  assert.deepEqual(parseRoute(listHash({ ...filter, device: ' ' })), { view: 'list', filter });
  assert.equal(listHash({}), '#/');
});

test('人間宛の件数と分け方', () => {
  assert.equal(pageTitle(0), 'agent-mailbox');
  assert.equal(pageTitle(3), '(3) agent-mailbox');
  const both = { id: 'a', reasons: ['waiting', 'unread'] };
  const unread = { id: 'b', reasons: ['unread'] };
  const waiting = { id: 'c', reasons: ['waiting'] };
  assert.deepEqual(groupAttention([both, unread, waiting]), {
    waiting: [both, waiting],
    unread: [unread],
  });
});

test('リンクにするのは http(s) だけで、元の文字列は変えない', () => {
  const links = (text) => {
    const parts = linkify(text);
    assert.equal(parts.map((part) => part.text).join(''), text);
    return parts.filter((part) => part.href).map((part) => part.href);
  };
  assert.deepEqual(links('見て https://a.example/x?y=1#z。続き'), ['https://a.example/x?y=1#z']);
  assert.deepEqual(links('(https://a.example/x), https://a.example/w_(b).'), [
    'https://a.example/x',
    'https://a.example/w_(b)',
  ]);
  assert.deepEqual(links('[a](http://a.example/)\nhttps://b.example'), [
    'http://a.example/',
    'https://b.example',
  ]);
  assert.deepEqual(links('javascript:alert(1) data:text/html,x file:///etc https://'), []);
  assert.deepEqual(links('<a href="https://a.example/">x</a>'), ['https://a.example/']);
  assert.deepEqual(linkify(''), []);
});

test('宛先と相手の表示', () => {
  assert.equal(targetText({}), 'どこでも');
  assert.equal(targetText({ repo: 'github.com/owner/name', branch: 'main' }), 'owner/name · main');
  assert.equal(partyText({ kind: 'web' }), 'Web UI');
  assert.equal(partyText({ kind: 'device', device: 'a', repo: null, branch: null }), 'a');
  assert.deepEqual(targetFrom({ repo: ' owner/name ', device: '', branch: ' ' }), {
    repo: 'owner/name',
  });
  assert.equal(targetText({ audience: 'human' }), '人間');
  assert.equal(targetText({ audience: 'ai', device: 'a' }), 'AI · a');
  assert.equal(targetText({ device: 'a', folder: 'w' }), 'a · フォルダ w');
  assert.equal(targetText({ device: 'a', path: '/w/a' }), 'a · /w/a');
  const party = { kind: 'device', device: 'a', repo: 'github.com/owner/name', branch: 'main' };
  assert.equal(partyText({ ...party, folder: 'Name' }), 'a · owner/name · main');
  assert.equal(partyText({ ...party, folder: 'w' }), 'a · owner/name · main · フォルダ w');
  assert.equal(partyText({ ...party, repo: null, branch: null, folder: 'w' }), 'a · フォルダ w');
  assert.equal(hidesText(['open', 'reply', 'x']), '未着手の依頼・未読の返信・x');
  const empty = { audience: '', repo: '', device: '', branch: '', folder: '', path: ' ' };
  assert.deepEqual(targetFrom(empty), {});
  assert.deepEqual(targetFrom({ ...empty, audience: 'human' }), { audience: 'human' });
});

test('時刻の入力はブラウザの時間帯で読み、UTC で送る', () => {
  assert.equal(timeFromInput(''), null);
  assert.equal(timeToInput(null), '');
  const local = '2026-12-21T09:05';
  assert.equal(timeFromInput(local), new Date(2026, 11, 21, 9, 5).toISOString());
  assert.equal(timeToInput(timeFromInput(local)), local);
  // サーバーが返す桁
  assert.equal(timeToInput(timeFromInput(local).replace('.000Z', '.000000Z')), local);
});

const now = new Date('2026-12-20T00:00:00Z');
const past = '2026-12-19T00:00:00.000000Z';
const future = '2026-12-21T00:00:00.000000Z';

test('対応待ちと受信待ち', () => {
  const waiting = (status, target, not_before = null) =>
    waitingFor({ status, target, not_before }, now);
  assert.equal(waiting('open', { audience: 'human' }), 'human');
  assert.equal(waiting('open', { audience: 'human' }, past), 'human');
  assert.equal(waiting('open', { audience: 'human' }, future), 'time');
  assert.equal(waiting('open', { audience: 'ai' }, future), 'time');
  assert.equal(waiting('open', { audience: 'ai' }), null);
  assert.equal(waiting('open', {}), null);
  assert.equal(waiting('claimed', { audience: 'human' }, future), null);
  assert.equal(waiting('done', { audience: 'human' }), null);
});

test('既読にするのは、通知が付いている、時刻が来た人間宛のメッセージだけ', () => {
  const item = (id, audience, not_before = null) => ({ id, target: { audience }, not_before });
  const read = (noticeId, ...messages) => messageToRead(messages, noticeId, now)?.id;
  assert.equal(read(null), undefined);
  assert.equal(read('a', item('a', 'human')), 'a');
  assert.equal(read('a', item('a', 'human'), item('b', 'ai')), 'a');
  // 最後のメッセージでも、通知が無ければ既読にしない
  assert.equal(read(null, item('a', 'human')), undefined);
  assert.equal(read('b', item('a', 'human')), undefined);
  assert.equal(read('a', item('a', 'ai')), undefined);
  assert.equal(read('a', item('a', 'human', future)), undefined);
  assert.equal(read('a', item('a', 'human', past)), 'a');
  assert.equal(read('a', { ...item('a'), target: null }), undefined);
});

test('種類ごとの、編集できる項目', () => {
  const both = { target: true, time: true };
  const none = { target: false, time: false };
  assert.deepEqual(editableFields('reply'), both);
  assert.deepEqual(editableFields('released'), both);
  for (const kind of ['done', 'declined']) {
    assert.deepEqual(editableFields(kind), { target: true, time: false });
  }
  for (const kind of ['claimed', 'cancelled', 'reopened', 'snoozed', '知らない種別']) {
    assert.deepEqual(editableFields(kind), none);
  }
});

test('現在の着手のメッセージだけは消せない', () => {
  const messages = ['claimed', 'released', 'claimed', 'done'].map((kind, id) => ({ id, kind }));
  const deletable = (claimer) =>
    messages.filter((item) => canDelete(item, messages, { claimer })).map((item) => item.id);
  assert.deepEqual(deletable({ device: 'a' }), [0, 1, 3]);
  assert.deepEqual(deletable(null), [0, 1, 2, 3]);
  assert.doesNotMatch(deleteMessageText('reply'), /状態/);
  assert.match(deleteMessageText('done'), /依頼の状態は戻りません/);
  assert.match(deleteMessageText('snoozed'), /通知は止まったまま/);
});

test('宛先を省いたときの届け先の説明', () => {
  const web = { kind: 'web' };
  const device = { kind: 'device', device: 'a', repo: 'github.com/owner/name', branch: 'main' };
  const other = { ...device, device: 'b' };
  const text = (request) =>
    omittedTargetText({ status: 'open', claimer: null, target: {}, ...request });
  // 依頼元が端末
  assert.match(text({ sender: device }), /返信・完了・却下は「AI · a · owner\/name」に届きます/);
  assert.match(text({ sender: device, claimer: other, status: 'claimed' }), /「AI · a · .*解放は/);
  // 自分宛のリマインド
  const own = { device: 'a', repo: device.repo };
  assert.match(text({ sender: device, target: own }), /「AI · a · .*完了と却下は誰にも知らせません/);
  assert.doesNotMatch(text({ sender: device, target: { device: 'a' } }), /知らせません/);
  assert.doesNotMatch(
    text({ sender: device, target: { ...own, audience: 'human' } }),
    /知らせません/,
  );
  assert.doesNotMatch(
    text({ sender: { ...device, folder: 'w' }, target: { ...own, folder: 'x' } }),
    /知らせません/,
  );
  // リポジトリが不明
  assert.match(text({ sender: { ...device, repo: null, folder: 'w' } }), /「AI · a · フォルダ w」/);
  // 依頼元が Web UI
  const target = { audience: 'human' };
  assert.match(text({ sender: web, target }), /返信は「人間」に届き、完了と却下は誰にも知らせません/);
  assert.match(text({ sender: web, claimer: other, status: 'claimed' }), /完了・却下は「AI · b · /);
  assert.doesNotMatch(text({ sender: web, claimer: other, status: 'done' }), /完了|解放/);
});

test('着手者の質問に答えると、質問した環境に届く', () => {
  const repo = 'github.com/owner/name';
  const sender = { kind: 'device', device: 'a', repo, branch: 'main', folder: 'name' };
  const claimer = { ...sender, device: 'b' };
  const human = { audience: 'human' };
  const web = { kind: 'web' };
  const say = (author, kind, target = null) => ({ author, kind, target });
  const claim = say(claimer, 'claimed');
  const question = say(claimer, 'reply', human);
  const request = { status: 'claimed', sender, claimer, target: {} };
  const to = (messages, changes) => answerTarget({ ...request, ...changes }, messages);
  const asker = { audience: 'ai', device: 'b', repo };

  assert.deepEqual(to([claim, question]), asker);
  // 後回し・人間の返信・依頼元の返信が間に入っても変わらない
  const between = [
    say(claimer, 'snoozed'),
    say(web, 'reply', asker),
    say(sender, 'reply', { device: 'b' }),
  ];
  assert.deepEqual(to([claim, question, ...between]), asker);
  // 質問の後に、着手者が次を書いた
  assert.equal(to([claim, question, say(claimer, 'reply', { device: 'a' })]), null);
  assert.equal(to([claim, question, say(claimer, 'done', human)]), null);
  // 質問していない、着手の前の質問、着手者がいない
  assert.equal(to([claim]), null);
  assert.equal(to([question, claim]), null);
  assert.equal(to([claim, say(sender, 'reply', human)]), null);
  assert.equal(to([claim, question], { status: 'open', claimer: null }), null);
  assert.equal(to([claim, question], { status: 'done' }), null);

  // サブモジュールの名前で着手した。書いた環境はアンブレラの名前で記録される
  const submodule = { ...claimer, repo: 'github.com/owner/sub' };
  assert.deepEqual(to([claim, question], { claimer: submodule }), {
    ...asker,
    repo: submodule.repo,
  });
  // リポジトリが不明なら、フォルダ名で見分けて届ける
  const bare = (folder) => ({ ...claimer, repo: null, branch: null, folder });
  const messages = [
    say(bare('w'), 'claimed'),
    say(bare('w'), 'reply', human),
    say(bare('x'), 'reply', { device: 'b' }),
  ];
  const place = { audience: 'ai', device: 'b', folder: 'w' };
  assert.deepEqual(to(messages, { claimer: bare('w') }), place);

  const text = omittedTargetText(request, asker);
  assert.match(text, /返信は質問した「AI · b · .*」に、完了・却下は「AI · a · .*」に届きます。解放は/);
  // 依頼元が Web UI なら、省いたときの届け先と同じ
  assert.match(omittedTargetText({ ...request, sender: web }, asker), /返信・完了・却下は「AI · b · /);
});

test('HTML として差し込む処理と、外部の読み込みが無い', () => {
  const folder = new URL('../', import.meta.url);
  const files = readdirSync(folder, { recursive: true })
    .map((name) => name.replaceAll('\\', '/'))
    .filter((name) => /\.(js|html|css)$/.test(name) && !name.startsWith('tests/'));
  assert.ok(files.includes('js/views/detail.js'));
  for (const name of files) {
    const source = readFileSync(new URL(name, folder), 'utf8');
    assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(/, name);
    assert.doesNotMatch(source, /(src|href|import|from|url)\W{1,3}(https?:)?\/\//, name);
    if (name.endsWith('.html')) assert.doesNotMatch(source, /\s(style|on\w+)=/, name);
  }
});
