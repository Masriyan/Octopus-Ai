// Run with node --test backend/tests/frontend_regressions.cjs (no dependencies).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../frontend/js/app.js'), 'utf8');

function harness(url, status = 400) {
    const nodes = new Map();
    const node = selector => {
        if (!nodes.has(selector)) nodes.set(selector, {
            value: 'offline-test', textContent: 'Save', style: {}, dataset: {},
            addEventListener(event, handler) { this[event] = handler; },
            querySelector() { return node('overlay'); },
        });
        return nodes.get(selector);
    };
    const keyButton = node('keyButton');
    keyButton.dataset.provider = 'openai';
    const configButton = node('configButton');
    configButton.dataset = { configKey: 'local_openai_base_url', configInput: 'local-base-url' };
    const context = vm.createContext({
        location: new URL(url), window: {}, console: { error() {} }, setTimeout() {},
        document: { querySelector: node, addEventListener() {}, querySelectorAll(selector) {
            if (selector === '.btn-save-key') return [keyButton];
            if (selector === '[data-config-key]') return [configButton];
            return [];
        } },
        fetch: async () => ({ ok: status < 400, status }),
    });
    vm.runInContext(source + '\nvar toasts = []; showToast = (...args) => toasts.push(args);', context);
    return { context, keyButton, configButton };
}

test('same-origin HTTP/WS and explicit legacy loopbacks', () => {
    for (const [url, api, ws] of [
        ['http://127.0.0.1:8000', 'http://127.0.0.1:8000', 'ws://127.0.0.1:8000'],
        ['https://localhost:8443', 'https://localhost:8443', 'wss://localhost:8443'],
        ...['localhost', '127.0.0.1', '[::1]'].map(host => [`http://${host}:5500`, 'http://127.0.0.1:8000', 'ws://127.0.0.1:8000']),
    ]) {
        const { context } = harness(url);
        assert.equal(vm.runInContext('API_BASE', context), api);
        assert.equal(vm.runInContext('WS_BASE', context), ws);
    }
});

for (const status of [400, 500, 200]) {
    test(`settings and API-key feedback reflects HTTP ${status}`, async () => {
        const { context, keyButton, configButton } = harness('http://127.0.0.1:8000', status);
        vm.runInContext('setupEventListeners()', context);
        await configButton.click();
        await keyButton.click();
        await vm.runInContext('saveSystemPrompt()', context);
        const toasts = vm.runInContext('toasts', context);
        assert.equal(toasts.length, 3);
        assert.ok(toasts.every(([, type]) => type === (status < 400 ? 'success' : 'error')));
        if (status >= 400) {
            assert.equal(configButton.textContent, 'Save');
            assert.ok(!keyButton.textContent.includes('Saved'));
            assert.equal(vm.runInContext('state.config.local_openai_base_url', context), undefined);
        }
    });
}

test('session token from #token= is sent on API calls and as a WS subprotocol only', async () => {
    const token = 'tok_' + 'a'.repeat(40);
    const { context } = harness(`http://127.0.0.1:8000/#token=${token}`);
    assert.equal(vm.runInContext('sessionToken', context), token);
    let captured;
    context.fetch = async (url, options) => { captured = { url, options }; return { ok: true, status: 200 }; };
    await vm.runInContext("apiFetch(`${API_BASE}/api/config`, { headers: { 'Content-Type': 'application/json' } })", context);
    assert.equal(captured.options.headers['X-Octopus-Token'], token);
    assert.equal(captured.options.headers['Content-Type'], 'application/json');
    assert.ok(!captured.url.includes(token), 'token must never be put in a URL');
});

test('malformed #token= is ignored', () => {
    const { context } = harness('http://127.0.0.1:8000/#token=short');
    assert.equal(vm.runInContext('sessionToken', context), '');
});
