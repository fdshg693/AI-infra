import { Api } from './api.js';
import { Auth, SignedOut } from './auth.js';
import { errorText, h } from './dom.js';
import { pageTitle, parseRoute } from './logic.js';
import { createView } from './views/create.js';
import { detailView } from './views/detail.js';
import { devicesView } from './views/devices.js';
import { issueView } from './views/issue.js';
import { humanView } from './views/human.js';
import { createIssueView, issuesView } from './views/issues.js';
import { listView } from './views/list.js';

const VIEWS = {
  list: listView,
  detail: detailView,
  human: humanView,
  create: createView,
  issues: issuesView,
  issue: issueView,
  createIssue: createIssueView,
  devices: devicesView,
};
const REFRESH_GAP_MS = 5000;

const root = document.getElementById('main');
const banner = document.getElementById('banner');
const nav = document.getElementById('nav');
const humanTab = document.getElementById('human-tab');
const humanCount = document.getElementById('human-count');

function loginButton(auth) {
  const button = h('button', { type: 'button', class: 'primary' }, 'ログイン');
  button.addEventListener('click', () => auth.login());
  return button;
}

function showLogin(auth, error) {
  nav.hidden = true;
  root.replaceChildren(
    h('section', { class: 'card login' }, error && errorText(error), loginButton(auth)),
  );
}

function start(auth) {
  const api = new Api(auth, { fetch: (...request) => fetch(...request) });
  let current = {};
  let refreshedAt = 0;
  let latestAttention = 0; // 追い越された応答を捨てる

  /** ログイン切れなら入力を残したままバナーで知らせ、true を返す。 */
  const report = (error) => {
    if (!(error instanceof SignedOut)) return false;
    banner.replaceChildren(
      h('p', {}, 'ログインの期限が切れました。入力中の内容は、ログインの前に控えてください。'),
      loginButton(auth),
    );
    return true;
  };

  /** 人間宛の件数を取り直し、タブ・ブラウザのタブ名・開いている画面に同じ応答を渡す。 */
  const loadAttention = async () => {
    const turn = ++latestAttention;
    let result;
    try {
      result = await api.attention();
    } catch (error) {
      result = { requests: [], count: 0, error }; // 件数は補助なので、消すだけにする
    }
    if (turn !== latestAttention) return;
    humanCount.textContent = result.count;
    humanCount.hidden = !result.count;
    humanTab.classList.toggle('attention-tab', result.count > 0);
    document.title = pageTitle(result.count);
    current.view.attention?.(result);
  };

  const show = () => {
    const route = parseRoute(location.hash);
    const context = {
      api,
      root,
      route,
      report,
      changed: loadAttention, // 画面を移らない操作で、人間宛の件数が変わりうるとき
      alive: () => current.context === context,
      go: (hash) => {
        if (location.hash === hash) show();
        else location.hash = hash;
      },
    };
    current = { context };
    refreshedAt = Date.now();
    current.view = VIEWS[route.view](context);
    scrollTo(0, 0);
    loadAttention();
  };
  const refresh = () => {
    refreshedAt = Date.now();
    current.view.refresh?.();
    loadAttention();
  };

  addEventListener('hashchange', show);
  // 定期的な取得はしない。画面に戻ったときと手動の更新だけ
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() - refreshedAt > REFRESH_GAP_MS) refresh();
  });
  document.getElementById('refresh').addEventListener('click', refresh);
  document.getElementById('logout').addEventListener('click', () => auth.logout());
  nav.hidden = false;
  show();
}

async function main() {
  const response = await fetch('config.json');
  if (!response.ok) throw new Error('画面の設定を読めませんでした。');
  const auth = new Auth(await response.json(), {
    location,
    history,
    sessionStorage,
    fetch: (...request) => fetch(...request),
  });
  try {
    await auth.finishLogin();
  } catch (error) {
    showLogin(auth, error);
    return;
  }
  if (auth.signedIn) start(auth);
  else showLogin(auth);
}

main().catch((error) => root.replaceChildren(errorText(error)));
