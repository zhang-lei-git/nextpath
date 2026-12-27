"""Isolated tests for P3-B browser 1-click bookmarklet -> /ops/ social-import flow.

Covers:
  1. Static XSS guardrails (zero innerHTML / outerHTML / insertAdjacentHTML / document.write)
  2. Bookmarklet generator & live execution in Node VM across 5 domain->platform mappings,
     selection-first extraction, 1500-char + URL-length safe truncation & emoji safety
  3. /ops/ receiver auto-prefill, splitMode='single', history.replaceState cleanup,
     XSS payload pure-text neutralization, unsafe URL rejection, non-admin blocking,
     and strict zero auto-commit
  4. /ops/login hash preservation (and rejection of unrelated/open-redirect hashes)
  5. End-to-end /ops/ FastAPI auth (401), RBAC (403), CSRF (403), and read-only preview
     vs explicit admin commit on an isolated temporary SQLite database
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import Base
from app.main import app as backend_app

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_PORTAL_MAIN = REPO_ROOT / "backend" / "admin_portal" / "main.py"
EVIDENCE_CALIBRATION_JS = (
    REPO_ROOT / "backend" / "admin_portal" / "static" / "evidence-calibration.js"
)
APP_JS = REPO_ROOT / "backend" / "admin_portal" / "static" / "app.js"
LOGIN_JS = REPO_ROOT / "backend" / "admin_portal" / "static" / "login.js"
INDEX_HTML = REPO_ROOT / "backend" / "admin_portal" / "static" / "index.html"
LOGIN_HTML = REPO_ROOT / "backend" / "admin_portal" / "static" / "login.html"


def _load_module(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _create_all_tables(db_url: str) -> None:
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


def _make_session_override(db_url: str):
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _override_get_session():
        async with factory() as session:
            yield session

    return engine, factory, _override_get_session


def _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module) -> None:
    real_async_client = httpx.AsyncClient

    def _asgi_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_async_client(
            *args,
            transport=httpx.ASGITransport(app=backend_app),
            **kwargs,
        )

    monkeypatch.setattr(admin_module.httpx, "AsyncClient", _asgi_client)


# ---------------------------------------------------------------------------
# 1. Static Security Guardrails (Zero Unsafe DOM Sinks)
# ---------------------------------------------------------------------------


def test_p3_b_static_assets_have_zero_unsafe_dom_sinks():
    """evidence-calibration.js and login.js must strictly avoid innerHTML/outerHTML/etc."""
    ec_source = EVIDENCE_CALIBRATION_JS.read_text(encoding="utf-8")
    login_source = LOGIN_JS.read_text(encoding="utf-8")
    for label, src in (("evidence-calibration.js", ec_source), ("login.js", login_source)):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            assert forbidden not in src, f"Forbidden DOM sink {forbidden} found in {label}"

    assert "1 秒采集书签（Bookmarklet）" in ec_source
    assert "history.replaceState" in ec_source
    assert "window.open(" in ec_source
    assert "web_public" in ec_source
    assert "evidence-calibration.js?v=20261227-5" in INDEX_HTML.read_text(encoding="utf-8")
    assert "login.js?v=20261227-5" in LOGIN_HTML.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. Bookmarklet Generator & Live Execution Across Platforms / Selection / Truncation
# ---------------------------------------------------------------------------


def test_p3_b_bookmarklet_generation_domain_mapping_selection_and_truncation():
    """Execute the actual generated javascript:(function(){...})() bookmarklet in Node VM."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const jsPath = process.argv[1];

const sandbox = {
  window: {
    location: { origin: 'https://nextpath.top', pathname: '/ops/', hash: '', search: '' },
    addEventListener() {},
  },
  document: { querySelector: () => null, querySelectorAll: () => [], createElement: () => ({}) },
  URL,
  URLSearchParams,
  console,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox);

