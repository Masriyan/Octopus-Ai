/**
 * Octopus AI — Main Application 🐙 v2.0
 * App initialization, WebSocket management, and panel routing.
 */

// ─── Configuration ───────────────────────────────────────────────────
// Default: UI, API and WebSocket share an origin. Keep the old dev server optional.
const LEGACY_FRONTEND = location.port === '5500'
    && ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
const API_BASE = LEGACY_FRONTEND ? 'http://127.0.0.1:8000' : location.origin;
const WS_BASE = API_BASE.replace(/^http/, 'ws');

// ─── Session token ───────────────────────────────────────────────────
// The API requires a per-installation secret (data/.session_token, mode 0600)
// so other local processes/users cannot drive the agent. start.sh prints
// http://127.0.0.1:8000/#token=…; the fragment never reaches the server or its
// logs. We keep it in localStorage and strip it from the address bar.
const TOKEN_KEY = 'octopus.sessionToken';
const TOKEN_RE = /^[A-Za-z0-9_-]{32,128}$/;

function storage() {
    try { return typeof localStorage !== 'undefined' ? localStorage : null; } catch { return null; }
}

function readSessionToken() {
    const match = /(?:^#|&)token=([^&]+)/.exec(location.hash || '');
    if (match && TOKEN_RE.test(decodeURIComponent(match[1]))) {
        const token = decodeURIComponent(match[1]);
        storage()?.setItem(TOKEN_KEY, token);
        try { history.replaceState(null, '', location.pathname + location.search); } catch { /* not a browser */ }
        return token;
    }
    const saved = storage()?.getItem(TOKEN_KEY) || '';
    return TOKEN_RE.test(saved) ? saved : '';
}

let sessionToken = readSessionToken();

function apiFetch(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (sessionToken) headers['X-Octopus-Token'] = sessionToken;
    return fetch(url, { ...options, headers }).then((res) => {
        if (res && res.status === 401) showTokenPrompt('The session token was rejected.');
        return res;
    });
}

function showTokenPrompt(reason = '') {
    if (typeof document === 'undefined' || !document.body || document.getElementById('token-overlay')) return;
    const overlay = document.createElement('div');
    overlay.id = 'token-overlay';
    overlay.className = 'token-overlay';
    const card = document.createElement('form');
    card.className = 'token-card';
    const title = document.createElement('h3');
    title.textContent = '🔐 Session token required';
    const text = document.createElement('p');
    text.textContent = `${reason} Open the link printed by start.sh (…/#token=…), or paste the contents of data/.session_token below.`.trim();
    const input = document.createElement('input');
    input.type = 'password';
    input.autocomplete = 'off';
    input.placeholder = 'session token';
    input.className = 'token-input';
    const button = document.createElement('button');
    button.type = 'submit';
    button.className = 'btn-primary';
    button.textContent = 'Unlock';
    const error = document.createElement('p');
    error.className = 'token-error';
    card.append(title, text, input, button, error);
    card.addEventListener('submit', (e) => {
        e.preventDefault();
        const value = input.value.trim();
        if (!TOKEN_RE.test(value)) { error.textContent = 'That does not look like a session token.'; return; }
        storage()?.setItem(TOKEN_KEY, value);
        location.reload();
    });
    overlay.appendChild(card);
    document.body.appendChild(overlay);
    input.focus();
}

// ─── State ───────────────────────────────────────────────────────────
const state = {
    currentConvId: null,
    ws: null,
    isStreaming: false,
    config: {},
    conversations: [],
    reconnectAttempts: 0,
    maxReconnectAttempts: 5,
};

// ─── DOM Elements ────────────────────────────────────────────────────
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

const els = {
    welcomeScreen: $('#welcome-screen'),
    chatScreen: $('#chat-screen'),
    chatTitle: $('#chat-title'),
    messagesContainer: $('#messages-container'),
    messageInput: $('#message-input'),
    sendBtn: $('#send-btn'),
    stopBtn: $('#stop-btn'),
    newChatBtn: $('#new-chat-btn'),
    conversationList: $('#conversation-list'),
    settingsBtn: $('#settings-btn'),
    settingsModal: $('#settings-modal'),
    closeSettings: $('#close-settings'),
    modelSelect: $('#model-select'),
    headerProvider: $('#header-provider'),
    headerModel: $('#header-model'),
    refreshModels: $('#refresh-models'),
    activityPanel: $('#activity-panel'),
    activityToggle: $('#activity-toggle'),
    activityClose: $('#activity-close'),
    activityPlan: $('#activity-plan'),
    activityTimeline: $('#activity-timeline'),
    activitySummary: $('#activity-summary'),
    activityAudit: $('#activity-audit'),
    auditRefresh: $('#audit-refresh'),
    mcpStatus: $('#mcp-status'),
    memoryLoad: $('#memory-load'),
    memoryList: $('#memory-list'),
    memoryMore: $('#memory-more'),
    toolModeSelect: $('#tool-mode-select'),
    approvalPolicySelect: $('#approval-policy-select'),
    ollamaBaseUrl: $('#ollama-base-url'),
    localBaseUrl: $('#local-base-url'),
    localApiKey: $('#local-api-key'),
    localModel: $('#local-model'),
    lapakvipBaseUrl: $('#lapakvip-base-url'),
    searchConversations: $('#search-conversations'),
    toggleSidebar: $('#toggle-sidebar'),
    sidebar: $('#sidebar'),
    temperature: $('#temperature'),
    tempValue: $('#temp-value'),
    exportBtn: $('#export-btn'),
    fileUploadInput: $('#file-upload-input'),
    themeToggleBtn: $('#theme-toggle-btn'),
    themeIcon: $('#theme-icon'),
    themeLabel: $('#theme-label'),
    systemPromptInput: $('#system-prompt-input'),
    saveSystemPrompt: $('#save-system-prompt'),
};

// ─── Initialization ──────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
    setupEventListeners();
    setupTextareaAutoResize();
    setupKeyboardShortcuts();
    initTheme();
    if (!sessionToken) showTokenPrompt();
    await Promise.allSettled([loadConfig(), loadConversations(), loadSystemPrompt()]);
});

// ─── Toast Notification System ───────────────────────────────────────
function showToast(message, type = 'info', duration = 3000) {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    const icons = { success: '✅', error: '❌', info: 'ℹ️', warning: '⚠️' };
    toast.innerHTML = `
        <span class="toast-icon">${icons[type] || icons.info}</span>
        <span class="toast-message">${escapeHtml(message)}</span>
    `;

    container.appendChild(toast);

    // Trigger animation
    requestAnimationFrame(() => toast.classList.add('show'));

    setTimeout(() => {
        toast.classList.remove('show');
        toast.addEventListener('transitionend', () => toast.remove());
    }, duration);
}

// ─── Theme Management ────────────────────────────────────────────────
function initTheme() {
    const saved = localStorage.getItem('octopus-theme') || 'dark';
    applyTheme(saved);
}

