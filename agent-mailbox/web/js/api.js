// /api/ui の呼び出し。

const RETRY_WAITS_MS = [1000, 2500]; // 流量制限は毎秒 1 件

const MESSAGES = {
  unknown_device: '宛先の端末が登録されていないか、失効しています。',
  too_large: '送る内容が大きすぎます。',
  not_found: '見つかりません。削除されたか、期限が切れています。',
  version_conflict: 'ほかから更新されました。',
  id_conflict: '同じ ID がすでに使われています。画面を開き直してください。',
  issue_full: 'このイシューの依頼は上限に達しています。別のイシューを選んでください。',
  thread_full: '返信の上限に達しました。新しい依頼を作ってください。',
  device_exists: 'その端末名は登録済みです。トークンを再発行してください。',
  nothing_to_hide: 'この依頼は、その環境に今は知らせていません。',
  hidden_full: '通知を止めている環境が上限に達しています。どれかを取り消してください。',
  busy: '更新が重なりました。もう一度お試しください。',
  internal: 'サーバーでエラーが起きました。もう一度お試しください。',
};

export class ApiError extends Error {
  constructor(status, payload) {
    const { code, message } = payload?.error ?? {};
    super(
      MESSAGES[code] ??
        (code === 'invalid_state' ? `今の状態ではできません（${message}）。` : null) ??
        (code ? `受け付けられませんでした（${message}）。` : null) ??
        (status === 429
          ? 'アクセスが集中しています。少し待ってからやり直してください。'
          : `通信に失敗しました（${status}）。`),
    );
    this.status = status;
    this.code = code;
    this.latest = payload?.request ?? payload?.issue ?? null;
  }
}

export class Api {
  /** `unsafe` でない呼び出しは、同じ内容を送り直しても結果が変わらない（ID をこちらで作るため）。 */
  constructor(auth, { fetch, wait = (ms) => new Promise((done) => setTimeout(done, ms)) }) {
    this.auth = auth;
    this.fetch = fetch;
    this.wait = wait;
  }

  async call(method, path, body, { unsafe = false } = {}) {
    let token = await this.auth.accessToken();
    let renewed = false;
    for (let attempt = 0; ; ) {
      const canRetry = attempt < RETRY_WAITS_MS.length;
      let response;
      try {
        response = await this.fetch(`/api/ui${path}`, {
          method,
          headers: {
            authorization: `Bearer ${token}`,
            ...(body && { 'content-type': 'application/json' }),
          },
          body: body && JSON.stringify(body),
        });
      } catch {
        if (unsafe || !canRetry) {
          throw new Error('通信できませんでした。届いたか分からないので、確かめてからやり直してください。');
        }
      }
      if (response?.ok) return response.json();
      if (response?.status === 401 && !renewed) {
        renewed = true;
        token = await this.auth.accessToken(token);
        continue;
      }
      // 429 は処理される前に断られているので、いつでも送り直せる
      const transient = !response || response.status === 429 || (response.status >= 500 && !unsafe);
      if (!transient || !canRetry) {
        throw new ApiError(response.status, await response.json().catch(() => null));
      }
      await this.wait(RETRY_WAITS_MS[attempt]);
      attempt += 1;
    }
  }

  list(query) {
    return this.call('GET', `/requests?${new URLSearchParams(query)}`);
  }
  /** 人間が対応する依頼。`{requests, count}` で、各依頼に `reasons` が付く。 */
  attention() {
    return this.call('GET', '/attention');
  }
  detail(id) {
    return this.call('GET', `/requests/${id}`);
  }
  create(request) {
    return this.call('POST', '/requests', request);
  }
  edit(id, changes) {
    return this.call('PATCH', `/requests/${id}`, changes, { unsafe: true });
  }
  remove(id) {
    return this.call('DELETE', `/requests/${id}`);
  }
  editMessage(id, messageId, changes) {
    return this.call('PATCH', `/requests/${id}/messages/${messageId}`, changes, { unsafe: true });
  }
  removeMessage(id, messageId, version) {
    return this.call(
      'DELETE',
      `/requests/${id}/messages/${messageId}`,
      { version },
      { unsafe: true },
    );
  }
  /** issueId が null なら、イシューから外す。 */
  setIssue(id, issueId) {
    return this.call('POST', `/requests/${id}/issue`, { issue_id: issueId }, { unsafe: true });
  }
  issues(query) {
    return this.call('GET', `/issues?${new URLSearchParams(query)}`);
  }
  issue(id) {
    return this.call('GET', `/issues/${id}`);
  }
  createIssue(issue) {
    return this.call('POST', '/issues', issue);
  }
  editIssue(id, changes) {
    return this.call('PATCH', `/issues/${id}`, changes, { unsafe: true });
  }
  /** サーバーは時間で打ち切るので、依頼がすべて外れるまで同じ削除を繰り返す。 */
  async removeIssue(id) {
    for (let before = Infinity; ; ) {
      const { remaining } = await this.call('DELETE', `/issues/${id}`);
      if (!remaining) return;
      if (remaining >= before) {
        throw new Error('一部の依頼をイシューから外せませんでした。もう一度削除してください。');
      }
      before = remaining;
    }
  }
  /** action は messages（返信）か、状態を変える操作の名前。 */
  write(id, action, message) {
    return this.call('POST', `/requests/${id}/${action}`, message);
  }
  /** 着手中の依頼を、着手者の環境に `until` まで知らせない。 */
  snooze(id, message) {
    return this.call('POST', `/requests/${id}/snooze`, message);
  }
  /** `scope` の環境に、また知らせる。 */
  undoDismiss(id, scope) {
    return this.call('POST', `/requests/${id}/dismiss`, { undo: true, scope });
  }
  markRead(id, messageIds) {
    return this.call('POST', `/requests/${id}/read`, { message_ids: messageIds });
  }
  devices() {
    return this.call('GET', '/devices');
  }
  registerDevice(name) {
    return this.call('POST', '/devices', { name }, { unsafe: true });
  }
  reissueToken(name) {
    return this.call('POST', `/devices/${name}/token`, undefined, { unsafe: true });
  }
  revokeDevice(name) {
    return this.call('POST', `/devices/${name}/revoke`);
  }
}

/**
 * 送る内容ごとの ID。失敗して同じ内容を送り直すときは同じ ID、内容を直したら別の ID になる
 * （同じ ID の再送は成功として扱われ、直した内容が捨てられるため）。
 */
export function idPerContent(newId = () => crypto.randomUUID()) {
  let last = null;
  return {
    of(content) {
      const key = JSON.stringify(content);
      if (last?.key !== key) last = { key, id: newId() };
      return last.id;
    },
    /** 送れたので、次は同じ内容でも別のものとして送る。 */
    sent() {
      last = null;
    },
  };
}