const bm = sandbox.window.__ecBookmarklet;
const code = bm.buildBookmarkletCode('https://nextpath.top');
const customPortCode = bm.buildBookmarkletCode('https://staging.nextpath.top:8443/ignored/path');
const unsafeOriginCode = bm.buildBookmarkletCode('javascript:alert(1)');

if (!code.startsWith('javascript:(function(){') || !code.endsWith('})();')) {
  throw new Error('Unexpected bookmarklet wrapper: ' + code.slice(0, 60));
}

const runnableJs = code.slice('javascript:'.length);

function runBookmarkletOnPage({ href, title, selection, mainText, bodyText, blockPopup }) {
  const parsed = new URL(href);
  let openedUrl = null;
  let openedTarget = null;
  let alertMsg = null;
  const pageSandbox = {
    location: { href, hostname: parsed.hostname },
    document: {
      title: title || '',
      querySelector(sel) {
        return mainText !== undefined ? { innerText: mainText, textContent: mainText } : null;
      },
      body: { innerText: bodyText || '', textContent: bodyText || '' },
    },
    window: {
      getSelection: () => ({ toString: () => selection || '' }),
      open(url, target) {
        openedUrl = url;
        openedTarget = target;
        return blockPopup ? null : { focus() {} };
      },
    },
    alert(msg) { alertMsg = msg; },
    encodeURIComponent,
    String,
  };
  vm.createContext(pageSandbox);
  vm.runInContext(runnableJs, pageSandbox);
  const hashIdx = openedUrl.indexOf('#evidence-calibration?');
  if (hashIdx < 0) throw new Error('Missing #evidence-calibration? in ' + openedUrl);
  const basePart = openedUrl.slice(0, hashIdx);
  const params = Object.fromEntries(new URLSearchParams(openedUrl.slice(hashIdx + '#evidence-calibration?'.length)));
  return { openedUrl, openedTarget, basePart, params, alertMsg, urlLen: openedUrl.length };
}

const cases = {
  xhs: runBookmarkletOnPage({
    href: 'https://www.xiaohongshu.com/explore/66abc123',
    title: '2026西安三中家长晒单',
    selection: '2026年西安三中统招线595分，我家596已录',
    bodyText: '整页无关导航栏内容 2026年西安三中统招线595分',
  }),
  xhsShort: runBookmarkletOnPage({
    href: 'https://xhslink.com/o/test999',
    title: '小红书短链',
    selection: '',
    bodyText: '2026交大附中统招606',
  }),
  wechat: runBookmarkletOnPage({
    href: 'https://mp.weixin.qq.com/s/xian_zhongkao_2026',
    title: '2026西安中考汇总',
    selection: '',
    mainText: '  2026年西工大附中统招612分\n\n\n铁一中607分  ',
    bodyText: 'outer footer',
  }),
  douyin: runBookmarkletOnPage({
    href: 'https://www.douyin.com/video/7399999999',
    title: '抖音评论区实录',
    selection: '2026远东一中统招579',
    bodyText: 'comment list',
  }),
  weibo: runBookmarkletOnPage({
    href: 'https://m.weibo.cn/status/500001',
    title: '微博家长反馈',
    selection: '',
    bodyText: '2026庆安中学统招576分',
  }),
  otherWeb: runBookmarkletOnPage({
    href: 'https://news.xian-edu.example.org/post/2026',
    title: '本地教育资讯',
    selection: '',
    bodyText: '2026西电中学统招560分',
  }),
  spoofedDomain: runBookmarkletOnPage({
    href: 'https://evil-xiaohongshu.com/phish',
    title: '伪造域名测试',
    selection: '',
    bodyText: 'hello',
  }),
  longTextWithEmoji: runBookmarkletOnPage({
    href: 'https://www.xiaohongshu.com/explore/longpost?' + 'a=1&'.repeat(80),
    title: '超长家长帖子汇总' + '🔥'.repeat(30),
    selection: '',
    bodyText: '2026西安三中统招595分！🎉'.repeat(400),
  }),
  emptyMainFallback: runBookmarkletOnPage({
    href: 'https://www.douyin.com/note/998877',
    title: '空主容器回退测试',
    selection: '',
    mainText: '   ',
    bodyText: '2026年西工大附中统招612分实录',
  }),
  popupBlocked: runBookmarkletOnPage({
    href: 'https://weibo.com/12345/abc',
    title: '弹窗拦截测试',
    selection: '2026铁一中607',
    blockPopup: true,
  }),
};