function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('octopus-theme', theme);

    // Toggle highlight.js stylesheets
    const darkSheet = document.getElementById('hljs-theme-dark');
    const lightSheet = document.getElementById('hljs-theme-light');
    if (darkSheet && lightSheet) {
        darkSheet.disabled = theme === 'light';
        lightSheet.disabled = theme === 'dark';
    }

    if (els.themeIcon) els.themeIcon.textContent = theme === 'dark' ? '🌙' : '☀️';
    if (els.themeLabel) els.themeLabel.textContent = theme === 'dark' ? 'Dark Mode' : 'Light Mode';
}

function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || 'dark';
    applyTheme(current === 'dark' ? 'light' : 'dark');
}

// ─── Config ──────────────────────────────────────────────────────────
async function loadConfig() {
    let cfg;
    // Keep the network step separate from rendering: a DOM/render bug must not
    // be reported to the user as "backend unreachable".
    try {
        const res = await apiFetch(`${API_BASE}/api/config`, { signal: AbortSignal.timeout(10000) });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        cfg = await res.json();
    } catch (e) {
        console.error('Failed to reach backend:', e);
        state.config = { llm_provider: 'openai', model: 'gpt-4o-mini', temperature: 0.7, ...state.config };
        showToast(`Cannot reach backend at ${API_BASE} — is it running?`, 'error');
        return;
    }

    state.config = { ...cfg, ...state.config };
    try {
        await applyConfig();
    } catch (e) {
        console.error('Failed to apply config:', e);
        showToast('Connected, but failed to apply settings (see console)', 'error');
    }
}

async function applyConfig() {
    const { llm_provider, model, temperature, tools_enabled, tool_mode, approval_policy, config_error } = state.config;

    // Provider (settings radio + header switcher)
    const radio = $(`input[name="provider"][value="${llm_provider}"]`);
    if (radio) radio.checked = true;
    if (els.headerProvider) els.headerProvider.value = llm_provider || 'openai';

    // Tool-calling mode
    if (els.toolModeSelect) els.toolModeSelect.value = tool_mode || 'auto';
    if (els.approvalPolicySelect) els.approvalPolicySelect.value = approval_policy || 'sensitive';
    if (config_error) showToast(config_error, 'error', 8000);

    // Local runtime fields
    if (els.ollamaBaseUrl) els.ollamaBaseUrl.value = state.config.ollama_base_url || '';
    if (els.localBaseUrl) els.localBaseUrl.value = state.config.local_openai_base_url || '';
    if (els.localApiKey) els.localApiKey.value = state.config.local_openai_api_key || '';
    if (els.localModel) els.localModel.value = state.config.local_openai_model || '';
    if (els.lapakvipBaseUrl) els.lapakvipBaseUrl.value = state.config.lapakvip_base_url || '';

    // Temperature
    if (els.temperature) {
        els.temperature.value = temperature ?? 0.7;
        els.tempValue.textContent = temperature ?? 0.7;
    }

    // Tool toggles
    if (tools_enabled) {
        for (const [tool, enabled] of Object.entries(tools_enabled)) {
            const toggle = $(`#tool-${tool}`);
            if (toggle) toggle.checked = enabled;
        }
    }
    await populateModelSelects(llm_provider, model);
}

async function saveConfigValue(key, value) {
    try {
        const res = await apiFetch(`${API_BASE}/api/config`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ [key]: value }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return true;
    } catch (e) {
        console.error('Failed to save config:', e);
        showToast(`Failed to save setting: ${e.message}`, 'error');
        return false;
    }
}

