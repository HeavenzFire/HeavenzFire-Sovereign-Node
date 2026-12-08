// ==UserScript==
// @name         HeavenzFire Local Browser Bridge
// @namespace    https://github.com/HeavenzFire/HeavenzFire-Sovereign-Node
// @version      0.1.0
// @description  Explicitly send highlighted text to the local HeavenzFire Unified Hub.
// @match        *://*/*
// @run-at       document-idle
// @noframes
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_deleteValue
// @connect      127.0.0.1
// ==/UserScript==

(() => {
  'use strict';

  const HUB = 'http://127.0.0.1:8765';
  const TOKEN_KEY = 'hf_hub_token';
  const MAX_SELECTION = 8192;

  function headers() {
    const token = GM_getValue(TOKEN_KEY, '');
    const result = { 'Content-Type': 'application/json' };
    if (token) result.Authorization = 'Bearer ' + token;
    return result;
  }

  function request(method, path, data, callback) {
    GM_xmlhttpRequest({
      method,
      url: HUB + path,
      headers: headers(),
      data: data === undefined ? undefined : JSON.stringify(data),
      timeout: 5000,
      onload: response => callback(null, response),
      onerror: () => callback(new Error('Unified Hub is unreachable at ' + HUB)),
      ontimeout: () => callback(new Error('Unified Hub request timed out'))
    });
  }

  function configureToken() {
    const current = GM_getValue(TOKEN_KEY, '');
    const value = window.prompt(
      'Optional HF_HUB_TOKEN for the local Unified Hub. Leave blank to use loopback-only mode.',
      current
    );
    if (value === null) return;
    if (value.trim()) {
      GM_setValue(TOKEN_KEY, value.trim());
      window.alert('Local Hub token saved in Tampermonkey storage.');
    } else {
      GM_deleteValue(TOKEN_KEY);
      window.alert('Stored token cleared. The Hub must be running in loopback-only mode.');
    }
  }

  function checkHub() {
    request('GET', '/health', undefined, (error, response) => {
      if (error) return window.alert(error.message);
      if (response.status !== 200) return window.alert('Unified Hub returned HTTP ' + response.status);
      try {
        const health = JSON.parse(response.responseText);
        window.alert('Unified Hub reachable. Execution enabled: ' + Boolean(health.execution_enabled));
      } catch (_) {
        window.alert('Unified Hub responded, but its health payload was invalid.');
      }
    });
  }

  function captureSelection(promoteToTask = false) {
    const selection = String(window.getSelection ? window.getSelection() : '').trim();
    if (!selection) {
      window.alert('Highlight the passage you want to capture, then use this menu command.');
      return;
    }
    if (selection.length > MAX_SELECTION) {
      window.alert('Selection is ' + selection.length + ' characters. Limit: ' + MAX_SELECTION + '.');
      return;
    }

    // Omit query strings and fragments because they can contain session or tracking tokens.
    const sourceUrl = location.origin + location.pathname;
    const preview = selection.length > 500 ? selection.slice(0, 500) + '…' : selection;
    if (!window.confirm('Send only this highlighted text to your local Unified Hub?\n\n' +
        document.title.slice(0, 160) + '\n' + sourceUrl + '\n\n' + preview)) return;

    request('POST', '/v1/browser/captures', {
      url: sourceUrl,
      title: String(document.title || '').slice(0, 256),
      selected_text: selection
    }, (error, response) => {
      if (error) return window.alert(error.message);
      let payload = {};
      try { payload = JSON.parse(response.responseText); } catch (_) {}
      if (response.status !== 201) {
        return window.alert('Capture rejected (HTTP ' + response.status + '): ' +
          (payload.error || 'unknown_error'));
      }
      if (!promoteToTask) {
        window.alert('Captured locally. SHA-256: ' + payload.content_sha256 +
          '\nNo browser action or worker execution was performed.');
        return;
      }
      if (!window.confirm('Create an inert local task draft from this saved passage?\\n' +
          'The passage will be marked untrusted and will not be executed.')) {
        window.alert('Capture saved. No task draft was created.');
        return;
      }
      request('POST', '/v1/browser/captures/' + encodeURIComponent(payload.capture_id) + '/task',
        {}, (taskError, taskResponse) => {
          if (taskError) return window.alert('Capture saved, but task promotion failed: ' + taskError.message);
          let taskPayload = {};
          try { taskPayload = JSON.parse(taskResponse.responseText); } catch (_) {}
          if (![200, 201].includes(taskResponse.status)) {
            return window.alert('Capture saved, but task promotion was rejected (HTTP ' +
              taskResponse.status + ').');
          }
          window.alert('Local task draft created: ' + taskPayload.task.id +
            '\\nStatus: queued\\nApproval required: yes\\nExecution enabled: no');
        });
    });
  }

  GM_registerMenuCommand('HeavenzFire: Capture highlighted text', () => captureSelection(false));
  GM_registerMenuCommand('HeavenzFire: Capture as draft task', () => captureSelection(true));
  GM_registerMenuCommand('HeavenzFire: Check local Hub', checkHub);
  GM_registerMenuCommand('HeavenzFire: Configure local Hub token', configureToken);
})();
