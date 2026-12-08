'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = __dirname;
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json'), 'utf8'));
const popup = fs.readFileSync(path.join(root, 'popup.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'popup.html'), 'utf8');

assert.equal(manifest.manifest_version, 3);
assert.deepEqual([...manifest.permissions].sort(), ['activeTab', 'scripting', 'storage']);
assert.deepEqual(manifest.host_permissions, ['http://127.0.0.1:8765/*']);
assert.equal(manifest.background, undefined);
assert.equal(manifest.content_scripts, undefined);
assert.match(html, /Read selection from active tab/);
assert.match(html, /Save capture/);
assert.match(html, /Create inert task draft/);
assert.match(html, /Create CDEF inference plan/);
assert.match(popup, /chrome\.scripting\.executeScript/);
assert.match(popup, /window\.confirm/);
assert.match(popup, /Authorization/);
assert.match(popup, /location\.origin/);
assert.match(popup, /MAX_SELECTION = 8192/);
assert.match(popup, /\/cdef/);
assert.match(popup, /execution_enabled/);
assert.doesNotMatch(popup, /chrome\.debugger|chrome\.webRequest|chrome\.downloads/);
assert.doesNotMatch(popup, /eval\s*\(|new Function\s*\(/);
assert.doesNotMatch(popup, /setInterval\s*\(|MutationObserver\s*\(/);

console.log('Chrome extension permission and safety contracts: PASS');
