import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { actionsFor, linkify, listHash, parseRoute, partyText, targetFrom, targetText } from '../js/logic.js';

test('状態ごとの操作', () => {
  const names = (status) => actionsFor(status).map((action) => action.name);
  assert.deepEqual(names('open'), ['decline', 'cancel']);
  assert.deepEqual(names('claimed'), ['done', 'release', 'decline', 'cancel']);
  assert.deepEqual(names('done'), ['reopen']);
  assert.deepEqual(names('declined'), ['reopen']);
  assert.deepEqual(names('cancelled'), []);
});

test('ハッシュと画面', () => {
  const id = '01234567-89ab-cdef-0123-456789abcdef';
  assert.deepEqual(parseRoute(`#/r/${id}`), { view: 'detail', id });
  assert.deepEqual(parseRoute('#/r/../devices'), { view: 'list', filter: {} });
  assert.deepEqual(parseRoute('#/new'), { view: 'create' });
  assert.deepEqual(parseRoute('#/devices'), { view: 'devices' });
  assert.deepEqual(parseRoute(''), { view: 'list', filter: {} });
  const filter = { status: 'open,claimed', repo: 'owner/name' };
  assert.deepEqual(parseRoute(listHash({ ...filter, device: ' ' })), { view: 'list', filter });
  assert.equal(listHash({}), '#/');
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
