// Runs the REAL frontend/public/loading-manager.js under Node with a stub
// browser, and reports where each completion scenario leaves the page.
// Driven by tests/frontend/test_loading_page_handover.py.
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'frontend', 'public', 'loading-manager.js'), 'utf8');

function scenario({ appUp, frontendOptional, metadata = {}, redirectUrl, entry }) {
    const navigations = [];
    const fetched = [];
    const location = {};
    Object.defineProperty(location, 'href', { set: (v) => navigations.push(v), get: () => 'http://localhost:8080/' });
    const sandbox = {
        console: { log() {}, warn() {}, error() {}, debug() {} },
        document: { readyState: 'loading', addEventListener() {}, getElementById: () => null },
        window: { addEventListener() {}, location },
        URLSearchParams, AbortSignal, AbortController, setTimeout, clearTimeout, setInterval, clearInterval, Date, Math, Promise,
        fetch: async (url) => {
            fetched.push(String(url));
            if (String(url).includes(':3000')) {
                if (!appUp) throw new TypeError('Failed to fetch');      // connection refused
                return { ok: true, status: 200 };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        },
    };
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(source + '\n;globalThis.__cls = JARVISLoadingManager;', sandbox);
    const m = Object.create(sandbox.__cls.prototype);       // the real methods, no DOM constructor
    const el = () => ({ textContent: '', innerHTML: '', className: '', style: {} });
    m.config = { httpProtocol: 'http:', hostname: 'localhost', mainAppPort: 3000, backendPort: 8010, frontendOptional };
    m.state = { redirecting: false, progress: 50, targetProgress: 50 };
    m.elements = { subtitle: el(), statusMessage: el(), statusText: el(), progressBar: el(), progressPercentage: el() };
    m.updateProgressBar = () => {};
    m.addLogEntry = () => {};
    m.cleanup = () => {};
    m.sleep = async () => {};
    m.quickBackendCheck = async () => true;
    m.waitForBackendOperational = async () => true;
    m.testWebSocket = async () => true;
    m.showBackendFallbackButton = () => {};
    m._startFrontendRetry = () => { m.__retrying = true; };
    m._beginMatrixTransition = () => {};
    const run = entry === 'quick'
        ? m.quickRedirectToApp()
        : m.handleCompletion(true, redirectUrl, 'JARVIS startup complete', metadata);
    return run.then(() => ({
        navigations,
        message: m.elements.statusMessage.innerHTML || m.elements.statusMessage.textContent,
        subtitle: m.elements.subtitle.textContent,
        retrying: m.__retrying === true,
        probedApp: fetched.some((u) => u.includes(':3000')),
    }));
}

const AUTHORITATIVE = { final: true, supervisor_verified: true, authority: 'unified_supervisor' };
const cases = {
    // The kernel's own broadcast when the frontend is declared off (2026-11-10).
    api_only_declared: { appUp: false, frontendOptional: true, metadata: { ...AUTHORITATIVE, api_only: true, frontend_failed: false } },
    // "Optional" alone, app not there: the path that redirected to a dead port.
    optional_app_down: { appUp: false, frontendOptional: true, metadata: { ...AUTHORITATIVE } },
    optional_app_up: { appUp: true, frontendOptional: true, metadata: { ...AUTHORITATIVE } },
    required_app_up: { appUp: true, frontendOptional: false, metadata: { ...AUTHORITATIVE } },
    // API-only declared, but the app happens to be running: hand over.
    api_only_app_up: { appUp: true, frontendOptional: true, metadata: { ...AUTHORITATIVE, api_only: true } },
    frontend_failed: { appUp: false, frontendOptional: false, metadata: { ...AUTHORITATIVE, api_only: true, frontend_failed: true } },
    // The polling path: only the backend WebSocket was verified.
    quick_optional_app_down: { appUp: false, frontendOptional: true, entry: 'quick' },
    quick_required_app_down: { appUp: false, frontendOptional: false, entry: 'quick' },
    quick_app_up: { appUp: true, frontendOptional: true, entry: 'quick' },
    // The kernel names the destination: that is what gets probed and opened.
    kernel_redirect_url: { appUp: true, frontendOptional: false, metadata: { ...AUTHORITATIVE }, redirectUrl: 'http://localhost:3000/app' },
};

(async () => {
    const out = {};
    for (const [name, spec] of Object.entries(cases)) {
        out[name] = await scenario(spec);
    }
    process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