const STATIC_MODELS = {
    openai: [
        { value: 'gpt-4o-mini', label: 'GPT-4o Mini' },
        { value: 'gpt-4o', label: 'GPT-4o' },
        { value: 'gpt-4-turbo', label: 'GPT-4 Turbo' },
    ],
    anthropic: [
        { value: 'claude-sonnet-4-20250514', label: 'Claude Sonnet 4' },
        { value: 'claude-3-5-haiku-20241022', label: 'Claude 3.5 Haiku' },
        { value: 'claude-3-opus-20240229', label: 'Claude 3 Opus' },
    ],
    gemini: [
        { value: 'gemini-3-flash-preview', label: 'Gemini 3 Flash' },
        { value: 'gemini-3.1-pro-preview', label: 'Gemini 3.1 Pro' },
        { value: 'gemini-3.1-flash-lite-preview', label: 'Gemini 3.1 Flash Lite' },
        { value: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash' },
        { value: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro' },
    ],
    // Fallback only — the live list is fetched from the router when a key is set.
    lapakvip: [
        { value: 'lv/claude-sonnet-4.5', label: 'Claude Sonnet 4.5' },
        { value: 'lv/claude-haiku-4.5', label: 'Claude Haiku 4.5' },
        { value: 'lv/claude-opus-5', label: 'Claude Opus 5' },
        { value: 'lv/deepseek-3.2', label: 'DeepSeek 3.2 (cheapest)' },
        { value: 'lv/gemini-3.6-flash', label: 'Gemini 3.6 Flash' },
        { value: 'lv/glm-5', label: 'GLM-5' },
        { value: 'lv/grok-4.5', label: 'Grok 4.5' },
        { value: 'lv/auto', label: 'Auto (router picks)' },
    ],
};

// Discover models for a provider. Local runtimes (ollama/local) are queried
// live so you always see what's actually installed/loaded.
async function getModelsFor(provider) {
    if (provider === 'ollama' || provider === 'local' || provider === 'lapakvip') {
        try {
            const res = await apiFetch(`${API_BASE}/api/models/${provider}`, { signal: AbortSignal.timeout(10000) });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            const models = (data.models || []).map(m => ({ value: m, label: m }));
            if (models.length) return models;
        } catch (e) { /* endpoint offline */ }
        if (provider === 'ollama') {
            return [{ value: 'llama3.2', label: 'llama3.2 (Ollama offline?)' }];
        }
        // The router needs a key before it will list models; fall back to the
        // well-known ids so the user can still pick one and start chatting.
        if (provider === 'lapakvip') {
            return STATIC_MODELS.lapakvip;
        }
        const lm = state.config.local_openai_model || 'local-model';
        return [{ value: lm, label: `${lm} (server offline?)` }];
    }
    return STATIC_MODELS[provider] || STATIC_MODELS.openai;
}

// Populate both the header switcher and the settings model <select>.
let modelRequest = 0;
async function populateModelSelects(provider, selected) {
    const request = ++modelRequest;
    const models = await getModelsFor(provider);
    if (request !== modelRequest) return null;
    const opts = models
        .map(m => `<option value="${escapeHtml(m.value)}">${escapeHtml(m.label)}</option>`)
        .join('');
    if (els.modelSelect) els.modelSelect.innerHTML = opts;
    if (els.headerModel) els.headerModel.innerHTML = opts;
    const valid = selected && models.some(m => m.value === selected);
    const value = valid ? selected : (models[0]?.value || '');
    if (els.modelSelect) els.modelSelect.value = value;
    if (els.headerModel) els.headerModel.value = value;
    return value;
}

// Switch provider everywhere (header + settings radio) and persist.
async function setProvider(provider) {
    // Invalidate startup discovery before waiting for the settings write.
    ++modelRequest;
    if (!await saveConfigValue('llm_provider', provider)) return;
    state.config.llm_provider = provider;
    if (els.headerProvider) els.headerProvider.value = provider;
    const radio = $(`input[name="provider"][value="${provider}"]`);
    if (radio) radio.checked = true;
    const model = await populateModelSelects(provider, state.config.model);
    if (model === null) return;
    if (!await saveConfigValue('model', model)) return;
    state.config.model = model;
}

async function setModel(model) {
    if (!await saveConfigValue('model', model)) return;
    if (els.headerModel) els.headerModel.value = model;
    if (els.modelSelect) els.modelSelect.value = model;
    state.config.model = model;
}

// ─── System Prompt ───────────────────────────────────────────────────
async function loadSystemPrompt() {
    const initial = els.systemPromptInput?.value;
    try {
        const res = await apiFetch(`${API_BASE}/api/config/system-prompt`, { signal: AbortSignal.timeout(10000) });
        const data = await res.json();
        if (els.systemPromptInput && els.systemPromptInput.value === initial && data.system_prompt) {
            els.systemPromptInput.value = data.system_prompt;
        }
    } catch (e) {
        console.error('Failed to load system prompt:', e);
    }
}

async function saveSystemPrompt() {
    const prompt = els.systemPromptInput?.value || '';
    try {
        const res = await apiFetch(`${API_BASE}/api/config/system-prompt`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ system_prompt: prompt }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        showToast('System prompt saved', 'success');
    } catch (e) {
        showToast('Failed to save system prompt', 'error');
    }
}

// ─── Conversations ───────────────────────────────────────────────────
async function loadConversations() {
    const initialIds = new Set(state.conversations.map(conv => conv.id));
    try {
        const res = await apiFetch(`${API_BASE}/api/conversations`, { signal: AbortSignal.timeout(10000) });
        const data = await res.json();
        const conversations = data.conversations || [];
        const added = state.conversations.filter(conv => !initialIds.has(conv.id));
        state.conversations = [...added, ...conversations.filter(conv => !added.some(item => item.id === conv.id))];
        renderConversationList();
    } catch (e) {
        console.error('Failed to load conversations:', e);
    }
}

function renderConversationList(filter = '') {
    const list = els.conversationList;
    const filtered = filter
        ? state.conversations.filter(c =>
            c.title.toLowerCase().includes(filter.toLowerCase()))
        : state.conversations;

    if (filtered.length === 0) {
        list.innerHTML = `<div style="text-align: center; padding: 20px; color: var(--text-tertiary); font-size: 13px;">
            ${filter ? 'No matching conversations' : 'No conversations yet'}
        </div>`;
        return;
    }

    list.innerHTML = filtered.map(conv => `
        <div class="conversation-item ${conv.id === state.currentConvId ? 'active' : ''}"
             data-id="${conv.id}">
            <span class="conv-icon">💬</span>
            <span class="conv-title" data-id="${conv.id}">${escapeHtml(conv.title)}</span>
            <button class="conv-delete" data-id="${conv.id}" title="Delete">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>
                </svg>
            </button>
        </div>
    `).join('');

    // Click handlers
    list.querySelectorAll('.conversation-item').forEach(item => {
        item.addEventListener('click', (e) => {
            if (e.target.closest('.conv-delete')) return;
            openConversation(item.dataset.id);
        });
    });

    list.querySelectorAll('.conv-delete').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            await deleteConversation(btn.dataset.id);
        });
    });

    // Double-click to rename
    list.querySelectorAll('.conv-title').forEach(titleEl => {
        titleEl.addEventListener('dblclick', (e) => {
            e.stopPropagation();
            startInlineRename(titleEl);
        });
    });
}

