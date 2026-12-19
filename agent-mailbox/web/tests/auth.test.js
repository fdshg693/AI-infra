import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Auth, challengeOf, SignedOut } from '../js/auth.js';

const ORIGIN = 'https://app.example';
const CONFIG = { loginUrl: 'https://login.example', clientId: 'client' };

/** ブラウザの代わり。`answers` はトークンエンドポイントの応答の列。 */
function fakePage(answers = []) {
  const stored = new Map();
  const page = {
    posts: [],
    assigned: null,
    location: {
      origin: ORIGIN,
      search: '',
      hash: '#/r/x',
      assign: (url) => {
        page.assigned = new URL(url);
      },
    },
    history: {
      replaceState: (_state, _title, url) => {
        page.url = url;
      },
    },
    sessionStorage: {
      getItem: (key) => stored.get(key) ?? null,
      setItem: (key, value) => stored.set(key, value),
      removeItem: (key) => stored.delete(key),
    },
    fetch: async (url, { body }) => {
      page.posts.push({ url, form: Object.fromEntries(body) });
      const answer = answers.shift();
      if (answer instanceof Error) throw answer;
      return Response.json(answer.body ?? {}, { status: answer.status ?? 200 });
    },
  };
  return page;
}

const tokens = (number) => ({
  body: { access_token: `access${number}`, refresh_token: `refresh${number}`, expires_in: 3600 },
});

async function signIn(page, now) {
  const auth = new Auth(CONFIG, page, now);
  await auth.login();
  page.location.search = `?code=abc&state=${page.assigned.searchParams.get('state')}`;
  await auth.finishLogin();
  return auth;
}

test('PKCE の値は RFC 7636 の例と一致する', async () => {
  assert.equal(
    await challengeOf('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk'),
    'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM',
  );
});

test('ログインすると、コードを換えて元の画面に戻る', async () => {
  const page = fakePage([tokens(1)]);
  const auth = await signIn(page);
  const { origin, pathname, searchParams } = page.assigned;
  assert.equal(origin + pathname, 'https://login.example/oauth2/authorize');
  assert.equal(searchParams.get('redirect_uri'), `${ORIGIN}/`);
  const { form } = page.posts[0];
  assert.equal(form.code, 'abc');
  assert.equal(await challengeOf(form.code_verifier), searchParams.get('code_challenge'));
  assert.equal(page.url, '/#/r/x');
  assert.equal(await auth.accessToken(), 'access1');
});

test('state が違う応答はトークンに換えない', async () => {
  const page = fakePage();
  const auth = new Auth(CONFIG, page);
  await auth.login();
  page.location.search = '?code=abc&state=other';
  await assert.rejects(auth.finishLogin());
  assert.equal(page.posts.length, 0);
  assert.equal(auth.signedIn, false);
});

test('ログイン済みで古い戻り先を開いても、ログインは続く', async () => {
  const page = fakePage([tokens(1)]);
  const auth = await signIn(page);
  await auth.finishLogin();
  assert.equal(auth.signedIn, true);
  assert.equal(page.posts.length, 1);
});

test('期限が近いと 1 回だけ更新し、新しい更新トークンに置き換える', async () => {
  let time = 0;
  const page = fakePage([tokens(1), tokens(2), tokens(3)]);
  const auth = await signIn(page, () => time);
  time += 3_550_000;
  assert.deepEqual(await Promise.all([auth.accessToken(), auth.accessToken()]), [
    'access2',
    'access2',
  ]);
  assert.equal(page.posts.length, 2);
  time += 3_550_000;
  await auth.accessToken();
  assert.equal(page.posts[2].form.refresh_token, 'refresh2');
});

test('API に拒否されたトークンは、期限内でも更新する', async () => {
  const page = fakePage([tokens(1), tokens(2)]);
  const auth = await signIn(page);
  assert.equal(await auth.accessToken('access1'), 'access2');
  assert.equal(await auth.accessToken('access1'), 'access2');
});

test('更新を拒否されたらログインへ戻し、一時的な失敗では戻さない', async () => {
  const page = fakePage([tokens(1), { status: 500 }, new TypeError(), { status: 400 }]);
  const auth = await signIn(page);
  for (let count = 0; count < 2; count += 1) {
    await assert.rejects(auth.accessToken('access1'), (error) => !(error instanceof SignedOut));
    assert.equal(auth.signedIn, true);
  }
  await assert.rejects(auth.accessToken('access1'), SignedOut);
  assert.equal(auth.signedIn, false);
});

test('ログアウトは、失効に失敗しても手元のトークンを消す', async () => {
  const page = fakePage([tokens(1), new TypeError()]);
  const auth = await signIn(page);
  await auth.logout();
  assert.equal(page.posts[1].form.token, 'refresh1');
  assert.equal(page.assigned.pathname, '/logout');
  assert.equal(auth.signedIn, false);
});