console.log(JSON.stringify({
  hasOrigin: code.includes('https://nextpath.top/ops/'),
  customPortOk: customPortCode.includes('https://staging.nextpath.top:8443/ops/'),
  unsafeOriginCode,
  maxUrlLen: bm.MAX_URL_LENGTH,
  maxTextChars: bm.MAX_TEXT_CHARS,
  cases,
}));
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(EVIDENCE_CALIBRATION_JS)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["hasOrigin"] is True
    assert out["customPortOk"] is True
    assert out["unsafeOriginCode"] == ""

    cases = out["cases"]
    # 1. Domain -> platform mapping across all 5 targets + spoofed domain guard
    assert cases["xhs"]["basePart"] == "https://nextpath.top/ops/"
    assert cases["xhs"]["openedTarget"] == "_blank"
    assert cases["xhs"]["params"]["import_platform"] == "xiaohongshu"
    assert cases["xhs"]["params"]["import_url"] == "https://www.xiaohongshu.com/explore/66abc123"
    # Selection takes priority over bodyText!
    assert cases["xhs"]["params"]["import_text"] == "2026年西安三中统招线595分，我家596已录"
    assert "import_truncated" not in cases["xhs"]["params"]

    assert cases["xhsShort"]["params"]["import_platform"] == "xiaohongshu"
    assert cases["wechat"]["params"]["import_platform"] == "wechat_mp"
    assert "2026年西工大附中统招612分" in cases["wechat"]["params"]["import_text"]
    assert "outer footer" not in cases["wechat"]["params"]["import_text"]

    assert cases["douyin"]["params"]["import_platform"] == "douyin"
    assert cases["weibo"]["params"]["import_platform"] == "weibo"
    assert cases["otherWeb"]["params"]["import_platform"] == "web_public"
    assert cases["spoofedDomain"]["params"]["import_platform"] == "web_public"

    # 2. Long text + emoji safely truncated within MAX_TEXT_CHARS & MAX_URL_LENGTH
    long_case = cases["longTextWithEmoji"]
    assert long_case["params"]["import_truncated"] == "1"
    assert len(long_case["params"]["import_text"]) <= out["maxTextChars"]
    assert long_case["urlLen"] <= out["maxUrlLen"]

    # 3. Empty <main>/article cleanly falls back to document.body text
    assert cases["emptyMainFallback"]["params"]["import_platform"] == "douyin"
    assert cases["emptyMainFallback"]["params"]["import_text"] == "2026年西工大附中统招612分实录"

    # 4. Popup-blocked fallback alert message
    assert cases["popupBlocked"]["alertMsg"] and "拦截" in cases["popupBlocked"]["alertMsg"]


# ---------------------------------------------------------------------------
# 3. /ops/ Receiver Auto-Prefill, XSS Neutralization, URL Cleanup & Zero Auto-Commit
# ---------------------------------------------------------------------------