function startInlineRename(titleEl) {
    const convId = titleEl.dataset.id;
    const oldTitle = titleEl.textContent;
    const input = document.createElement('input');
    input.type = 'text';
    input.value = oldTitle;
    input.className = 'conv-rename-input';
    input.style.cssText = 'width:100%;background:var(--bg-secondary);color:var(--text-primary);border:1px solid var(--accent);border-radius:4px;padding:2px 6px;font-size:13px;';

    titleEl.replaceWith(input);
    input.focus();
    input.select();

    const finish = async () => {
        const newTitle = input.value.trim() || oldTitle;
        if (newTitle !== oldTitle) {
            try {
                await apiFetch(`${API_BASE}/api/conversations/${convId}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ title: newTitle }),
                });
                // Update local state
                const conv = state.conversations.find(c => c.id === convId);
                if (conv) conv.title = newTitle;
                if (state.currentConvId === convId) {
                    els.chatTitle.textContent = newTitle;
                }
                showToast('Conversation renamed', 'success');
            } catch (e) {
                showToast('Failed to rename', 'error');
            }
        }
        renderConversationList();
    };

    input.addEventListener('blur', finish);
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
        if (e.key === 'Escape') { input.value = oldTitle; input.blur(); }
    });
}

async function createConversation() {
    try {
        const res = await apiFetch(`${API_BASE}/api/conversations`, { method: 'POST' });
        const conv = await res.json();
        state.conversations.unshift({
            id: conv.id,
            title: conv.title,
            message_count: 0,
        });
        renderConversationList();
        openConversation(conv.id);
        return conv.id;
    } catch (e) {
        console.error('Failed to create conversation:', e);
        showToast('Failed to create conversation', 'error');
        return null;
    }
}

async function openConversation(convId) {
    state.currentConvId = convId;

    // Close WebSocket if open
    if (state.ws) {
        state.ws.close();
        state.ws = null;
    }

    // Show chat screen
    els.welcomeScreen.classList.add('hidden');
    els.chatScreen.classList.remove('hidden');

    // Load messages
    try {
        const res = await apiFetch(`${API_BASE}/api/conversations/${convId}`);
        const conv = await res.json();
        els.chatTitle.textContent = conv.title || 'New Chat';

        // Render existing messages
        els.messagesContainer.innerHTML = '';
        for (const msg of conv.messages || []) {
            if (msg.role === 'user') {
                appendMessage('user', msg.content, false, msg.timestamp);
            } else if (msg.role === 'assistant') {
                appendMessage('assistant', msg.content, false, msg.timestamp);
            } else if (msg.role === 'tool') {
                const toolCalls = msg.tool_calls || [];
                if (toolCalls.length > 0) {
                    try {
                        appendToolResult(toolCalls[0].name, JSON.parse(msg.content));
                    } catch (e) {
                        // Skip malformed tool results
                    }
                }
            }
        }

        scrollToBottom();
    } catch (e) {
        console.error('Failed to load conversation:', e);
        showToast('Failed to load conversation', 'error');
    }

    // Connect WebSocket
    connectWebSocket(convId);

    // Update active state
    renderConversationList();

    // Close mobile sidebar
    els.sidebar.classList.remove('open');
}

async function deleteConversation(convId) {
    try {
        await apiFetch(`${API_BASE}/api/conversations/${convId}`, { method: 'DELETE' });
        state.conversations = state.conversations.filter(c => c.id !== convId);

        if (state.currentConvId === convId) {
            state.currentConvId = null;
            els.welcomeScreen.classList.remove('hidden');
            els.chatScreen.classList.add('hidden');
        }

        renderConversationList();
        showToast('Conversation deleted', 'info');
    } catch (e) {
        console.error('Failed to delete conversation:', e);
        showToast('Failed to delete', 'error');
    }
}

// ─── Export ──────────────────────────────────────────────────────────
async function exportConversation(format = 'json') {
    if (!state.currentConvId) return;
    try {
        const res = await apiFetch(`${API_BASE}/api/conversations/${state.currentConvId}/export?format=${format}`);
        const blob = await res.blob();
        const ext = format === 'markdown' ? 'md' : 'json';
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `conversation_${state.currentConvId}.${ext}`;
        a.click();
        URL.revokeObjectURL(url);
        showToast(`Exported as ${format.toUpperCase()}`, 'success');
    } catch (e) {
        showToast('Export failed', 'error');
    }
}

// ─── File Upload ─────────────────────────────────────────────────────
async function handleFileUpload(file) {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
        showToast('File too large (max 10MB)', 'error');
        return;
    }
    const formData = new FormData();
    formData.append('file', file);

    try {
        const res = await apiFetch(`${API_BASE}/api/upload`, {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (data.status === 'uploaded') {
            showToast(`Uploaded: ${data.filename}`, 'success');
            // Auto-insert a reference to the uploaded file in the message input
            const current = els.messageInput.value;
            const prefix = current ? current + '\n' : '';
            els.messageInput.value = prefix + `I've uploaded a file: ${data.path} (${formatBytes(data.size)}). Please analyze it.`;
            els.messageInput.focus();
            els.messageInput.dispatchEvent(new Event('input'));
        }
    } catch (e) {
        showToast('Upload failed', 'error');
    }
}

function formatBytes(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

// ─── WebSocket ───────────────────────────────────────────────────────
function connectWebSocket(convId) {
    // Browsers cannot set headers on a WebSocket: the token travels as a
    // subprotocol, and the server answers with the neutral "octopus.v1".
    const ws = new WebSocket(`${WS_BASE}/ws/chat/${convId}`,
        sessionToken ? ['octopus.v1', `octopus.token.${sessionToken}`] : []);

    ws.onopen = () => {
        console.log('🐙 WebSocket connected');
        state.reconnectAttempts = 0;
    };

    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        handleStreamEvent(data);
    };

    ws.onerror = (error) => {
        console.error('WebSocket error:', error);
    };

    ws.onclose = (event) => {
        console.log('WebSocket disconnected');
        // Auto-reconnect with exponential backoff
        if (state.currentConvId === convId && state.reconnectAttempts < state.maxReconnectAttempts) {
            const delay = Math.min(1000 * Math.pow(2, state.reconnectAttempts), 30000);
            state.reconnectAttempts++;
            console.log(`Reconnecting in ${delay}ms (attempt ${state.reconnectAttempts})...`);
            setTimeout(() => {
                if (state.currentConvId === convId) {
                    connectWebSocket(convId);
                }
            }, delay);
        }
    };

    state.ws = ws;
}

function stopStreaming() {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
        state.ws.send(JSON.stringify({ type: 'stop' }));
    }
    state.isStreaming = false;
    els.sendBtn.classList.remove('hidden');
    els.stopBtn.classList.add('hidden');
    els.messageInput.disabled = false;
    els.messageInput.focus();
}

// ─── Stream Event Handler ────────────────────────────────────────────
let currentAssistantEl = null;
let currentAssistantText = '';

let renderScheduled = false;
function scheduleRender() {
    if (renderScheduled) return;
    renderScheduled = true;
    requestAnimationFrame(() => {
        renderScheduled = false;
        if (currentAssistantEl) updateMessageContent(currentAssistantEl, currentAssistantText);
    });
}

function handleStreamEvent(event) {
    switch (event.type) {
        case 'text':
            if (!currentAssistantEl) {
                currentAssistantEl = appendMessage('assistant', '', true);
                currentAssistantText = '';
            }
            currentAssistantText += event.content;
            scheduleRender();              // coalesce re-renders (avoids O(n²) reparsing)
            scrollToBottom();
            break;

        case 'tool_start':
            // Text after the tool call belongs below it, in a new bubble.
            if (currentAssistantEl) {
                updateMessageContent(currentAssistantEl, currentAssistantText);
                finalizeMessage(currentAssistantEl);
                currentAssistantEl = null;
                currentAssistantText = '';
            }
            appendToolCall(event.tool, event.arguments, event.id);
            addTimelineItem(event.tool, event.id);
            scrollToBottom();
            break;

        case 'tool_result':
            updateToolResult(event.id, event.result, event.duration_ms);
            updateTimelineItem(event.id, event.result && event.result.status, event.duration_ms);
            scrollToBottom();
            break;

        case 'retry':
            showToast(`Provider error — retrying (${event.attempt}/${event.max}) in ${event.delay}s`, 'warning', 4000);
            break;

        case 'plan':
            renderPlan(event.steps);
            break;

        case 'approval_request':
            appendApprovalRequest(event);
            scrollToBottom();
            break;

        case 'approval_expired':
            settleApproval(event.id, 'expired');
            break;

        case 'status':
            // Final task status reported by the backend (not inferred by the UI).
            renderTurnSummary(event);
            if (event.status === 'incomplete') {
                showToast(`Task incomplete: ${INCOMPLETE_REASONS[event.reason] || 'limit reached'}`, 'warning', 6000);
            } else if (event.status === 'error') showToast('Task ended with an error', 'error');
            break;

        case 'error':
            if (!currentAssistantEl) {
                currentAssistantEl = appendMessage('assistant', '', true);
                currentAssistantText = '';
            }
            currentAssistantText += `\n\n⚠️ **Error:** ${event.content}`;
            updateMessageContent(currentAssistantEl, currentAssistantText);
            showToast(event.content, 'error');
            scrollToBottom();
            break;

        case 'done':
            liveToolCards.clear();
            liveTimelineItems.clear();
            loadAudit();
            if (currentAssistantEl) {
                updateMessageContent(currentAssistantEl, currentAssistantText);
                finalizeMessage(currentAssistantEl);
            }
            state.isStreaming = false;
            currentAssistantEl = null;
            currentAssistantText = '';
            els.sendBtn.classList.remove('hidden');
            els.stopBtn.classList.add('hidden');
            els.sendBtn.disabled = false;
            els.messageInput.disabled = false;
            els.messageInput.focus();

            const typing = els.messagesContainer.querySelector('.typing-indicator-wrapper');
            if (typing) typing.remove();

            loadConversations();
            break;
    }
}

// ─── Agent Activity Panel ────────────────────────────────────────────────
// Live tool cards keyed by the tool-call id of the CURRENT turn. Some
// providers (Ollama, local servers) reuse ids like "call_0_x" every turn, so
// DOM ids / getElementById would update a stale card from an earlier turn.
const liveToolCards = new Map();
const liveTimelineItems = new Map();

const TOOL_ICONS = {
    shell_execute: '🐚', file_operations: '📁', web_browse: '🌐',
    code_execute: '💻', search_web: '🔍', image_generate: '🎨',
    update_plan: '🗺️', delegate_task: '🤝',
};

function openActivityPanel() {
    if (els.activityPanel) els.activityPanel.classList.add('open');
}

function renderPlan(steps) {
    if (!els.activityPlan || !Array.isArray(steps)) return;
    openActivityPanel();
    if (!steps.length) {
        els.activityPlan.innerHTML = '<li class="activity-empty">No active plan yet.</li>';
        return;
    }
    const marker = { pending: '○', in_progress: '◐', done: '●' };
    els.activityPlan.innerHTML = steps.map(s => `
        <li class="plan-item plan-${s.status || 'pending'}">
            <span class="plan-marker">${marker[s.status] || '○'}</span>
            <span class="plan-text">${escapeHtml(s.title || '')}</span>
        </li>`).join('');
}

function clearActivity() {
    if (els.activityTimeline)
        els.activityTimeline.innerHTML = '<div class="activity-empty">Tool activity will appear here.</div>';
}

function addTimelineItem(tool, id) {
    if (!els.activityTimeline) return;
    const empty = els.activityTimeline.querySelector('.activity-empty');
    if (empty) empty.remove();
    const item = document.createElement('div');
    item.className = 'timeline-item running';
    liveTimelineItems.set(id, item);
    item.innerHTML =
        `<span class="tl-icon">${TOOL_ICONS[tool] || '🦑'}</span>` +
        `<span class="tl-name">${escapeHtml((tool || '').replace(/_/g, ' '))}</span>` +
        `<span class="tl-status">running</span>`;
    els.activityTimeline.appendChild(item);
    openActivityPanel();
}

function formatDuration(ms) {
    if (typeof ms !== 'number' || !isFinite(ms)) return '';
    return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
}

function updateTimelineItem(id, status, durationMs) {
    const item = liveTimelineItems.get(id);
    if (!item) return;
    const ok = status === 'success';
    item.className = `timeline-item ${ok ? 'done' : 'failed'}`;
    const st = item.querySelector('.tl-status');
    const took = formatDuration(durationMs);
    if (st) st.textContent = (ok ? 'done' : (status || 'error')) + (took ? ` · ${took}` : '');
}

// ─── Observability: turn summary + audit log ─────────────────────────
const INCOMPLETE_REASONS = {
    max_iterations: 'step limit reached',
    tool_budget: 'tool-call budget for this turn used up',
    time_budget: 'time budget for this turn used up',
};
const STATUS_ICONS = { completed: '✅', incomplete: '⚠️', cancelled: '⏹️', error: '❌' };

function renderTurnSummary(event) {
    if (!els.activitySummary) return;
    const box = document.createElement('div');
    box.className = `turn-summary-card status-${event.status}`;
    const head = document.createElement('div');
    head.className = 'turn-summary-status';
    head.textContent = `${STATUS_ICONS[event.status] || '•'} ${event.status}`
        + (event.reason ? ` — ${INCOMPLETE_REASONS[event.reason] || event.reason}` : '');
    const meta = document.createElement('div');
    meta.className = 'turn-summary-meta';
    const bits = [];
    if (typeof event.tool_calls === 'number') bits.push(`${event.tool_calls} tool call${event.tool_calls === 1 ? '' : 's'}`);
    if (typeof event.duration_ms === 'number') bits.push(formatDuration(event.duration_ms));
    meta.textContent = bits.join(' · ');
    box.append(head, meta);
    els.activitySummary.replaceChildren(box);
}

async function loadAudit() {
    if (!els.activityAudit) return;
    try {
        const res = await apiFetch(`${API_BASE}/api/audit?limit=30`, { signal: AbortSignal.timeout(10000) });
        if (!res.ok) return;
        const { entries = [] } = await res.json();
        if (!entries.length) return;
        const rows = entries.slice().reverse().map((e) => {
            const row = document.createElement('div');
            const ok = e.status === 'success';
            row.className = `audit-row ${ok ? 'ok' : 'bad'}`;
            const when = document.createElement('span');
            when.className = 'audit-time';
            when.textContent = (e.ts || '').slice(11, 19);
            const what = document.createElement('span');
            what.className = 'audit-tool';
            what.textContent = String(e.tool || '').replace(/_/g, ' ');
            what.title = e.arguments || '';
            const how = document.createElement('span');
            how.className = 'audit-outcome';
            const approval = e.approval && e.approval !== 'not_required' ? `${e.approval} · ` : '';
            how.textContent = `${approval}${e.code || e.status || '?'} · ${formatDuration(e.duration_ms)}`;
            row.append(when, what, how);
            return row;
        });
        els.activityAudit.replaceChildren(...rows);
    } catch (e) { /* the panel is best effort */ }
}

// ─── Settings: MCP status + long-term memory inspector ───────────────
async function loadMcpStatus() {
    if (!els.mcpStatus) return;
    try {
        const res = await apiFetch(`${API_BASE}/api/mcp`, { signal: AbortSignal.timeout(10000) });
        if (!res.ok) return;
        const { servers = {} } = await res.json();
        const names = Object.keys(servers);
        if (!names.length) {
            els.mcpStatus.textContent = 'No MCP servers configured.';
            return;
        }
        els.mcpStatus.replaceChildren(...names.map((name) => {
            const s = servers[name] || {};
            const row = document.createElement('div');
            row.className = `mcp-row state-${s.state}`;
            row.textContent = `${name}: ${s.state}` + (s.state === 'running' ? ` · ${s.tools} tools · ${s.protocol || ''}` : '')
                + (s.error ? ` — ${s.error}` : '');
            return row;
        }));
    } catch (e) { els.mcpStatus.textContent = 'Could not load MCP status.'; }
}

let memoryOffset = null;

async function loadMemories(reset = true) {
    if (!els.memoryList) return;
    if (reset) { memoryOffset = null; els.memoryList.replaceChildren(); }
    const qs = memoryOffset ? `&offset=${encodeURIComponent(memoryOffset)}` : '';
    try {
        const res = await apiFetch(`${API_BASE}/api/memory?limit=25${qs}`, { signal: AbortSignal.timeout(15000) });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const page = await res.json();
        if (!page.enabled) {
            els.memoryList.textContent = 'Vector memory is disabled on this server.';
            els.memoryMore?.classList.add('hidden');
            return;
        }
        if (reset && !page.items.length) els.memoryList.textContent = 'Nothing remembered yet.';
        for (const item of page.items) els.memoryList.appendChild(renderMemoryItem(item));
        memoryOffset = page.next_offset;
        els.memoryMore?.classList.toggle('hidden', !memoryOffset);
        if (els.memoryLoad) els.memoryLoad.textContent = `Refresh (${page.total} stored)`;
    } catch (e) {
        showToast('Could not load memories', 'error');
    }
}

function renderMemoryItem(item) {
    const row = document.createElement('div');
    row.className = 'memory-item';
    const text = document.createElement('div');
    text.className = 'memory-text';
    text.textContent = item.content;
    const meta = document.createElement('div');
    meta.className = 'memory-meta';
    const when = item.timestamp ? new Date(item.timestamp * 1000).toLocaleString() : '';
    meta.textContent = [item.role, when, item.conv_id ? `chat ${String(item.conv_id).slice(0, 8)}` : '']
        .filter(Boolean).join(' · ');
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'memory-delete';
    del.textContent = 'Forget';
    del.addEventListener('click', async () => {
        del.disabled = true;
        const res = await apiFetch(`${API_BASE}/api/memory/${encodeURIComponent(item.id)}`, { method: 'DELETE' });
        if (res.ok) row.remove();
        else { del.disabled = false; showToast('Could not delete memory', 'error'); }
    });
    row.append(text, meta, del);
    return row;
}

// ─── Message Rendering ──────────────────────────────────────────────
function appendMessage(role, content, isStreaming = false, timestamp = null) {
    const avatar = role === 'user' ? '👤' : '🐙';
    const div = document.createElement('div');
    div.className = `message ${role}`;

    const timeStr = timestamp ? formatTimestamp(timestamp) : '';
    const timeHtml = timeStr ? `<span class="message-time">${timeStr}</span>` : '';

    div.innerHTML = `
        <div class="message-avatar">${avatar}</div>
        <div class="message-body">
            <div class="message-content">${
                isStreaming ? '<div class="typing-indicator"><span></span><span></span><span></span></div>' :
                renderMarkdown(content)
            }</div>
            ${timeHtml}
        </div>
    `;
    els.messagesContainer.appendChild(div);
    if (!isStreaming && content) finalizeMessage(div);
    return div;
}

function formatTimestamp(ts) {
    const date = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
    if (isNaN(date.getTime())) return '';
    const now = new Date();
    const diffMs = now - date;
    const diffMin = Math.floor(diffMs / 60000);
    if (diffMin < 1) return 'just now';
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr}h ago`;
    return date.toLocaleDateString();
}

function updateMessageContent(el, text) {
    const contentEl = el.querySelector('.message-content');
    if (contentEl) {
        contentEl.innerHTML = renderMarkdown(text);
    }
}

function appendToolCall(toolName, args, id) {
    // Tool name and arguments come from the model (prompt-injectable):
    // build the card with textContent only, never innerHTML.
    const name = String(toolName || 'tool');
    let argsStr;
    try { argsStr = JSON.stringify(args, null, 2); } catch (e) { argsStr = String(args); }

    const div = document.createElement('div');
    div.className = 'tool-call';
    liveToolCards.set(id, div);

    const header = document.createElement('div');
    header.className = 'tool-call-header';
    const icon = document.createElement('span');
    icon.className = 'tool-icon';
    icon.textContent = TOOL_ICONS[name] || '🦑';
    const label = document.createElement('span');
    label.className = 'tool-name';
    label.textContent = name.replace(/_/g, ' ');
    const status = document.createElement('span');
    status.className = 'tool-status running';
    status.textContent = 'Running...';
    header.append(icon, label, status);

    const body = document.createElement('div');
    body.className = 'tool-call-body';
    const argsTitle = document.createElement('strong');
    argsTitle.textContent = 'Arguments:';
    const argsPre = document.createElement('div');
    argsPre.className = 'tool-args';
    argsPre.textContent = argsStr;
    const resultTitle = document.createElement('strong');
    resultTitle.textContent = 'Result:';
    const resultPre = document.createElement('div');
    resultPre.className = 'tool-result';
    resultPre.textContent = 'Waiting...';
    body.append(argsTitle, document.createTextNode('\n'), argsPre, document.createTextNode('\n\n'),
                resultTitle, document.createTextNode('\n'), resultPre);

    header.addEventListener('click', () => body.classList.toggle('expanded'));
    div.append(header, body);
    els.messagesContainer.appendChild(div);
}

function updateToolResult(id, result, durationMs) {
    const toolEl = liveToolCards.get(id);
    if (!toolEl) return;

    const status = toolEl.querySelector('.tool-status');
    const resultEl = toolEl.querySelector('.tool-result');
    const body = toolEl.querySelector('.tool-call-body');
    const icon = toolEl.querySelector('.tool-icon');

    const st = result && result.status;
    const isSuccess = st === 'success';
    status.className = `tool-status ${isSuccess ? 'success' : 'error'}`;
    status.textContent = isSuccess ? 'Complete'
        : st === 'blocked' ? 'Blocked' : st === 'incomplete' ? 'Incomplete' : 'Error';
    if (typeof durationMs === 'number' && durationMs > 0) status.title = `took ${formatDuration(durationMs)}`;
    icon.classList.add('done');

    let resultStr;
    try { resultStr = JSON.stringify(result, null, 2); } catch (e) { resultStr = String(result); }
    if (resultEl) resultEl.textContent = resultStr;
    body.classList.add('expanded');
}

// ─── Approval requests (human-in-the-loop) ──────────────────────────
const RISK_LABELS = {
    sensitive: 'Sensitive action',
    destructive: 'Destructive action',
    reversible: 'Reversible change',
    read: 'Read-only',
};

function appendApprovalRequest(event) {
    const card = document.createElement('div');
    card.className = `approval-card risk-${String(event.risk || 'sensitive').replace(/[^a-z]/g, '')}`;
    card.id = `approval-${event.id}`;

    const title = document.createElement('div');
    title.className = 'approval-title';
    title.textContent = `${RISK_LABELS[event.risk] || 'Action'} needs your approval: ${String(event.tool || '').replace(/_/g, ' ')}`;

    const args = document.createElement('pre');
    args.className = 'approval-args';
    try { args.textContent = JSON.stringify(event.arguments, null, 2); }
    catch (e) { args.textContent = String(event.arguments); }

    const note = document.createElement('div');
    note.className = 'approval-note';
    note.textContent = 'Check the exact arguments above. The request may have been influenced by web pages or files the agent read.';

    const actions = document.createElement('div');
    actions.className = 'approval-actions';
    const approveBtn = document.createElement('button');
    approveBtn.className = 'btn btn-sm approval-approve';
    approveBtn.textContent = 'Approve';
    const denyBtn = document.createElement('button');
    denyBtn.className = 'btn btn-sm approval-deny';
    denyBtn.textContent = 'Deny';
    const respond = (approved) => {
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
            state.ws.send(JSON.stringify({ type: 'approval_response', id: event.id, approved }));
        }
        settleApproval(event.id, approved ? 'approved' : 'denied');
    };
    approveBtn.addEventListener('click', () => respond(true));
    denyBtn.addEventListener('click', () => respond(false));
    actions.append(approveBtn, denyBtn);

    card.append(title, args, note, actions);
    els.messagesContainer.appendChild(card);
    approveBtn.focus();
}

function settleApproval(id, outcome) {
    const card = document.getElementById(`approval-${id}`);
    if (!card || card.dataset.settled) return;
    card.dataset.settled = outcome;
    card.classList.add(`approval-${outcome}`);
    card.querySelectorAll('button').forEach(b => { b.disabled = true; });
    const result = document.createElement('div');
    result.className = 'approval-outcome';
    result.textContent = outcome === 'approved' ? 'Approved' : outcome === 'denied' ? 'Denied' : 'Expired (denied)';
    card.appendChild(result);
}

// Render an already-finished tool call when replaying a saved conversation.
// Live turns use appendToolCall + updateToolResult (they have a streaming id);
// history has only the stored name and result, so it renders in one shot.
function appendToolResult(toolName, result) {
    const name = String(toolName || 'tool');
    const icon = TOOL_ICONS[name] || '🦑';
    const status = result && result.status;
    const ok = status === 'success';
    const label = ok ? 'Complete' : (status === 'blocked' ? 'Blocked' : 'Error');

    let resultStr;
    try {
        resultStr = JSON.stringify(result, null, 2);
    } catch (e) {
        resultStr = String(result);
    }

    const div = document.createElement('div');
    div.className = 'tool-call';

    const header = document.createElement('div');
    header.className = 'tool-call-header';

    const iconEl = document.createElement('span');
    iconEl.className = 'tool-icon done';
    iconEl.textContent = icon;

    const nameEl = document.createElement('span');
    nameEl.className = 'tool-name';
    nameEl.textContent = name.replace(/_/g, ' ');

    const statusEl = document.createElement('span');
    statusEl.className = `tool-status ${ok ? 'success' : 'error'}`;
    statusEl.textContent = label;

    header.append(iconEl, nameEl, statusEl);

    const body = document.createElement('div');
    body.className = 'tool-call-body';
    // textContent keeps stored tool output as inert text, never markup.
    body.textContent = `Result:\n${resultStr}`;

    header.addEventListener('click', () => body.classList.toggle('expanded'));

    div.append(header, body);
    els.messagesContainer.appendChild(div);
    return div;
}

// ─── Markdown Rendering ─────────────────────────────────────────────
function renderMarkdown(text) {
    if (!text) return '';
    let raw;
    try {
        raw = window.marked
            ? marked.parse(text, { breaks: true, gfm: true })
            : '<p>' + escapeHtml(text).replace(/\n/g, '<br>') + '</p>';
    } catch (e) {
        raw = '<p>' + escapeHtml(text).replace(/\n/g, '<br>') + '</p>';
    }
    // Never render unsanitized HTML: without DOMPurify, show escaped text.
    if (!window.DOMPurify) return '<p>' + escapeHtml(text).replace(/\n/g, '<br>') + '</p>';
    return DOMPurify.sanitize(raw, { ADD_ATTR: ['target', 'rel'] });
}

// Decorate code blocks (language header + copy button) and syntax-highlight.
// Run once a message is complete, not on every streamed token.
function enhanceCodeBlocks(container) {
    if (!container) return;
    container.querySelectorAll('pre > code').forEach(code => {
        const pre = code.parentElement;
        const alreadyWrapped = pre.parentElement &&
            pre.parentElement.classList.contains('code-block-wrapper');
        if (!alreadyWrapped) {
            const langMatch = (code.className || '').match(/language-([\w-]+)/);
            const lang = langMatch ? langMatch[1] : 'code';
            const id = 'code-' + Math.random().toString(36).slice(2, 11);
            code.id = id;
            const wrapper = document.createElement('div');
            wrapper.className = 'code-block-wrapper';
            const header = document.createElement('div');
            header.className = 'code-block-header';
            header.innerHTML =
                `<span class="code-lang">${escapeHtml(lang)}</span>` +
                `<button class="btn-copy-code" data-code-id="${id}" onclick="copyCodeBlock('${id}')" title="Copy">` +
                `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">` +
                `<rect x="9" y="9" width="13" height="13" rx="2" ry="2"/>` +
                `<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>`;
            pre.parentElement.insertBefore(wrapper, pre);
            wrapper.appendChild(header);
            wrapper.appendChild(pre);
        }
        if (typeof hljs !== 'undefined' && !code.dataset.highlighted) {
            try { hljs.highlightElement(code); code.dataset.highlighted = 'true'; } catch (e) {}
        }
    });
    container.querySelectorAll('a[href]').forEach(a => {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
    });
}

