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
  let confirmResult = options.confirmResults || (options.confirmResult === undefined ? true : options.confirmResult);
  const sandbox = {
    window: {
      getSelection: () => selection,
      confirm: () => Array.isArray(confirmResult) ? confirmResult.shift() : confirmResult,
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
  assert.equal(f.commands.size, 5);
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests.length, 1);
  const req = f.requests[0];
  assert.equal(req.method, 'POST');
  assert.equal(req.url, 'http://127.0.0.1:8765/v1/browser/captures');
  const payload = JSON.parse(req.data);
  assert.equal(payload.url, 'https://example.org');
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
  const f = fixture();
  command(f, 'Capture as draft task')();
  assert.equal(f.requests.length, 1);
  f.requests[0].onload({
    status: 201,
    responseText: JSON.stringify({ capture_id: 'capture-1', content_sha256: 'b'.repeat(64) })
  });
  assert.equal(f.requests.length, 2, 'promotion request follows successful capture');
  assert.equal(f.requests[1].url,
    'http://127.0.0.1:8765/v1/browser/captures/capture-1/task');
  assert.deepEqual(JSON.parse(f.requests[1].data), {});
  f.requests[1].onload({
    status: 201,
    responseText: JSON.stringify({ task: { id: 'draft-1' }, execution_enabled: false })
  });
  assert.match(f.alerts.at(-1), /draft-1/);
  assert.match(f.alerts.at(-1), /Execution enabled: no/);
}

{
  const f = fixture({ confirmResults: [true, false] });
  command(f, 'Capture as draft task')();
  f.requests[0].onload({
    status: 201,
    responseText: JSON.stringify({ capture_id: 'capture-2', content_sha256: 'c'.repeat(64) })
  });
  assert.equal(f.requests.length, 1, 'declining task promotion leaves the capture only');
  assert.match(f.alerts.at(-1), /No task draft was created/);
}

{
  const f = fixture({ token: 'secret-local-token' });
  command(f, 'Capture highlighted text')();
  assert.equal(f.requests[0].headers.Authorization, 'Bearer secret-local-token');
}

{
  const promptResponses = ['qwen2.5:0.5b', 'Extract the main claims.'];
  const f = fixture({ prompt: () => promptResponses.shift() });
  command(f, 'Analyze latest capture with local Ollama')();
  assert.equal(f.requests[0].method, 'GET');
  assert.equal(f.requests[0].url, 'http://127.0.0.1:8765/v1/uim/ollama/health');
  f.requests[0].onload({ status: 200, responseText: JSON.stringify({
    status: 'connected', models: ['qwen2.5:0.5b', 'gemma3:1b']
  }) });
  assert.equal(f.requests[1].url, 'http://127.0.0.1:8765/v1/browser/captures');
  f.requests[1].onload({ status: 200, responseText: JSON.stringify({ captures: [{
    capture_id: 'capture-latest', source_url: 'https://example.org',
    page_title: 'Local research', selected_text: 'Selected source passage.',
    content_sha256: 'd'.repeat(64)
  }] }) });
  assert.equal(f.requests[2].url,
    'http://127.0.0.1:8765/v1/browser/captures/capture-latest/analyze');
  assert.equal(f.requests[2].timeout, 120000);
  assert.deepEqual(JSON.parse(f.requests[2].data), {
    model: 'qwen2.5:0.5b', question: 'Extract the main claims.'
  });
  f.requests[2].onload({ status: 200, responseText: JSON.stringify({
    model: 'qwen2.5:0.5b', content: 'Main claim: a test result.',
    content_sha256: 'd'.repeat(64), execution_enabled: false
  }) });
  assert.match(f.alerts.at(-1), /LOCAL OLLAMA ANALYSIS/);
  assert.match(f.alerts.at(-1), /No task was created/);
}

{
  const f = fixture();
  command(f, 'Analyze latest capture with local Ollama')();
  f.requests[0].onload({ status: 200, responseText: JSON.stringify({
    status: 'connected', models: ['qwen2.5:0.5b']
  }) });
  f.requests[1].onload({ status: 200, responseText: JSON.stringify({ captures: [] }) });
  assert.match(f.alerts.at(-1), /No saved browser captures/);
  assert.equal(f.requests.length, 2);
}

{
  const f = fixture({ confirmResult: false });
  command(f, 'Analyze latest capture with local Ollama')();
  f.requests[0].onload({ status: 200, responseText: JSON.stringify({
    status: 'connected', models: ['qwen2.5:0.5b']
  }) });
  f.requests[1].onload({ status: 200, responseText: JSON.stringify({ captures: [{
    capture_id: 'capture-1', source_url: 'https://example.org',
    page_title: 'Title', selected_text: 'Do not send without confirmation.'
  }] }) });
  assert.equal(f.requests.length, 2, 'declined analysis must not call Ollama');
}

console.log('PASS: Tampermonkey bridge tests (11 scenarios)');
