'use strict';

const HUB = 'http://127.0.0.1:8765';
const MAX_SELECTION = 8192;
const byId = id => document.getElementById(id);
const ui = {
  token: byId('token'), status: byId('status'), selection: byId('selection'),
  source: byId('source'), model: byId('model'), question: byId('question'),
  provider: byId('provider'), objective: byId('objective'),
  analysis: byId('analysis'), saveCapture: byId('save-capture'),
  createTask: byId('create-task'), createCdefPlan: byId('create-cdef-plan')
};
let pendingCapture = null;
let savedCaptureId = null;

function setStatus(message) { ui.status.textContent = String(message); }

async function getToken() {
  const stored = await chrome.storage.local.get(['hfHubToken']);
  const token = ui.token.value.trim() || String(stored.hfHubToken || '').trim();
  if (!token) throw new Error('Set the local Hub bearer token first.');
  return token;
}

async function api(path, options = {}) {
  const token = await getToken();
  const response = await fetch(HUB + path, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      'Authorization': 'Bearer ' + token,
      ...(options.headers || {})
    }
  });
  let payload = {};
  try { payload = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(payload.detail || payload.error || ('Hub returned HTTP ' + response.status));
  return payload;
}

async function activeTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  const tab = tabs && tabs[0];
  if (!tab || !Number.isInteger(tab.id) || !/^https?:\/\//i.test(tab.url || '')) {
    throw new Error('Open a normal HTTP or HTTPS page first. Browser-internal pages are not supported.');
  }
  return tab;
}

async function readSelection() {
  setStatus('Reading the current selection from the active tab…');
  ui.saveCapture.disabled = true;
  ui.createTask.disabled = true;
  ui.createCdefPlan.disabled = true;
  pendingCapture = null;
  savedCaptureId = null;
  const tab = await activeTab();
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: () => ({
      selected_text: String(window.getSelection ? window.getSelection() : '').trim(),
      title: String(document.title || '').slice(0, 256),
      url: String(location.origin || '')
    })
  });
  const result = results && results[0] && results[0].result;
  if (!result || typeof result.selected_text !== 'string' || !result.selected_text) {
    throw new Error('Select some text on the active page first.');
  }
  if (result.selected_text.length > MAX_SELECTION) {
    throw new Error('Selection exceeds the ' + MAX_SELECTION + ' character limit.');
  }
  if (!/^https?:\/\//i.test(result.url)) throw new Error('Only an HTTP or HTTPS page origin can be captured.');
  pendingCapture = { url: result.url, title: result.title, selected_text: result.selected_text };
  ui.selection.value = result.selected_text;
  ui.source.textContent = 'Source origin: ' + result.url + ' · ' + result.title;
  ui.saveCapture.disabled = false;
  setStatus('Selection loaded. Review the text, then choose Save capture.');
}

async function saveCapture() {
  if (!pendingCapture) throw new Error('Read and review a selection first.');
  const selected = ui.selection.value.trim();
  if (!selected || selected.length > MAX_SELECTION) {
    throw new Error('Edited selection must contain 1–' + MAX_SELECTION + ' characters.');
  }
  if (!window.confirm('Send this reviewed selection to your local Unified Hub?')) return;
  const payload = await api('/v1/browser/captures', {
    method: 'POST', body: JSON.stringify({ ...pendingCapture, selected_text: selected })
  });
  savedCaptureId = payload.capture_id;
  ui.createTask.disabled = false;
  ui.createCdefPlan.disabled = false;
  setStatus('Saved locally. SHA-256: ' + payload.content_sha256);
}

async function createTaskDraft() {
  if (!savedCaptureId) throw new Error('Save a capture before creating a task draft.');
  if (!window.confirm('Create an inert, approval-required task draft? It will not execute.')) return;
  const payload = await api('/v1/browser/captures/' + encodeURIComponent(savedCaptureId) + '/task', {
    method: 'POST', body: JSON.stringify({})
  });
  setStatus('Task draft ' + payload.task.id + ' created. Approval required; execution remains disabled.');
}

