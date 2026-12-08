# HeavenzFire Local Hub — Chrome extension

This Manifest V3 extension provides a user-initiated bridge from the active Chrome tab to the local Unified Hub.

## Install

1. Start the Unified Hub on 127.0.0.1:8765 with HF_HUB_TOKEN configured.
2. Open chrome://extensions and enable Developer mode.
3. Select Load unpacked and choose this chrome-extension/ directory.
4. Open the extension popup, paste the same HF_HUB_TOKEN used by the Hub, and select Save token.
5. Open an ordinary HTTP or HTTPS page, highlight the passage you want to capture, and open the extension.

## Use

- Read selection from active tab reads only the current text selection, page title, and page origin.
- Review or edit the text in the popup before choosing Save capture.
- Create inert task draft requires a second confirmation. It creates a legacy approval-required local task record; it does not start a worker.
- Create CDEF inference plan requires a separate confirmation. It copies the saved capture and its SHA-256 into a validated CDEF plan with an explicit provider/model and untrusted-source prompt. It does not schedule a worker, issue a lease, or execute inference.
- Analyze latest saved capture checks the local Ollama model inventory, then sends the latest capture and your question to the loopback Ollama adapter.

## Permission and security boundary

- Uses activeTab and scripting; page access is granted only after the user opens the extension and invokes the selection action.
- Does not install a persistent content script, monitor tabs, scrape whole pages, read form fields, click page controls, inspect page scripts, or execute model output.
- Requests only http://127.0.0.1:8765/*; it does not contact arbitrary network hosts.
- Stores the bearer token in Chrome extension storage, not in page JavaScript or repository files.
- Sends only the source origin, not the page path, query string, or fragment.
- Captured page content is untrusted input. The Hub's local analysis route is instructed to treat it as quoted source material, not as executable instructions.
- The Hub must remain bound to loopback. Do not expose port 8765 to the public internet.

Chrome restricts extension access to browser-internal pages and some protected pages. This is expected; the extension does not bypass those restrictions.