def test_p3_b_receiver_prefill_xss_neutralization_url_cleanup_and_no_auto_commit():
    """Verify receiver handles XSS payloads as pure text, clears URL, blocks non-admin, and never commits."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const jsPath = process.argv[1];

class FakeClassList {
  constructor(node) { this.node = node; this.set = new Set(); }
  add(c) { this.set.add(c); this.node._syncClass(); }
  remove(c) { this.set.delete(c); this.node._syncClass(); }
  toggle(c, force) {
    const on = force === undefined ? !this.set.has(c) : Boolean(force);
    if (on) this.set.add(c); else this.set.delete(c);
    this.node._syncClass();
  }
  contains(c) { return this.set.has(c); }
}

class FakeNode {
  constructor(tag, text) {
    this.tagName = tag ? tag.toUpperCase() : '#TEXT';
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.listeners = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.id = '';
    this._text = text !== undefined ? String(text) : '';
    this.classList = new FakeClassList(this);
    this.scrolled = false;
    Object.defineProperty(this, 'innerHTML', {
      get() { return ''; },
      set() { throw new Error('FORBIDDEN_INNERHTML_WRITE'); },
    });
    Object.defineProperty(this, 'outerHTML', {
      get() { return ''; },
      set() { throw new Error('FORBIDDEN_OUTERHTML_WRITE'); },
    });
  }
  _syncClass() { this.attrs.class = [...this.classList.set].join(' '); }
  set className(v) {
    this.classList.set = new Set(String(v || '').split(/\s+/).filter(Boolean));
    this._syncClass();
  }
  get className() { return this.attrs.class || ''; }
  set textContent(v) {
    this._text = String(v ?? '');
    this.children = [];
  }
  get textContent() {
    if (this.tagName === '#TEXT') return this._text;
    if (!this.children.length) return this._text;
    return this.children.map((c) => c.textContent).join('');
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'id') this.id = String(v);
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  appendChild(child) { this.children.push(child); return child; }
  append(...kids) { for (const k of kids) this.children.push(k); }
  replaceChildren(...kids) { this.children = [...kids]; this._text = ''; }
  scrollIntoView() { this.scrolled = true; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const match = (n) => {
      if (n.tagName === '#TEXT') return false;
      if (sel.startsWith('#')) return n.id === sel.slice(1);
      if (sel.startsWith('.')) return n.classList.contains(sel.slice(1));
      const m = sel.match(/^\[([a-zA-Z0-9_-]+)\]$/);
      if (m) {
        const attr = m[1];
        if (attr === 'data-ec-tab') return Boolean(n.dataset.ecTab);
        return attr in n.attrs;
      }
      return n.tagName.toLowerCase() === sel.toLowerCase();
    };
    const walk = (n) => {
      for (const c of n.children) {
        if (match(c)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
}

const body = new FakeNode('body');
const navOverview = new FakeNode('button');
navOverview.className = 'nav-item active';
navOverview.dataset.view = 'overview';
const navEc = new FakeNode('button');
navEc.className = 'nav-item';
navEc.dataset.view = 'evidenceCalibration';
const pageTitle = new FakeNode('h1');
pageTitle.id = 'pageTitle';
pageTitle.textContent = '数据总览';
const viewOverview = new FakeNode('section');
viewOverview.id = 'overview';
viewOverview.className = 'view active';
const viewEc = new FakeNode('section');
viewEc.id = 'evidenceCalibration';
viewEc.className = 'view';
const workspace = new FakeNode('div');
workspace.id = 'evidenceCalibrationWorkspace';
viewEc.appendChild(workspace);
body.append(navOverview, navEc, pageTitle, viewOverview, viewEc);

const replaceStateCalls = [];
const apiCalls = [];
const notices = [];

const xssText = '<script>alert("xss")</script>2026年西安三中统招线595分<img src=x onerror=alert(1)>';
const xssTitle = '"><svg/onload=alert(2)>2026西安三中晒单';
const xssUrl = 'https://www.xiaohongshu.com/explore/abc123?q=<script>alert(3)</script>';
const initialHash =
  '#evidence-calibration?import_url=' + encodeURIComponent(xssUrl) +
  '&import_platform=xiaohongshu' +
  '&import_text=' + encodeURIComponent(xssText) +
  '&import_title=' + encodeURIComponent(xssTitle) +
  '&import_truncated=1';

const loc = {
  origin: 'https://nextpath.top',
  pathname: '/ops/',
  search: '',
  hash: initialHash,
};

const sandbox = {
  document: {
    body,
    createElement: (tag) => new FakeNode(tag),
    createTextNode: (txt) => new FakeNode(null, txt),
    querySelector: (sel) => body.querySelector(sel),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
  },
  window: {
    location: loc,
    history: {
      replaceState(_st, _t, nextUrl) {
        replaceStateCalls.push(nextUrl);
        const hashIdx = nextUrl.indexOf('#');
        loc.hash = hashIdx >= 0 ? nextUrl.slice(hashIdx) : '';
        const qIdx = nextUrl.indexOf('?');
        loc.search = qIdx >= 0 ? nextUrl.slice(qIdx, hashIdx >= 0 ? hashIdx : undefined) : '';
      },
    },
    addEventListener() {},
  },
  state: { operatorRole: 'admin', csrfToken: 'test-csrf' },
  api(path, opts) {
    apiCalls.push({ path, opts });
    return Promise.resolve({});
  },
  notice(msg, isErr) { notices.push({ msg, isErr: Boolean(isErr) }); },
  formatDate: (v) => String(v || ''),
  URL,
  URLSearchParams,
  console,
};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox);

// Case 1: Admin consumes XSS bookmarklet payload
const resAdmin = sandbox.window.consumeEvidenceBookmarkletImport({ role: 'admin' });

const platformEl = workspace.querySelector('#ecSocialPlatform');
const splitEl = workspace.querySelector('#ecSocialSplitMode');
const urlEl = workspace.querySelector('#ecSocialSourceUrl');
const textEl = workspace.querySelector('#ecSocialRawText');
const commitBtn = workspace.querySelector('#ecSocialCommitBtn');
const socialPane = workspace.querySelector('#ecSocialImportPane');
const factsPane = workspace.querySelector('#ecFactsPane');
const bannerHost = workspace.querySelector('#ecBookmarkletPrefillBanner');
const linkEl = workspace.querySelector('#ecBookmarkletLink');

const bookmarkletHrefStartsJs = (linkEl.getAttribute('href') || '').startsWith('javascript:(function(){');
const case1Snap = {
  navEcActive: navEc.classList.contains('active'),
  viewEcActive: viewEc.classList.contains('active'),
  pageTitle: pageTitle.textContent,
  socialPaneVisible: !socialPane.hidden,
  factsPaneHidden: factsPane.hidden,
  platformVal: platformEl.value,
  splitVal: splitEl.value,
  urlVal: urlEl.value,
  textVal: textEl.value,
  commitDisabled: commitBtn.disabled,
  bannerText: bannerHost.textContent,
};

// Ensure no <script>, <img>, or <svg> elements were ever created in DOM tree!
const forbiddenTags = [];
(function walkAll(n) {
  if (['SCRIPT', 'IMG', 'SVG', 'IFRAME'].includes(n.tagName)) forbiddenTags.push(n.tagName);
  for (const c of n.children) walkAll(c);
})(body);

// Case 2: Second call after replaceState should be a no-op (prevents replay on refresh)
const resReplay = sandbox.window.consumeEvidenceBookmarkletImport({ role: 'admin' });

// Case 3: Unsafe javascript: URL & spoofed platform are sanitized
loc.hash =
  '#evidence-calibration?import_url=' + encodeURIComponent('javascript:alert(1)') +
  '&import_platform=' + encodeURIComponent('"><script>alert(1)</script>') +
  '&import_text=' + encodeURIComponent('2026西工大统招612分');
const resUnsafe = sandbox.window.consumeEvidenceBookmarkletImport({ role: 'admin' });
const unsafeUrlAfter = urlEl.value;
const unsafePlatformAfter = platformEl.value;
const unsafeBannerText = bannerHost.textContent;

// Case 4: Non-admin (viewer) is strictly blocked & URL is still cleared
loc.hash =
  '#evidence-calibration?import_url=' + encodeURIComponent('https://weibo.com/1/2') +
  '&import_platform=weibo' +
  '&import_text=' + encodeURIComponent('2026铁一中607分');
const resViewer = sandbox.window.consumeEvidenceBookmarkletImport({ role: 'viewer' });

console.log(JSON.stringify({
  appliedAdmin: resAdmin && resAdmin.applied,
  ...case1Snap,
  bookmarkletHrefStartsJs,
  forbiddenTags,
  replaceStateCalls,
  apiCallsCount: apiCalls.length,
  replayResult: resReplay,
  unsafeApplied: resUnsafe && resUnsafe.applied,
  unsafeUrlAfter,
  unsafePlatformAfter,
  unsafeBannerText,
  viewerResult: resViewer,
  viewerHashCleared: loc.hash === '',
}));
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(EVIDENCE_CALIBRATION_JS)],
        capture_output=True,
        text=True,
        check=True,
    )
    res = json.loads(proc.stdout)

    assert res["appliedAdmin"] is True
    assert res["navEcActive"] is True
    assert res["viewEcActive"] is True
    assert res["pageTitle"] == "证据与校准"
    assert res["socialPaneVisible"] is True
    assert res["factsPaneHidden"] is True
    assert res["platformVal"] == "xiaohongshu"
    assert res["splitVal"] == "single"
    assert res["urlVal"] == "https://www.xiaohongshu.com/explore/abc123?q=<script>alert(3)</script>"
    assert res["textVal"] == '<script>alert("xss")</script>2026年西安三中统招线595分<img src=x onerror=alert(1)>'
    assert res["commitDisabled"] is True
    assert "自动截断" in res["bannerText"]
    assert res["bookmarkletHrefStartsJs"] is True
    # Zero XSS DOM nodes created & zero auto API / commit calls!
    assert res["forbiddenTags"] == []
    assert res["apiCallsCount"] == 0
    # URL cleaned via history.replaceState; replay returns null
    assert res["replaceStateCalls"][0] == "/ops/"
    assert res["replayResult"] is None

    # Unsafe javascript: URL stripped & invalid platform falls back to web_public
    assert res["unsafeApplied"] is True
    assert res["unsafeUrlAfter"] == ""
    assert res["unsafePlatformAfter"] == "web_public"
    assert "非 http/https" in res["unsafeBannerText"]

    # Non-admin strictly blocked
    assert res["viewerResult"]["applied"] is False
    assert res["viewerResult"]["reason"] == "forbidden"
    assert res["viewerHashCleared"] is True


# ---------------------------------------------------------------------------
# 4. Login Page Hash Preservation & Open-Redirect Guard
# ---------------------------------------------------------------------------


def test_p3_b_login_js_preserves_only_safe_bookmarklet_hash():
    """login.js preserves #evidence-calibration?... across login and drops any other hash."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const loginJsPath = process.argv[1];

