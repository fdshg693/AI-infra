import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Api, ApiError, idPerContent } from '../js/api.js';

function fakeApi(...answers) {
  const sent = [];
  const auth = { accessToken: async (rejected) => (rejected ? 'new' : 'old') };
  const fetch = async (url, options) => {
    sent.push({ url, ...options });
    const answer = answers.shift();
    if (answer instanceof Error) throw answer;
    return Response.json(answer.body ?? {}, { status: answer.status ?? 200 });
  };
  return { api: new Api(auth, { fetch, wait: async () => {} }), sent };
}

const refusal = (status, code, more) => ({
  status,
  body: { error: { code, message: 'reason' }, ...more },
});

test('401 なら 1 回だけトークンを更新して送り直す', async () => {
  const renewed = fakeApi({ status: 401 }, { body: { requests: [] } });
  assert.deepEqual(await renewed.api.list({}), { requests: [] });
  assert.equal(renewed.sent[1].headers.authorization, 'Bearer new');

  const refused = fakeApi({ status: 401 }, { status: 401 });
  await assert.rejects(refused.api.list({}), ApiError);
});

test('一時的な失敗は、同じ内容を 2 回まで送り直す', async () => {
  const { api, sent } = fakeApi(new TypeError(), { status: 503 }, {});
  await api.create({ id: 'a' });
  assert.equal(sent.length, 3);
  assert.equal(sent[2].body, sent[0].body);

  const down = fakeApi({ status: 503 }, { status: 503 }, { status: 503 });
  await assert.rejects(down.api.detail('a'), ApiError);
  const offline = fakeApi(new TypeError(), new TypeError(), new TypeError());
  await assert.rejects(offline.api.detail('a'), /通信できません/);
});

test('繰り返すと結果が変わる操作は、断られたと分かる 429 だけ送り直す', async () => {
  const limited = fakeApi({ status: 429 }, {});
  await limited.api.registerDevice('a');
  assert.equal(limited.sent.length, 2);
  for (const answer of [new TypeError(), { status: 503 }]) {
    const { api, sent } = fakeApi(answer);
    await assert.rejects(api.registerDevice('a'));
    assert.equal(sent.length, 1);
  }
});

test('編集・削除・付け替えは自動で送り直さない', async () => {
  const calls = [
    (api) => api.editMessage('a', 'm', { version: 1, body: 'b' }),
    (api) => api.removeMessage('a', 'm', 1),
    (api) => api.setIssue('a', null),
    (api) => api.editIssue('i', { version: 1 }),
  ];
  for (const call of calls) {
    const { api, sent } = fakeApi(new TypeError());
    await assert.rejects(call(api), /通信できません/);
    assert.equal(sent.length, 1);
  }
  const { api, sent } = fakeApi({});
  await api.setIssue('a', null);
  assert.equal(sent[0].body, '{"issue_id":null}');
});

test('後回しと、通知の停止の取り消しは送り直す', async () => {
  const scope = { device: 'a' };
  for (const [call, path, body] of [
    [(api) => api.undoDismiss('r', scope), 'dismiss', { undo: true, scope }],
    [(api) => api.snooze('r', { message_id: 'm' }), 'snooze', { message_id: 'm' }],
  ]) {
    const { api, sent } = fakeApi(new TypeError(), {});
    await call(api);
    assert.equal(sent.length, 2);
    assert.equal(sent[1].url, `/api/ui/requests/r/${path}`);
    assert.deepEqual(JSON.parse(sent[1].body), body);
  }
});

test('イシューの削除は、残りが無くなるまで続ける', async () => {
  const { api, sent } = fakeApi({ body: { remaining: 3 } }, { body: { remaining: 0 } });
  await api.removeIssue('i');
  assert.equal(sent.length, 2);

  const stuck = fakeApi({ body: { remaining: 3 } }, { body: { remaining: 3 } });
  await assert.rejects(stuck.api.removeIssue('i'), /もう一度削除/);
});

test('人間宛の依頼を取る', async () => {
  const { api, sent } = fakeApi({ body: { requests: [], count: 0 } });
  assert.deepEqual(await api.attention(), { requests: [], count: 0 });
  assert.equal(sent[0].url, '/api/ui/attention');
  assert.equal(sent[0].method, 'GET');
});

test('409 はイシューでも最新の内容を持つ', async () => {
  const { api } = fakeApi(refusal(409, 'version_conflict', { issue: { version: 3 } }));
  await assert.rejects(api.editIssue('i', {}), (error) => error.latest.version === 3);
});

test('409 は最新の依頼を持つ', async () => {
  const { api } = fakeApi(refusal(409, 'version_conflict', { request: { version: 3 } }));
  await assert.rejects(
    api.edit('a', {}),
    (error) => error.status === 409 && error.latest.version === 3,
  );
});

test('同じ内容の再送だけ同じ ID になる', () => {
  let number = 0;
  const ids = idPerContent(() => (number += 1));
  assert.equal(ids.of({ body: 'a' }), 1);
  assert.equal(ids.of({ body: 'a' }), 1);
  assert.equal(ids.of({ body: 'b' }), 2);
  ids.sent();
  assert.equal(ids.of({ body: 'b' }), 3);
});
