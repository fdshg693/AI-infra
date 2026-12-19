// Cognito のマネージドログイン（認可コード＋PKCE）。トークンは sessionStorage だけに置く。

const TOKENS = 'agent-mailbox.tokens';
const PENDING = 'agent-mailbox.pending';
const EARLY_MS = 60_000; // 期限ぎりぎりのトークンを送らない

/** ログインし直しが必要。 */
export class SignedOut extends Error {}

const base64url = (bytes) =>
  btoa(String.fromCharCode(...bytes))
    .replaceAll('+', '-')
    .replaceAll('/', '_')
    .replace(/=+$/, '');

export async function challengeOf(verifier) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

const randomText = () => base64url(crypto.getRandomValues(new Uint8Array(32)));

export class Auth {
  #refreshing = null;

  /** `page` は location・history・sessionStorage・fetch を持つもの（ブラウザでは window）。 */
  constructor({ loginUrl, clientId }, page, now = Date.now) {
    this.loginUrl = loginUrl;
    this.clientId = clientId;
    this.page = page;
    this.now = now;
    this.redirectUri = `${page.location.origin}/`;
  }

  get signedIn() {
    return this.#load() !== null;
  }

  /** ログインから戻った URL なら、コードをトークンに換える。失敗は利用者に見せる文で投げる。 */
  async finishLogin() {
    const { location, history, sessionStorage } = this.page;
    const query = new URLSearchParams(location.search);
    if (!query.has('code') && !query.has('error')) return;
    const pending = JSON.parse(sessionStorage.getItem(PENDING) ?? 'null');
    sessionStorage.removeItem(PENDING);
    // コードを URL と履歴に残さない。元の画面のハッシュへ戻す
    history.replaceState(null, '', `/${pending?.hash ?? ''}`);
    if (!pending || query.get('state') !== pending.state) {
      // 再読み込みや戻る操作で古い戻り先を開いただけなら、今のログインを続ける
      if (this.signedIn) return;
      throw new Error('ログインの応答を確認できませんでした。もう一度ログインしてください。');
    }
    if (query.has('error')) throw new Error('ログインできませんでした。もう一度お試しください。');
    const response = await this.#token({
      grant_type: 'authorization_code',
      code: query.get('code'),
      redirect_uri: this.redirectUri,
      code_verifier: pending.verifier,
    });
    if (!response.ok) throw new Error('ログインを完了できませんでした。もう一度ログインしてください。');
    this.#save(await response.json());
  }

  async login() {
    const { location, sessionStorage } = this.page;
    const pending = { state: randomText(), verifier: randomText(), hash: location.hash };
    sessionStorage.setItem(PENDING, JSON.stringify(pending));
    const query = new URLSearchParams({
      response_type: 'code',
      client_id: this.clientId,
      redirect_uri: this.redirectUri,
      scope: 'openid',
      state: pending.state,
      code_challenge: await challengeOf(pending.verifier),
      code_challenge_method: 'S256',
    });
    location.assign(`${this.loginUrl}/oauth2/authorize?${query}`);
  }

  async logout() {
    const tokens = this.#load();
    this.page.sessionStorage.removeItem(TOKENS);
    if (tokens) {
      // 失効できなくても、手元のトークンとログインのセッションは消える
      await this.#post('/oauth2/revoke', { token: tokens.refresh }).catch(() => {});
    }
    const query = new URLSearchParams({ client_id: this.clientId, logout_uri: this.redirectUri });
    this.page.location.assign(`${this.loginUrl}/logout?${query}`);
  }

  /** 使えるアクセストークン。`rejected` は API が 401 にしたトークンで、それは返さない。 */
  async accessToken(rejected = null) {
    const tokens = this.#load();
    if (!tokens) throw new SignedOut();
    if (tokens.access !== rejected && tokens.expiresAt - EARLY_MS > this.now()) return tokens.access;
    // 更新トークンは 1 回で入れ替わるので、同時に 2 つ走らせない
    this.#refreshing ??= this.#refresh(tokens.refresh).finally(() => {
      this.#refreshing = null;
    });
    return this.#refreshing;
  }

  async #refresh(refreshToken) {
    const response = await this.#token({ grant_type: 'refresh_token', refresh_token: refreshToken });
    if (response.status >= 400 && response.status < 500 && response.status !== 429) {
      this.page.sessionStorage.removeItem(TOKENS);
      throw new SignedOut();
    }
    // 一時的な失敗ではトークンを捨てない
    if (!response.ok) throw new Error('ログインの更新に失敗しました。少し待ってからやり直してください。');
    return this.#save(await response.json(), refreshToken).access;
  }

  #token(fields) {
    return this.#post('/oauth2/token', fields);
  }

  #post(path, fields) {
    return this.page.fetch(this.loginUrl + path, {
      method: 'POST',
      body: new URLSearchParams({ client_id: this.clientId, ...fields }),
    });
  }

  #load() {
    return JSON.parse(this.page.sessionStorage.getItem(TOKENS) ?? 'null');
  }

  #save(payload, previousRefresh) {
    const tokens = {
      access: payload.access_token,
      refresh: payload.refresh_token ?? previousRefresh,
      expiresAt: this.now() + payload.expires_in * 1000,
    };
    this.page.sessionStorage.setItem(TOKENS, JSON.stringify(tokens));
    return tokens;
  }
}