function finalizeMessage(el) {
    const contentEl = el && el.querySelector('.message-content');
    if (contentEl) enhanceCodeBlocks(contentEl);
}

// Global function for copy code button onclick
window.copyCodeBlock = function(id) {
    const codeEl = document.getElementById(id);
    if (!codeEl) return;
    const text = codeEl.textContent;
    navigator.clipboard.writeText(text).then(() => {
        const btn = document.querySelector(`[data-code-id="${id}"]`);
        if (btn) {
            btn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <polyline points="20 6 9 17 4 12"/>
            </svg> Copied!`;
            setTimeout(() => {
                btn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
                </svg> Copy`;
            }, 2000);
        }
        showToast('Copied to clipboard', 'success', 1500);
    });
};

// ─── Send Message ────────────────────────────────────────────────────
async function sendMessage() {
    const text = els.messageInput.value.trim();
    if (!text || state.isStreaming) return;

    // Create conversation if needed
    if (!state.currentConvId) {
        const convId = await createConversation();
        if (!convId) return;
    }

    // If WebSocket isn't connected, reconnect
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
        connectWebSocket(state.currentConvId);
        const opened = await new Promise(resolve => {
            const deadline = Date.now() + 10000;
            const check = () => {
                if (state.ws.readyState === WebSocket.OPEN) resolve(true);
                else if (Date.now() > deadline || state.ws.readyState === WebSocket.CLOSED) resolve(false);
                else setTimeout(check, 100);
            };
            check();
        });
        if (!opened) {
            showToast('Could not connect to the agent (WebSocket). Is the backend running?', 'error');
            return;
        }
    }

    // Add user message to UI
    appendMessage('user', text, false, Date.now() / 1000);
    els.messageInput.value = '';
    els.messageInput.style.height = 'auto';
    clearActivity();              // fresh tentacle timeline for this turn
    scrollToBottom();

    // Send via WebSocket
    state.isStreaming = true;
    els.sendBtn.classList.add('hidden');
    els.stopBtn.classList.remove('hidden');
    els.messageInput.disabled = true;

    state.ws.send(JSON.stringify({ content: text }));
}