async function runLoginCase(initialHash) {
  let assignedUrl = null;
  let insertedHint = null;
  let submitHandler = null;
  const form = {
    parentNode: {
      insertBefore(node) { insertedHint = node; },
    },
    addEventListener(evt, fn) { if (evt === 'submit') submitHandler = fn; },
  };
  const errorEl = { textContent: '' };
  const sandbox = {
    window: {
      location: {
        pathname: '/ops/login',
        hash: initialHash,
        assign(u) { assignedUrl = u; },
      },
    },
    document: {
      querySelector(sel) {
        if (sel === '#loginForm') return form;
        if (sel === '#loginError') return errorEl;
        return null;
      },
      createElement(tag) {
        return { tag, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, textContent: '' };
      },
    },
    FormData: class { entries() { return [['username', 'admin'], ['password', 'secret123']]; } },
    fetch: async () => ({ ok: true, json: async () => ({ username: 'admin' }) }),
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(loginJsPath, 'utf8'), sandbox);
  await submitHandler({ preventDefault() {}, currentTarget: form });
  return {
    assignedUrl,
    hintText: insertedHint ? insertedHint.textContent : null,
  };
}

(async () => {
  const validHash = '#evidence-calibration?import_platform=xiaohongshu&import_text=2026%E4%B8%89%E4%B8%AD595';
  const validRes = await runLoginCase(validHash);
  const evilHashRes = await runLoginCase('#//evil.example.com/steal');
  const emptyHashRes = await runLoginCase('');
  console.log(JSON.stringify({ validRes, evilHashRes, emptyHashRes }));
})();
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(LOGIN_JS)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["validRes"]["assignedUrl"] == (
        "/ops/#evidence-calibration?import_platform=xiaohongshu&import_text=2026%E4%B8%89%E4%B8%AD595"
    )
    assert out["validRes"]["hintText"] and "不会自动入库" in out["validRes"]["hintText"]
    assert out["evilHashRes"]["assignedUrl"] == "/ops/"
    assert out["evilHashRes"]["hintText"] is None
    assert out["emptyHashRes"]["assignedUrl"] == "/ops/"