async function createCdefPlan() {
  if (!savedCaptureId) throw new Error('Save a capture before creating a CDEF plan.');
  const provider = ui.provider.value;
  const model = ui.model.value.trim();
  const objective = ui.objective.value.trim();
  const question = ui.question.value.trim();
  if (!model) throw new Error('Enter a model ID.');
  if (!objective) throw new Error('Enter a CDEF plan objective.');
  if (!question) throw new Error('Enter an analysis question.');
  if (!window.confirm('Create a CDEF inference plan from this saved capture? The plan will be validated and persisted only. No worker will be scheduled or executed.')) return;
  const runId = 'browser-' + crypto.randomUUID().replace(/-/g, '');
  const payload = await api('/v1/browser/captures/' + encodeURIComponent(savedCaptureId) + '/cdef', {
    method: 'POST',
    body: JSON.stringify({ run_id: runId, objective, provider, model, question })
  });
  setStatus('CDEF plan ' + payload.run_id + ' validated and persisted. No worker was scheduled or dispatched.');
}

async function analyzeLatest() {
  const model = ui.model.value.trim();
  const question = ui.question.value.trim();
  if (!model) throw new Error('Enter an installed Ollama model name.');
  if (!question) throw new Error('Enter an analysis question.');
  const health = await api('/v1/uim/ollama/health');
  if (!Array.isArray(health.models) || !health.models.includes(model)) {
    throw new Error('Model is not in the Hub’s current local Ollama inventory.');
  }
  const listing = await api('/v1/browser/captures');
  if (!Array.isArray(listing.captures) || listing.captures.length === 0) {
    throw new Error('No saved browser captures are available.');
  }
  const capture = listing.captures[0];
  if (!window.confirm('Analyze the latest saved capture with local Ollama?')) return;
  ui.analysis.textContent = 'Analyzing locally…';
  const result = await api('/v1/browser/captures/' + encodeURIComponent(capture.capture_id) + '/analyze', {
    method: 'POST', body: JSON.stringify({ model, question })
  });
  ui.analysis.textContent = result.content || '';
  setStatus('Local analysis returned. No task or browser action was executed.');
}

async function checkHub() {
  const response = await fetch(HUB + '/health', { cache: 'no-store' });
  if (!response.ok) throw new Error('Hub health check returned HTTP ' + response.status);
  const health = await response.json();
  if (!ui.token.value.trim()) {
    const stored = await chrome.storage.local.get(['hfHubToken']);
    ui.token.value = String(stored.hfHubToken || '');
  }
  if (!ui.token.value.trim()) {
    setStatus('Hub reachable; enter the HF_HUB_TOKEN to use authenticated endpoints.');
    return;
  }
  await api('/v1/connectors');
  setStatus('Hub reachable and bearer-token authentication accepted. Execution enabled: ' +
    Boolean(health.execution_enabled));
}

function onClick(id, action) {
  byId(id).addEventListener('click', async () => {
    try { await action(); }
    catch (error) { setStatus(error && error.message ? error.message : 'Request failed.'); }
  });
}

document.addEventListener('DOMContentLoaded', async () => {
  const stored = await chrome.storage.local.get(['hfHubToken']);
  ui.token.value = String(stored.hfHubToken || '');
  byId('save-token').addEventListener('click', async () => {
    const token = ui.token.value.trim();
    if (!token) return setStatus('Enter a non-empty bearer token.');
    await chrome.storage.local.set({ hfHubToken: token });
    setStatus('Token stored in extension-local storage.');
  });
  onClick('check-hub', checkHub);
  onClick('read-selection', readSelection);
  onClick('save-capture', saveCapture);
  onClick('create-task', createTaskDraft);
  onClick('create-cdef-plan', createCdefPlan);
  onClick('analyze-latest', analyzeLatest);
  ui.selection.addEventListener('input', () => {
    if (savedCaptureId) {
      savedCaptureId = null;
      ui.createTask.disabled = true;
      ui.createCdefPlan.disabled = true;
      setStatus('Selection changed. Save the revised capture before creating a task or CDEF plan.');
    }
  });
});