// ─── Keyboard Shortcuts ──────────────────────────────────────────────
function setupKeyboardShortcuts() {
    document.addEventListener('keydown', (e) => {
        // Ctrl+N / Cmd+N — New chat
        if ((e.ctrlKey || e.metaKey) && e.key === 'n') {
            e.preventDefault();
            createConversation();
        }
        // Ctrl+K / Cmd+K — Focus search
        if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
            e.preventDefault();
            els.searchConversations.focus();
        }
        // Escape — Close modals
        if (e.key === 'Escape') {
            if (!els.settingsModal.classList.contains('hidden')) {
                els.settingsModal.classList.add('hidden');
            }
            if (els.sidebar.classList.contains('open')) {
                els.sidebar.classList.remove('open');
            }
        }
    });
}

// ─── Event Listeners ─────────────────────────────────────────────────
function setupEventListeners() {
    // Send message
    els.sendBtn.addEventListener('click', sendMessage);
    els.messageInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendMessage();
        }
    });

    // Stop streaming
    if (els.stopBtn) {
        els.stopBtn.addEventListener('click', stopStreaming);
    }

    // New chat
    els.newChatBtn.addEventListener('click', async () => {
        await createConversation();
    });

    // Settings
    els.auditRefresh?.addEventListener('click', loadAudit);
    els.memoryLoad?.addEventListener('click', () => loadMemories(true));
    els.memoryMore?.addEventListener('click', () => loadMemories(false));

    els.settingsBtn.addEventListener('click', () => {
        els.settingsModal.classList.remove('hidden');
        loadMcpStatus();
    });

    els.closeSettings.addEventListener('click', () => {
        els.settingsModal.classList.add('hidden');
    });

    // Close modal on overlay click
    els.settingsModal.querySelector('.modal-overlay').addEventListener('click', () => {
        els.settingsModal.classList.add('hidden');
    });

    // Provider change (settings radio + header switcher kept in sync)
    $$('input[name="provider"]').forEach(radio => {
        radio.addEventListener('change', (e) => setProvider(e.target.value));
    });
    els.modelSelect.addEventListener('change', (e) => setModel(e.target.value));

    if (els.headerProvider) {
        els.headerProvider.addEventListener('change', (e) => setProvider(e.target.value));
    }
    if (els.headerModel) {
        els.headerModel.addEventListener('change', (e) => setModel(e.target.value));
    }
    if (els.refreshModels) {
        els.refreshModels.addEventListener('click', async () => {
            const provider = els.headerProvider ? els.headerProvider.value : state.config.llm_provider;
            await populateModelSelects(provider, state.config.model);
            showToast('Models refreshed', 'info', 1500);
        });
    }

    // Agent Activity panel toggle/close
    if (els.activityToggle) {
        els.activityToggle.addEventListener('click', () =>
            els.activityPanel && els.activityPanel.classList.toggle('open'));
    }
    if (els.activityClose) {
        els.activityClose.addEventListener('click', () =>
            els.activityPanel && els.activityPanel.classList.remove('open'));
    }

    // Tool-calling mode
    if (els.toolModeSelect) {
        els.toolModeSelect.addEventListener('change', async (e) => {
            if (!await saveConfigValue('tool_mode', e.target.value)) return;
            state.config.tool_mode = e.target.value;
        });
    }

    // Approval policy
    if (els.approvalPolicySelect) {
        els.approvalPolicySelect.addEventListener('change', async (e) => {
            if (!await saveConfigValue('approval_policy', e.target.value)) return;
            state.config.approval_policy = e.target.value;
        });
    }

    // Generic config-key save buttons (local runtime endpoints, etc.)
    $$('[data-config-key]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const key = btn.dataset.configKey;
            const input = $(`#${btn.dataset.configInput}`);
            if (!input) return;
            const value = input.value.trim();
            if (!await saveConfigValue(key, value)) return;
            state.config[key] = value;
            const orig = btn.textContent;
            btn.textContent = '✓ Saved';
            showToast('Saved', 'success', 1200);
            setTimeout(() => { btn.textContent = orig; }, 1500);
        });
    });

    // Temperature
    els.temperature.addEventListener('input', (e) => {
        els.tempValue.textContent = e.target.value;
    });

    els.temperature.addEventListener('change', async (e) => {
        await saveConfigValue('temperature', parseFloat(e.target.value));
    });

    // API key save buttons
    $$('.btn-save-key').forEach(btn => {
        btn.addEventListener('click', async () => {
            const provider = btn.dataset.provider;
            if (!provider) return; // Skip non-API-key save buttons
            const input = $(`#${provider}-key`);
            if (!input) return;
            const key = input.value.trim();

            if (!key) return;

            try {
                const res = await apiFetch(`${API_BASE}/api/config/apikey`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider, key }),
                });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                btn.textContent = '✓ Saved';
                btn.style.background = 'var(--tentacle-green)';
                showToast(`${provider} API key saved`, 'success');
                setTimeout(() => {
                    btn.textContent = 'Save';
                    btn.style.background = '';
                }, 2000);
            } catch (e) {
                btn.textContent = '✗ Error';
                showToast(`Failed to save API key: ${e.message}`, 'error');
                setTimeout(() => { btn.textContent = 'Save'; }, 2000);
            }
        });
    });

    // System prompt save
    if (els.saveSystemPrompt) {
        els.saveSystemPrompt.addEventListener('click', saveSystemPrompt);
    }

    // Tool toggles
    $$('.tool-toggle input').forEach(toggle => {
        toggle.addEventListener('change', async () => {
            const tools = {};
            $$('.tool-toggle input').forEach(t => {
                const name = t.id.replace('tool-', '');
                tools[name] = t.checked;
            });
            await saveConfigValue('tools_enabled', tools);
        });
    });

    // Search conversations
    els.searchConversations.addEventListener('input', (e) => {
        renderConversationList(e.target.value);
    });

    // Mobile sidebar toggle
    if (els.toggleSidebar) {
        els.toggleSidebar.addEventListener('click', () => {
            els.sidebar.classList.toggle('open');
        });
    }

    // Capability cards (quick prompts)
    $$('.capability-card').forEach(card => {
        card.addEventListener('click', async () => {
            const prompt = card.dataset.prompt;
            if (!state.currentConvId) {
                await createConversation();
            }
            els.messageInput.value = prompt;
            sendMessage();
        });
    });

    // Export button
    if (els.exportBtn) {
        els.exportBtn.addEventListener('click', () => {
            exportConversation('markdown');
        });
    }

    // File upload
    if (els.fileUploadInput) {
        els.fileUploadInput.addEventListener('change', (e) => {
            if (e.target.files.length > 0) {
                handleFileUpload(e.target.files[0]);
                e.target.value = ''; // Reset
            }
        });
    }

    // Theme toggle
    if (els.themeToggleBtn) {
        els.themeToggleBtn.addEventListener('click', toggleTheme);
    }
}

// ─── Textarea Auto-resize ────────────────────────────────────────────
function setupTextareaAutoResize() {
    els.messageInput.addEventListener('input', () => {
        els.messageInput.style.height = 'auto';
        els.messageInput.style.height = Math.min(els.messageInput.scrollHeight, 200) + 'px';
    });
}

// ─── Utilities ───────────────────────────────────────────────────────
function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function scrollToBottom() {
    requestAnimationFrame(() => {
        els.messagesContainer.scrollTop = els.messagesContainer.scrollHeight;
    });
}