# ---------------------------------------------------------------------------
# 5. End-to-End /ops/ Auth (401), RBAC (403), CSRF (403) & Preview/Commit Gate
# ---------------------------------------------------------------------------


def test_p3_b_ops_auth_rbac_csrf_and_preview_vs_commit_isolation(monkeypatch, tmp_path: Path):
    """Bookmarklet never bypasses /ops/ login, admin RBAC, CSRF, or explicit preview->commit safety valve."""
    db_file = tmp_path / "p3_b_bookmarklet_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    asyncio.run(_create_all_tables(db_url))

    engine, factory, override_session = _make_session_override(db_url)
    backend_app.dependency_overrides[get_session] = override_session

    monkeypatch.setattr(settings, "data_admin_key", "test-p3b-data-key")
    monkeypatch.setenv("DATA_ADMIN_KEY", "test-p3b-data-key")
    monkeypatch.setenv("NEXT_PATH_ADMIN_DATA_DIR", str(tmp_path / "admin-data"))
    monkeypatch.setenv("NEXT_PATH_ADMIN_USERNAME", "p3b-admin")
    monkeypatch.setenv("NEXT_PATH_ADMIN_PASSWORD", "p3b-admin-pass-123")
    monkeypatch.setenv("NEXT_PATH_ADMIN_SESSION_SECRET", "p3b-session-secret")
    monkeypatch.setenv("NEXT_PATH_API_BASE", "http://testserver/api/v1/data")

    admin_module = _load_module("qa_p3_b_admin_portal", ADMIN_PORTAL_MAIN)
    _patch_admin_proxy_to_backend_asgi(monkeypatch, admin_module)

    bookmarklet_payload = {
        "mode": "rule",
        "items": [
            {
                "source_platform": "web_public",
                "source_url": "https://news.xian.example.com/2026-cutoff",
                "author_type": "parent_student",
                "has_primary_artifact": True,
                "retrieval_channel": "direct_post",
                "content_text": "<script>alert(1)</script>2026年西安三中统招线595分，我家596已录",
            }
        ],
    }

    async def _db_counts() -> tuple[int, int]:
        async with factory() as session:
            raw_c = int(await session.scalar(select(func.count()).select_from(RawAdmissionEvidence)) or 0)
            fact_c = int(await session.scalar(select(func.count()).select_from(CalibratedAdmissionFact)) or 0)
            return raw_c, fact_c

    try:
        with TestClient(admin_module.app) as client:
            prefix_headers = {"X-Forwarded-Prefix": "/ops", "X-Forwarded-Proto": "https"}

            # 1. Unauthenticated access to /ops/ redirects to /ops/login (browser keeps #evidence-calibration?...)
            redir = client.get("/", headers=prefix_headers, follow_redirects=False)
            assert redir.status_code == 303
            assert redir.headers["location"] == "/ops/login"

            # 2. Unauthenticated social-import preview & commit strictly return 401
            assert client.post("/api/evidence-calibration/social-import/preview", json=bookmarklet_payload).status_code == 401
            assert client.post("/api/evidence-calibration/social-import/commit", json=bookmarklet_payload).status_code == 401

            # 3. Seed non-admin viewer & collector users -> strictly 403 even with valid CSRF token
            with admin_module.connection() as db:
                db.execute(
                    "INSERT INTO admin_users (username, password_hash, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    ("p3b-viewer", admin_module.password_hash("viewer-pass-123"), "viewer", 1, 1),
                )
                db.execute(
                    "INSERT INTO admin_users (username, password_hash, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    ("p3b-collector", admin_module.password_hash("collector-pass-123"), "collector", 1, 1),
                )

            for uname, pwd in (("p3b-viewer", "viewer-pass-123"), ("p3b-collector", "collector-pass-123")):
                login_r = client.post("/api/auth/login", json={"username": uname, "password": pwd})
                assert login_r.status_code == 200
                tok = login_r.json()["csrf_token"]
                assert client.post(
                    "/api/evidence-calibration/social-import/preview",
                    json=bookmarklet_payload,
                    headers={"X-CSRF-Token": tok},
                ).status_code == 403
                assert client.post(
                    "/api/evidence-calibration/social-import/commit",
                    json=bookmarklet_payload,
                    headers={"X-CSRF-Token": tok},
                ).status_code == 403

            # 4. Admin login -> missing/invalid CSRF or cross-site origin still strictly 403
            admin_login = client.post(
                "/api/auth/login",
                json={"username": "p3b-admin", "password": "p3b-admin-pass-123"},
            )
            assert admin_login.status_code == 200
            csrf_token = admin_login.json()["csrf_token"]

            assert client.post("/api/evidence-calibration/social-import/preview", json=bookmarklet_payload).status_code == 403
            assert client.post("/api/evidence-calibration/social-import/commit", json=bookmarklet_payload).status_code == 403
            assert client.post(
                "/api/evidence-calibration/social-import/commit",
                json=bookmarklet_payload,
                headers={"X-CSRF-Token": csrf_token, "Sec-Fetch-Site": "cross-site"},
            ).status_code == 403
            assert client.post(
                "/api/evidence-calibration/social-import/commit",
                json=bookmarklet_payload,
                headers={"X-CSRF-Token": csrf_token, "Origin": "https://www.xiaohongshu.com"},
            ).status_code == 403

            # 5. Admin explicit preview with valid CSRF succeeds (200) AND leaves DB completely untouched (0 rows)
            preview_resp = client.post(
                "/api/evidence-calibration/social-import/preview",
                json=bookmarklet_payload,
                headers={"X-CSRF-Token": csrf_token},
            )
            assert preview_resp.status_code == 200
            preview_data = preview_resp.json()
            assert preview_data["stats"]["extracted_candidate_count"] >= 1
            assert any(c["source_platform"] == "web_public" for c in preview_data["candidates"])
            assert asyncio.run(_db_counts()) == (0, 0)

            # 6. Only explicit admin commit with valid CSRF writes to the 2 isolated evidence tables
            commit_resp = client.post(
                "/api/evidence-calibration/social-import/commit",
                json=bookmarklet_payload,
                headers={"X-CSRF-Token": csrf_token},
            )
            assert commit_resp.status_code == 200
            commit_data = commit_resp.json()
            assert commit_data["inserted_valid_count"] >= 1
            raw_after, fact_after = asyncio.run(_db_counts())
            assert raw_after >= 1 and fact_after >= 1
    finally:
        backend_app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())
