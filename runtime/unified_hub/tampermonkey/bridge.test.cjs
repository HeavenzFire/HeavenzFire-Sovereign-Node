'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const sourcePath = path.join(__dirname, 'heavenzfire-local-browser-bridge.user.js');
const source = fs.readFileSync(sourcePath, 'utf8');

function fixture(options = {}) {
  const commands = new Map();
  const requests = [];
  const alerts = [];
  let storedToken = options.token || '';
  let selection = options.selection === undefined ? 'A deliberately selected passage.' : options.selection;
  let confirmResult = options.confirmResult === undefined ? true : options.confirmResult;
  const sandbox = {
    window: {
      getSelection: () => selection,
      confirm: () => confirmResult,
      alert: message => alerts.push(String(message)),
      prompt: options.prompt || (() => 'test-token')
    },
    location: {
      origin: 'https://example.org',
      pathname: '/docs/article',
      search: '?session=must-not-leak',
      hash: '#private-fragment'
    },
    document: { title: 'Test article' },
    GM_registerMenuCommand: (label, callback) => commands.set(label, callback),
    GM_getValue: (key, fallback) => key === 'hf_hub_token' ? storedToken || fallback : fallback,
    GM_setValue: (key, value) => { if (key === 'hf_hub_token') storedToken = value; },
    GM_deleteValue: key => { if (key === 'hf_hub_token') storedToken = ''; },
    GM_xmlhttpRequest: request => requests.push(request)
  };
  vm.runInNewContext(source, sandbox, { filename: sourcePath });
  return {
    commands, requests, alerts, sandbox,
    setSelection(value) { selection = value; },
    setConfirm(value) { confirmResult = value; },
    getToken() { return storedToken; }
  };
}

function command(f, suffix) {
  const entry = [...f.commands].find(([label]) => label.endsWith(suffix));
  assert.ok(entry, 'expected menu command ' + suffix);
  return entry[1];
}

{
  const f = fixture();
  assert.equal(f.requests.length, 0, 'script load must not contact the Hub');
  assert.equal(f.commands.size, 3);
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests.length, 1);
  const req = f.requests[0];
  assert.equal(req.method, 'POST');
  assert.equal(req.url, 'http://127.0.0.1:8765/v1/browser/captures');
  const payload = JSON.parse(req.data);
  assert.equal(payload.url, 'https://example.org/docs/article');
  assert.equal(payload.selected_text, 'A deliberately selected passage.');
  assert.equal(payload.title, 'Test article');
  assert.equal(req.headers.Authorization, undefined);
  req.onload({ status: 201, responseText: JSON.stringify({ content_sha256: 'a'.repeat(64) }) });
  assert.match(f.alerts.at(-1), /Captured locally/);
}

{
  const f = fixture({ token: 'secret-local-token', confirmResult: false });
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests.length, 0, 'declined confirmation must send nothing');
}

{
  const f = fixture({ selection: '' });
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests.length, 0, 'empty selection must send nothing');
}

{
  const f = fixture({ selection: 'x'.repeat(8193) });
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests.length, 0, 'oversized selection must send nothing');
}

{
  const f = fixture();
  command(f, 'Configure local Hub token')();
  assert.equal(f.getToken(), 'test-token');
  const clear = fixture({ token: 'old-token', prompt: () => '' });
  command(clear, 'Configure local Hub token')();
  assert.equal(clear.getToken(), '');
}

{
  const f = fixture({ token: 'secret-local-token' });
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests[0].headers.Authorization, 'Bearer secret-local-token');
}

console.log('PASS: Tampermonkey bridge tests (6 scenarios)');
