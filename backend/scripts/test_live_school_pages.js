#!/usr/bin/env node
// Run shipped miniprogram school pages and request wrapper against live HTTP(S) APIs.
// Preserves percent-encoded navigateTo query options to mirror WeChat Mini Program runtime behavior.
// Excluded from offline regression gate (scripts/run_regression_gate.sh); run manually or on schedule.

'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const MINIPROGRAM_ROOT = path.join(REPO_ROOT, 'miniprogram');
const DEFAULT_API_BASE = require(path.join(MINIPROGRAM_ROOT, 'utils/config')).API_BASE_URL;

const RANK_SCENARIOS = [
  ['current', [33124, 41194]],
  ['projection', [25458, 31899]],
  ['strong', [21828, 25458]],
  ['variable', [31899, 34842]],
];

const SPECIAL_CHAR_QUERY = '西安（测试）&A+B%20#1';
const SPECIAL_CHAR_CAMPUS = '主校区&北院+1';
const EMPTY_SEARCH_QUERY = '不存在的测试学校XYZ';

function usage() {
  return [
    'Usage: node backend/scripts/test_live_school_pages.js [options]',
    '',
    'Options:',
    `  --api-base <url>         Override target API base URL (default: ${DEFAULT_API_BASE})`,
    '  --timeout-ms <ms>        Per-request timeout in milliseconds (default: 15000)',
    '  --concurrency <n>        Batch concurrency for all-school profile checks (default: 6)',
    '  --year <year>            Reference cohort year (default: 2027)',
    '  --region <name>          Admission region input (default: 西安城六区)',
    '  --target-school <name>   Target school name for detail check (default: 高新区第四完全中学)',
    '  --search-query <text>    Search keyword for name search check (default: 第三十四)',
    '  --expected-school <name> Expected school name in search results (default: 西安市第三十四中学)',
    '  --fail-fast              Stop after the first failed scenario',
    '  -h, --help               Show this help message',
    '',
    'Environment variables:',
    '  NEXT_PATH_LIVE_API_BASE / LIVE_API_BASE_URL  Same as --api-base',
    '  LIVE_REQUEST_TIMEOUT_MS                      Same as --timeout-ms',
    '  LIVE_PROFILE_CONCURRENCY                     Same as --concurrency',
  ].join('\n');
}

function parsePositiveInt(raw, flagName) {
  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${flagName} must be a positive integer, got: ${raw}`);
  }
  return value;
}

function parseArgs(argv) {
  const envApiBase = process.env.NEXT_PATH_LIVE_API_BASE || process.env.LIVE_API_BASE_URL || '';
  const options = {
    apiBase: (envApiBase || DEFAULT_API_BASE).replace(/\/+$/, ''),
    timeoutMs: process.env.LIVE_REQUEST_TIMEOUT_MS
      ? parsePositiveInt(process.env.LIVE_REQUEST_TIMEOUT_MS, 'LIVE_REQUEST_TIMEOUT_MS')
      : 15000,
    concurrency: process.env.LIVE_PROFILE_CONCURRENCY
      ? parsePositiveInt(process.env.LIVE_PROFILE_CONCURRENCY, 'LIVE_PROFILE_CONCURRENCY')
      : 6,
    year: 2027,
    region: '西安城六区',
    targetSchool: '高新区第四完全中学',
    searchQuery: '第三十四',
    expectedSchool: '西安市第三十四中学',
    failFast: false,
    help: false,
  };

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const nextValue = () => {
      if (i + 1 >= argv.length) throw new Error(`Missing value for ${arg}`);
      return argv[++i];
    };
    switch (arg) {
      case '--api-base':
        options.apiBase = nextValue().replace(/\/+$/, '');
        break;
      case '--timeout-ms':
        options.timeoutMs = parsePositiveInt(nextValue(), '--timeout-ms');
        break;
      case '--concurrency':
        options.concurrency = parsePositiveInt(nextValue(), '--concurrency');
        break;
      case '--year':
        options.year = parsePositiveInt(nextValue(), '--year');
        break;
      case '--region':
        options.region = nextValue();
        break;
      case '--target-school':
        options.targetSchool = nextValue();
        break;
      case '--search-query':
        options.searchQuery = nextValue();
        break;
      case '--expected-school':
        options.expectedSchool = nextValue();
        break;
      case '--fail-fast':
        options.failFast = true;
        break;
      case '-h':
      case '--help':
        options.help = true;
        break;
      default:
        throw new Error(`Unknown option: ${arg}`);
    }
  }

  let parsedUrl;
  try {
    parsedUrl = new URL(options.apiBase);
  } catch (_) {
    throw new Error(`Invalid --api-base URL: ${options.apiBase}`);
  }
  if (!['http:', 'https:'].includes(parsedUrl.protocol)) {
    throw new Error(`Unsupported protocol for --api-base: ${parsedUrl.protocol}`);
  }
  return options;
}

function readGitMetadata() {
  const runGit = (args) => {
    try {
      return execFileSync('git', ['-C', REPO_ROOT, ...args], {
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore'],
      }).trim();
    } catch (_) {
      return 'unknown';
    }
  };
  const commit = runGit(['rev-parse', 'HEAD']);
  const shortCommit = commit !== 'unknown' ? commit.slice(0, 7) : 'unknown';
  const branch = runGit(['rev-parse', '--abbrev-ref', 'HEAD']);
  return { commit, shortCommit, branch };
}

function rawOptions(url) {
  const query = String(url || '').split('?')[1] || '';
  const entries = [];
  for (const pair of query.split('&')) {
    if (!pair) continue;
    const eqIndex = pair.indexOf('=');
    if (eqIndex >= 0) {
      entries.push([pair.slice(0, eqIndex), pair.slice(eqIndex + 1)]);
    } else {
      entries.push([pair, '']);
    }
  }
  return Object.fromEntries(entries);
}

function createDiagnosticError(message, details = {}) {
  const error = new Error(message);
  error.diagnostic = {
    category: details.category || 'assertion_error',
    reason: message,
    target_url: details.target_url || null,
    http_status: details.http_status ?? null,
    error_code: details.error_code || null,
    body_snippet: details.body_snippet || null,
  };
  return error;
}

function summarizeRequestFailure(reqRecord, fallbackMessage) {
  if (!reqRecord) {
    return createDiagnosticError(fallbackMessage, { category: 'assertion_error' });
  }
  return createDiagnosticError(reqRecord.reason || fallbackMessage, {
    category: reqRecord.category,
    target_url: reqRecord.url,
    http_status: reqRecord.statusCode,
    error_code: reqRecord.errorCode,
    body_snippet: reqRecord.bodySnippet,
  });
}

function createMiniprogramRuntime(options) {
  let currentRoute = '';
  const routeHistory = [];
  const requestLog = [];
  let registeredPage = null;
  let nextRequestId = 0;

  const app = {
    globalData: { accessToken: '', channel: '' },
    isSignedIn: () => false,
    whenIdentityReady: () => Promise.resolve(),
    leavePersonalService: () => {},
    openLogin: () => {},
  };

  function performHttpRequest(reqOptions) {
    const requestId = ++nextRequestId;
    const method = (reqOptions.method || 'GET').toUpperCase();
    const url = new URL(reqOptions.url);
    if (method === 'GET' && reqOptions.data && typeof reqOptions.data === 'object') {
      for (const [key, value] of Object.entries(reqOptions.data)) {
        if (value !== undefined && value !== null) {
          url.searchParams.set(key, String(value));
        }
      }
    }

    const transport = url.protocol === 'http:' ? http : url.protocol === 'https:' ? https : null;
    const effectiveTimeout = options.timeoutMs;
    const startedAt = Date.now();
    const record = {
      id: requestId,
      method,
      url: url.toString(),
      path: `${url.pathname}${url.search}`,
      startedAt,
      durationMs: 0,
      statusCode: null,
      category: 'pending',
      errorCode: null,
      reason: null,
      bodySnippet: null,
    };
    requestLog.push(record);

    if (!transport) {
      record.durationMs = Date.now() - startedAt;
      record.category = 'network_error';
      record.errorCode = 'UNSUPPORTED_PROTOCOL';
      record.reason = `不支持的协议 ${url.protocol} (${url.toString()})`;
      reqOptions.fail?.(new Error(record.reason));
      return;
    }

    let settled = false;
    let timer = null;
    const finish = (fn) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      record.durationMs = Date.now() - startedAt;
      fn();
    };

    const req = transport.request(
      url,
      { method, headers: reqOptions.header || {} },
      (response) => {
        const chunks = [];
        response.on('data', (chunk) => chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)));
        response.on('aborted', () => {
          finish(() => {
            record.statusCode = response.statusCode ?? null;
            record.category = 'network_error';
            record.errorCode = 'ECONNRESET';
            record.reason = `响应流异常中断 (${url.toString()})`;
            reqOptions.fail?.(new Error(record.reason));
          });
        });
        response.on('end', () => {
          finish(() => {
            const statusCode = response.statusCode ?? 0;
            const body = Buffer.concat(chunks).toString('utf8');
            record.statusCode = statusCode;

            let parsed = null;
            let jsonError = null;
            try {
              parsed = JSON.parse(body);
            } catch (err) {
              jsonError = err;
            }

            const snippet = body.replace(/\s+/g, ' ').trim().slice(0, 200);
            if (statusCode >= 500) {
              record.category = 'http_5xx';
              record.bodySnippet = snippet || null;
              const detail = parsed && typeof parsed.detail === 'string' ? parsed.detail : snippet;
              record.reason = `HTTP ${statusCode} 服务端错误 (${url.toString()})${detail ? `: ${detail}` : ''}`;
              reqOptions.success?.({ statusCode, data: parsed ?? { detail: snippet } });
              return;
            }

            if (statusCode < 200 || statusCode >= 300) {
              record.category = 'unexpected_status';
              record.bodySnippet = snippet || null;
              const detail = parsed && typeof parsed.detail === 'string' ? parsed.detail : snippet;
              record.reason = `非预期 HTTP 状态码 ${statusCode} (${url.toString()})${detail ? `: ${detail}` : ''}`;
              reqOptions.success?.({ statusCode, data: parsed ?? { detail: snippet } });
              return;
            }

            if (jsonError || parsed === null || typeof parsed !== 'object') {
              record.category = 'invalid_json';
              record.bodySnippet = snippet || null;
              const detail = jsonError ? jsonError.message : '响应体不是有效 JSON 对象';
              record.reason = `JSON 解析失败 (HTTP ${statusCode}, ${url.toString()}): ${detail}`;
              reqOptions.fail?.(new Error(record.reason));
              return;
            }

            record.category = 'ok';
            reqOptions.success?.({ statusCode, data: parsed });
          });
        });
      }
    );

    const onTimeout = () => {
      finish(() => {
        record.category = 'timeout';
        record.errorCode = 'ETIMEDOUT';
        record.reason = `网络请求超时 (超过 ${effectiveTimeout}ms, ${url.toString()})`;
        req.destroy();
        reqOptions.fail?.(new Error(record.reason));
      });
    };

    timer = setTimeout(onTimeout, effectiveTimeout);
    req.setTimeout(effectiveTimeout, onTimeout);

    req.on('error', (err) => {
      finish(() => {
        record.category = 'network_error';
        record.errorCode = err.code || err.name || 'NETWORK_ERROR';
        record.reason = `网络请求失败 (${record.errorCode}, ${url.toString()}): ${err.message}`;
        reqOptions.fail?.(err);
      });
    });

    if (method !== 'GET' && method !== 'HEAD' && reqOptions.data !== undefined) {
      req.write(typeof reqOptions.data === 'string' ? reqOptions.data : JSON.stringify(reqOptions.data));
    }
    req.end();
  }

  const wx = {
    navigateTo({ url, success }) {
      currentRoute = url;
      routeHistory.push(url);
      success?.({ eventChannel: { emit() {} } });
    },
    redirectTo({ url }) {
      currentRoute = url;
      routeHistory.push(url);
    },
    reLaunch({ url }) {
      currentRoute = url;
      routeHistory.push(url);
    },
    showToast() {},
    showShareMenu() {},
    hideShareMenu() {},
    setNavigationBarTitle() {},
    getEnterOptionsSync: () => ({ scene: 1001, query: {} }),
    getLaunchOptionsSync: () => ({ scene: 1001, query: {} }),
    request: performHttpRequest,
  };

  const moduleCache = new Map();
  const configFilename = path.join(MINIPROGRAM_ROOT, 'utils/config.js');

  function resolveModuleFile(fromDir, specifier) {
    const base = path.resolve(fromDir, specifier);
    const candidates = [base, `${base}.js`, `${base}.json`, path.join(base, 'index.js')];
    for (const candidate of candidates) {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
        return candidate;
      }
    }
    throw new Error(`Cannot resolve miniprogram module "${specifier}" from "${fromDir}"`);
  }

  function loadModule(filename, { fresh = false } = {}) {
    if (!fresh && moduleCache.has(filename)) {
      return moduleCache.get(filename).exports;
    }
    if (filename === configFilename) {
      const exportsObj = { API_BASE_URL: options.apiBase };
      moduleCache.set(filename, { exports: exportsObj });
      return exportsObj;
    }
    if (filename.endsWith('.json')) {
      const exportsObj = JSON.parse(fs.readFileSync(filename, 'utf8'));
      moduleCache.set(filename, { exports: exportsObj });
      return exportsObj;
    }

    const mod = { exports: {} };
    if (!fresh) moduleCache.set(filename, mod);
    const source = fs.readFileSync(filename, 'utf8');
    const context = {
      module: mod,
      exports: mod.exports,
      require: (specifier) => loadModule(resolveModuleFile(path.dirname(filename), specifier)),
      Page: (value) => { registeredPage = value; },
      getApp: () => app,
      getCurrentPages: () => [],
      wx,
      setTimeout,
      clearTimeout,
      console,
    };
    vm.runInNewContext(source, context, { filename });
    return mod.exports;
  }

  function createPage(name) {
    registeredPage = null;
    const filename = path.join(MINIPROGRAM_ROOT, `pages/${name}/index.js`);
    loadModule(filename, { fresh: true });
    assert.ok(registeredPage && typeof registeredPage === 'object', `Page("${name}") did not register a page config`);
    assert.equal(typeof registeredPage.onShareAppMessage, 'function', `Page("${name}") missing withShare onShareAppMessage`);
    assert.equal(typeof registeredPage.onShareTimeline, 'function', `Page("${name}") missing withShare onShareTimeline`);

    const instance = Object.create(registeredPage);
    instance.data = JSON.parse(JSON.stringify(registeredPage.data || {}));
    instance.setData = function setData(values, callback) {
      for (const [key, value] of Object.entries(values || {})) {
        const parts = key.split('.');
        if (parts.length === 2 && this.data[parts[0]] && typeof this.data[parts[0]] === 'object') {
          this.data[parts[0]][parts[1]] = value;
        } else {
          this.data[key] = value;
        }
      }
      if (typeof callback === 'function') callback();
    };
    return instance;
  }

  const navigation = loadModule(path.join(MINIPROGRAM_ROOT, 'utils/navigation.js'));
  const requestApi = loadModule(path.join(MINIPROGRAM_ROOT, 'utils/request.js'));
  const schoolDetailView = loadModule(path.join(MINIPROGRAM_ROOT, 'utils/school-detail-view.js'));
  const shareApi = loadModule(path.join(MINIPROGRAM_ROOT, 'utils/share.js'));

  assert.equal(typeof shareApi.withShare, 'function', 'utils/share.js must export withShare');

  return {
    createPage,
    navigation,
    requestApi,
    schoolDetailView,
    requestLog,
    getRoute: () => currentRoute,
    resetRoute: () => { currentRoute = ''; },
    getLastRequest: () => requestLog[requestLog.length - 1] || null,
    getFailuresSince: (startIndex) => requestLog.slice(startIndex).filter((item) => item.category !== 'ok'),
  };
}

function assertNoPageFailure(pageName, pageInstance, runtime, requestStartIndex) {
  const failures = runtime.getFailuresSince(requestStartIndex);
  if (pageInstance.data.failed) {
    const lastFailure = failures[failures.length - 1] || null;
    throw summarizeRequestFailure(
      lastFailure,
      `页面 ${pageName} 加载失败 (failed=true, message=${pageInstance.data.message || 'none'})`
    );
  }
  if (failures.length > 0 && runtime.requestLog.length === requestStartIndex + failures.length) {
    throw summarizeRequestFailure(failures[failures.length - 1], `页面 ${pageName} 请求全部失败`);
  }
}

function validateSchoolFacts(schoolName, facts, detailView, { requireAdmissionRef = false, requireLevel = false } = {}) {
  assert.ok(Array.isArray(facts), `${schoolName}: facts 应为数组`);
  assert.ok(facts.length > 0, `${schoolName}: facts 不能为空`);

  const basicFact = facts.find((fact) => fact && ['学校基本信息', '学校档案'].includes(fact.field));
  assert.ok(basicFact, `${schoolName}: 缺少「学校基本信息」或「学校档案」fact`);
  assert.ok(
    basicFact.value && typeof basicFact.value === 'object' && !Array.isArray(basicFact.value),
    `${schoolName}: 基本信息 fact.value 必须为对象`
  );

  const basicValue = basicFact.value;
  for (const field of ['level', 'ownership', 'district', 'batch', 'school_stage']) {
    if (basicValue[field] !== undefined && basicValue[field] !== null && basicValue[field] !== '') {
      assert.equal(typeof basicValue[field], 'string', `${schoolName}: 基本信息 ${field} 必须为字符串`);
      assert.ok(basicValue[field].trim().length > 0, `${schoolName}: 基本信息 ${field} 不能为空白字符串`);
    }
  }

  const hasCoreDescriptor = ['level', 'ownership', 'district', 'batch', 'school_stage', 'summary', 'address', 'school_code']
    .some((field) => typeof basicValue[field] === 'string' && basicValue[field].trim().length > 0);
  assert.ok(hasCoreDescriptor, `${schoolName}: 学校基本信息缺少核心描述字段`);

  const level = typeof basicValue.level === 'string' && basicValue.level.trim() ? basicValue.level.trim() : null;
  const batch = typeof basicValue.batch === 'string' && basicValue.batch.trim() ? basicValue.batch.trim() : null;
  const district = typeof basicValue.district === 'string' && basicValue.district.trim() ? basicValue.district.trim() : null;
  const ownership = typeof basicValue.ownership === 'string' && basicValue.ownership.trim() ? basicValue.ownership.trim() : null;

  const admissionFacts = facts.filter((fact) => fact && fact.field === '录取参考线');
  for (const fact of admissionFacts) {
    assert.ok(
      fact.value && typeof fact.value === 'object' && !Array.isArray(fact.value),
      `${schoolName}: 录取参考线 fact.value 必须为对象`
    );
    assert.ok(
      Number.isFinite(fact.value.score) && fact.value.score > 0,
      `${schoolName}: 录取参考线 score 无效 (${JSON.stringify(fact.value.score)})`
    );
    assert.ok(
      Number.isInteger(fact.reference_year) && fact.reference_year >= 2020,
      `${schoolName}: 录取参考线 reference_year 无效 (${fact.reference_year})`
    );
    if (fact.value.rank !== undefined && fact.value.rank !== null) {
      assert.ok(
        Number.isInteger(fact.value.rank) && fact.value.rank > 0,
        `${schoolName}: 录取参考线 rank 无效 (${fact.value.rank})`
      );
    }
  }

  assert.ok(detailView && typeof detailView === 'object', `${schoolName}: detail 视图对象缺失`);
  assert.equal(detailView.hasInfo, true, `${schoolName}: detail.hasInfo 应为 true`);
  assert.ok(
    typeof detailView.info === 'string' && detailView.info.trim().length > 0,
    `${schoolName}: detail.info 摘要字段不能为空`
  );
  assert.ok(Array.isArray(detailView.admissions), `${schoolName}: detail.admissions 应为数组`);
  for (const row of detailView.admissions) {
    assert.ok(row && row.year !== undefined && row.year !== null, `${schoolName}: 录取参考项缺少 year`);
    assert.ok(typeof row.label === 'string' && row.label.trim().length > 0, `${schoolName}: 录取参考项缺少 label`);
    const validScore = (typeof row.score === 'number' && Number.isFinite(row.score) && row.score > 0)
      || (typeof row.score === 'string' && row.score.trim().length > 0);
    assert.ok(validScore, `${schoolName}: 录取参考项 score 无效 (${JSON.stringify(row.score)})`);
  }

  const tierFromInfo = /(省级示范高中|省级标准化高中|其他普通高中|省示范|省标准|第一批次|第二批次)/.exec(detailView.info)?.[1] || null;
  const resolvedLevel = level || batch || tierFromInfo;
  if (requireLevel) {
    assert.ok(Boolean(resolvedLevel), `${schoolName}: 缺少学校层次(level)或批次(batch)字段`);
  }

  const hasAdmissionRef = admissionFacts.length > 0 || detailView.admissions.length > 0 || Boolean(detailView.rankText);
  if (requireAdmissionRef) {
    assert.ok(hasAdmissionRef, `${schoolName}: 缺少录取参考信息（录取参考线 / admissions / rankText）`);
  }

  return {
    basic_field: basicFact.field,
    facts_count: facts.length,
    level: resolvedLevel,
    batch,
    district,
    ownership,
    admission_facts_count: admissionFacts.length,
    rendered_admissions_count: detailView.admissions.length,
    rank_text: detailView.rankText || null,
    has_admission_reference: hasAdmissionRef,
  };
}

function normalizeFailure(error, runtime, requestStartIndex) {
  if (error && error.diagnostic) {
    return error.diagnostic;
  }
  const failures = runtime.getFailuresSince(requestStartIndex);
  if (failures.length > 0) {
    const lastFailure = failures[failures.length - 1];
    return {
      category: lastFailure.category,
      reason: lastFailure.reason || error?.message || String(error),
      target_url: lastFailure.url,
      http_status: lastFailure.statusCode,
      error_code: lastFailure.errorCode,
      body_snippet: lastFailure.bodySnippet,
    };
  }
  return {
    category: 'assertion_error',
    reason: error?.message || String(error),
    target_url: null,
    http_status: null,
    error_code: error?.code || null,
    body_snippet: null,
  };
}

async function runLiveRegression(options) {
  const startedAt = Date.now();
  const git = readGitMetadata();
  const runtime = createMiniprogramRuntime(options);
  const expectedRegion = runtime.navigation.admissionRegion(options.region);

  const samples = {
    scenario_list_totals: {},
    scenario_details_checked: 0,
    target_school: options.targetSchool,
    all_schools_total: 0,
    directory_total: 0,
    profiles_checked: 0,
    profiles_with_basic_info: 0,
    profiles_with_level: 0,
    profiles_with_admission_reference: 0,
    profiles_with_district: 0,
    profiles_with_ownership: 0,
    name_search_matches: 0,
    empty_search_matches: null,
  };

  const home = runtime.createPage('home');
  home.data.dashboard = {
    cohort_year: options.year,
    admission_region: options.region,
    target_school: options.targetSchool,
  };
  home.data.home = Object.fromEntries(
    RANK_SCENARIOS.map(([key, range]) => [key, { estimated_rank_range: range }])
  );

  const scenarios = [];

  async function runScenario(id, name, fn) {
    const reqStart = runtime.requestLog.length;
    const scenarioStart = Date.now();
    try {
      const details = await fn();
      scenarios.push({
        id,
        name,
        status: 'passed',
        duration_ms: Date.now() - scenarioStart,
        requests: runtime.requestLog.length - reqStart,
        details,
        failure: null,
      });
      return true;
    } catch (error) {
      scenarios.push({
        id,
        name,
        status: 'failed',
        duration_ms: Date.now() - scenarioStart,
        requests: runtime.requestLog.length - reqStart,
        details: null,
        failure: normalizeFailure(error, runtime, reqStart),
      });
      return false;
    }
  }

  // Scenario 1: 学校列表 → 学校详情（含已有 4 个情景 + URL 编码 + 详情页 facts 校验）
  const ok1 = await runScenario('list_to_detail', '学校列表 → 学校详情（含已有情景）', async () => {
    const caseSummaries = [];
    for (const [key, range] of RANK_SCENARIOS) {
      home.goSchools({ currentTarget: { dataset: { scenario: key } } });
      const listRoute = runtime.getRoute();
      assert.ok(listRoute.startsWith('/pages/schools/index?'), `${key}: 列表导航路径异常 (${listRoute})`);
      assert.ok(
        listRoute.includes(`region=${encodeURIComponent(expectedRegion)}`),
        `${key}: 列表导航缺少已编码 region 参数 (${listRoute})`
      );
      assert.ok(
        listRoute.includes(`rank_low=${range[0]}&rank_high=${range[1]}`),
        `${key}: 列表导航缺少排名区间参数 (${listRoute})`
      );

      const listReqStart = runtime.requestLog.length;
      const list = runtime.createPage('schools');
      await list.onLoad(rawOptions(listRoute));
      assertNoPageFailure(`schools(${key})`, list, runtime, listReqStart);
      assert.equal(list.data.region, expectedRegion, `${key}: 页面解码 region 不一致`);
      assert.ok(Array.isArray(list.data.schools) && list.data.schools.length > 0, `${key}: 学校列表为空`);

      const listReq = runtime.getLastRequest();
      assert.equal(
        new URL(listReq.url).searchParams.get('region'),
        expectedRegion,
        `${key}: 列表请求 region 查询参数编码/解码异常 (${listReq.url})`
      );

      const firstSchool = list.data.schools[0];
      assert.ok(firstSchool && typeof firstSchool.name === 'string' && firstSchool.name.trim().length > 0, `${key}: 首校缺少有效名称`);
      list.open({
        currentTarget: {
          dataset: {
            name: firstSchool.name,
            code: firstSchool.school_code || '',
            campus: firstSchool.campus || '',
          },
        },
      });
      const detailRoute = runtime.getRoute();
      assert.ok(detailRoute.startsWith('/pages/school-detail/index?'), `${key}: 详情导航路径异常 (${detailRoute})`);
      assert.ok(
        detailRoute.includes(`name=${encodeURIComponent(firstSchool.name)}`),
        `${key}: 详情导航缺少已编码校名参数 (${detailRoute})`
      );
      assert.ok(
        detailRoute.includes(`region=${encodeURIComponent(expectedRegion)}`),
        `${key}: 详情导航缺少已编码 region 参数 (${detailRoute})`
      );

      const detailReqStart = runtime.requestLog.length;
      const detail = runtime.createPage('school-detail');
      await detail.onLoad(rawOptions(detailRoute));
      assertNoPageFailure(`school-detail(${key}:${firstSchool.name})`, detail, runtime, detailReqStart);
      assert.equal(detail.data.name, firstSchool.name, `${key}: 详情页校名解码不一致`);
      assert.equal(detail.data.region, expectedRegion, `${key}: 详情页区域解码不一致`);

      const detailReq = runtime.getLastRequest();
      assert.ok(
        detailReq.path.includes(`/data/consumer/schools/${encodeURIComponent(firstSchool.name)}`),
        `${key}: 详情请求路径未正确编码中文校名 (${detailReq.path})`
      );

      const factCheck = validateSchoolFacts(firstSchool.name, detail.data.facts, detail.data.detail, {
        requireAdmissionRef: true,
        requireLevel: true,
      });
      samples.scenario_list_totals[key] = list.data.schools.length;
      samples.scenario_details_checked += 1;
      caseSummaries.push({
        scenario: key,
        range,
        schools_count: list.data.schools.length,
        sampled_school: firstSchool.name,
        level: factCheck.level || factCheck.batch,
        admission_refs: factCheck.rendered_admissions_count,
        rank_text: factCheck.rank_text,
        status: 'passed',
      });
    }
    return { cases: caseSummaries };
  });

  if (!ok1 && options.failFast) {
    return buildFinalReport({ startedAt, git, options, runtime, samples, scenarios });
  }

  // Scenario 2: 目标学校详情
  const ok2 = await runScenario('target_school_detail', '目标学校详情', async () => {
    home.openTarget();
    const targetRoute = runtime.getRoute();
    assert.ok(targetRoute.startsWith('/pages/school-detail/index?'), `目标校导航路径异常 (${targetRoute})`);
    assert.ok(
      targetRoute.includes(`name=${encodeURIComponent(options.targetSchool)}`),
      `目标校导航缺少已编码校名 (${targetRoute})`
    );
    assert.ok(
      targetRoute.includes(`region=${encodeURIComponent(expectedRegion)}`),
      `目标校导航缺少已编码区域 (${targetRoute})`
    );
    assert.ok(targetRoute.includes('historical=1'), `目标校导航缺少 historical=1 参数 (${targetRoute})`);

    const reqStart = runtime.requestLog.length;
    const target = runtime.createPage('school-detail');
    await target.onLoad(rawOptions(targetRoute));
    assertNoPageFailure(`school-detail(target:${options.targetSchool})`, target, runtime, reqStart);
    assert.equal(target.data.name, options.targetSchool);
    assert.equal(target.data.region, expectedRegion);

    const req = runtime.getLastRequest();
    assert.ok(
      req.path.includes(`/data/consumer/schools/${encodeURIComponent(options.targetSchool)}`),
      `目标校请求路径编码异常 (${req.path})`
    );

    const factCheck = validateSchoolFacts(options.targetSchool, target.data.facts, target.data.detail, {
      requireAdmissionRef: true,
      requireLevel: true,
    });
    return {
      school: options.targetSchool,
      level: factCheck.level || factCheck.batch,
      district: factCheck.district,
      ownership: factCheck.ownership,
      admission_refs: factCheck.rendered_admissions_count,
      basic_field: factCheck.basic_field,
    };
  });

  if (!ok2 && options.failFast) {
    return buildFinalReport({ startedAt, git, options, runtime, samples, scenarios });
  }

  // Scenario 3: 全部学校资料浏览（核对当前学校总量与资料字段）
  const ok3 = await runScenario('all_school_profiles', '全部学校资料浏览', async () => {
    const listReqStart = runtime.requestLog.length;
    const list = runtime.createPage('schools');
    await list.onLoad({ region: encodeURIComponent(expectedRegion), year: String(options.year), browse: '1' });
    assertNoPageFailure('schools(browse_all)', list, runtime, listReqStart);
    assert.equal(list.data.band, 'all', '全部学校浏览模式应使用 band=all');
    assert.ok(Array.isArray(list.data.schools) && list.data.schools.length > 0, '全部学校列表不能为空');

    const allSchools = [...list.data.schools];
    samples.all_schools_total = allSchools.length;

    const dirReqStart = runtime.requestLog.length;
    let directory;
    try {
      directory = await runtime.requestApi.request({
        path: '/data/consumer/school-directory',
        data: { region: expectedRegion, reference_year: options.year },
      });
    } catch (error) {
      const failures = runtime.getFailuresSince(dirReqStart);
      throw summarizeRequestFailure(failures[failures.length - 1], `学校目录接口请求失败: ${error.message}`);
    }
    assert.ok(Array.isArray(directory.schools) && directory.schools.length > 0, 'school-directory 返回学校列表为空');
    assert.ok(
      directory.filters && Array.isArray(directory.filters.district) && Array.isArray(directory.filters.ownership),
      'school-directory 缺少有效的 filters 结构'
    );
    samples.directory_total = directory.schools.length;

    for (let index = 0; index < allSchools.length; index += options.concurrency) {
      const batch = allSchools.slice(index, index + options.concurrency);
      await Promise.all(
        batch.map(async (school) => {
          assert.ok(school && typeof school.name === 'string' && school.name.trim().length > 0, '列表项缺少有效校名');
          const reqData = { region: expectedRegion, reference_year: options.year };
          if (school.school_code) reqData.school_code = school.school_code;
          if (school.campus) reqData.campus = school.campus;
          const profileReqStart = runtime.requestLog.length;
          let details;
          try {
            details = await runtime.requestApi.request({
              path: `/data/consumer/schools/${encodeURIComponent(school.name)}`,
              data: reqData,
            });
          } catch (error) {
            const failures = runtime.getFailuresSince(profileReqStart);
            throw summarizeRequestFailure(
              failures[failures.length - 1],
              `拉取学校详情失败 (${school.name}): ${error.message}`
            );
          }

          const detailView = runtime.schoolDetailView.buildSchoolDetail(details, {
            code: school.school_code || '',
            campus: school.campus || '',
            position: [],
            boundary: [],
            savedResult: false,
            historical: false,
            scoreRange: [],
            year: options.year,
            fullMark: 0,
          });
          const factCheck = validateSchoolFacts(school.name, details.facts, detailView, {
            requireAdmissionRef: false,
            requireLevel: false,
          });
          samples.profiles_checked += 1;
          samples.profiles_with_basic_info += 1;
          if (factCheck.level || factCheck.batch) samples.profiles_with_level += 1;
          if (factCheck.has_admission_reference) samples.profiles_with_admission_reference += 1;
          if (factCheck.district) samples.profiles_with_district += 1;
          if (factCheck.ownership) samples.profiles_with_ownership += 1;
        })
      );
    }

    assert.equal(samples.profiles_checked, allSchools.length, '全部学校资料抽检数量与总量不一致');
    assert.ok(samples.profiles_with_level > 0, '全部学校资料中未检测到任何有效层次(level/batch)字段');
    assert.ok(samples.profiles_with_admission_reference > 0, '全部学校资料中未检测到任何有效录取参考字段');
    assert.ok(samples.profiles_with_district > 0, '全部学校资料中未检测到任何有效所在区(district)字段');
    assert.ok(samples.profiles_with_ownership > 0, '全部学校资料中未检测到任何有效办学性质(ownership)字段');

    return {
      all_schools_total: samples.all_schools_total,
      directory_total: samples.directory_total,
      profiles_checked: samples.profiles_checked,
      with_basic_info: samples.profiles_with_basic_info,
      with_level: samples.profiles_with_level,
      with_admission_reference: samples.profiles_with_admission_reference,
      with_district: samples.profiles_with_district,
      with_ownership: samples.profiles_with_ownership,
      filters: {
        districts: directory.filters.district.length,
        ownerships: directory.filters.ownership.length,
      },
    };
  });

  if (!ok3 && options.failFast) {
    return buildFinalReport({ startedAt, git, options, runtime, samples, scenarios });
  }

  // Scenario 4: 校名搜索 & 中文/特殊字符 URL 参数编码
  const ok4 = await runScenario('name_search_and_encoding', '校名搜索与 URL 参数编码', async () => {
    const initReqStart = runtime.requestLog.length;
    const list = runtime.createPage('schools');
    await list.onLoad({ region: encodeURIComponent(expectedRegion), year: String(options.year), browse: '1' });
    assertNoPageFailure('schools(search_init)', list, runtime, initReqStart);

    const searchReqStart = runtime.requestLog.length;
    list.input({ currentTarget: { dataset: { field: 'query' } }, detail: { value: options.searchQuery } });
    await list.search();
    assertNoPageFailure(`schools(search:${options.searchQuery})`, list, runtime, searchReqStart);

    const searchReq = runtime.getLastRequest();
    assert.equal(
      new URL(searchReq.url).searchParams.get('query'),
      options.searchQuery,
      `校名搜索 query 参数解码异常 (${searchReq.url})`
    );
    assert.ok(
      list.data.schools.some((school) => school.name === options.expectedSchool),
      `校名搜索 "${options.searchQuery}" 未命中预期学校 "${options.expectedSchool}"`
    );
    samples.name_search_matches = list.data.schools.length;

    // 校验含中文与特殊字符（&、+、%、#、括号）的导航参数编码与解码还原
    list.open({ currentTarget: { dataset: { name: SPECIAL_CHAR_QUERY, campus: SPECIAL_CHAR_CAMPUS } } });
    const specialRoute = runtime.getRoute();
    assert.ok(
      specialRoute.includes(`name=${encodeURIComponent(SPECIAL_CHAR_QUERY)}`),
      `特殊字符导航未正确编码 name (${specialRoute})`
    );
    assert.ok(
      specialRoute.includes(`campus=${encodeURIComponent(SPECIAL_CHAR_CAMPUS)}`),
      `特殊字符导航未正确编码 campus (${specialRoute})`
    );
    const parsedSpecialOptions = rawOptions(specialRoute);
    assert.equal(runtime.navigation.decodeOption(parsedSpecialOptions.name), SPECIAL_CHAR_QUERY);
    assert.equal(runtime.navigation.decodeOption(parsedSpecialOptions.campus), SPECIAL_CHAR_CAMPUS);

    // 校验含中文与特殊字符的搜索请求 URL 编码且后端正常响应
    const specialReqStart = runtime.requestLog.length;
    list.input({ currentTarget: { dataset: { field: 'query' } }, detail: { value: SPECIAL_CHAR_QUERY } });
    await list.search();
    assertNoPageFailure('schools(special_char_search)', list, runtime, specialReqStart);
    const specialReq = runtime.getLastRequest();
    assert.equal(specialReq.statusCode, 200, `特殊字符搜索应返回 HTTP 200，实际为 ${specialReq.statusCode}`);
    assert.equal(
      new URL(specialReq.url).searchParams.get('query'),
      SPECIAL_CHAR_QUERY,
      `特殊字符搜索 URL query 参数未完整保留 (${specialReq.url})`
    );

    return {
      query: options.searchQuery,
      expected_school: options.expectedSchool,
      matches: samples.name_search_matches,
      special_char_query: SPECIAL_CHAR_QUERY,
      special_char_status: specialReq.statusCode,
      url_encoding_verified: true,
    };
  });

  if (!ok4 && options.failFast) {
    return buildFinalReport({ startedAt, git, options, runtime, samples, scenarios });
  }

  // Scenario 5: 空结果搜索（确认空结果被正常处理，不被误判为接口崩溃）
  await runScenario('empty_search', '空结果搜索', async () => {
    const list = runtime.createPage('schools');
    list.setData({ region: expectedRegion, year: options.year, band: 'all' });

    const reqStart = runtime.requestLog.length;
    list.input({ currentTarget: { dataset: { field: 'query' } }, detail: { value: EMPTY_SEARCH_QUERY } });
    await list.search();
    assertNoPageFailure('schools(empty_search)', list, runtime, reqStart);

    const req = runtime.getLastRequest();
    assert.ok(req, '空结果搜索未发出网络请求');
    assert.equal(req.category, 'ok', `空结果搜索请求状态异常 (${req.category})`);
    assert.equal(req.statusCode, 200, `空结果搜索应返回 HTTP 200，实际为 ${req.statusCode}`);
    assert.equal(list.data.failed, false, '空结果搜索不得将页面置为 failed=true');
    assert.ok(Array.isArray(list.data.schools) && list.data.schools.length === 0, '空结果搜索应返回空数组');
    assert.ok(
      typeof list.data.message === 'string' && list.data.message.trim().length > 0,
      '空结果搜索应展示友好空状态提示 message'
    );
    assert.notEqual(
      list.data.message,
      '暂时没有加载成功，请重试',
      '空结果搜索提示不应退化为接口失败文案'
    );

    samples.empty_search_matches = list.data.schools.length;
    return {
      query: EMPTY_SEARCH_QUERY,
      http_status: req.statusCode,
      failed: list.data.failed,
      schools_count: list.data.schools.length,
      message: list.data.message,
    };
  });

  return buildFinalReport({ startedAt, git, options, runtime, samples, scenarios });
}

function buildFinalReport({ startedAt, git, options, runtime, samples, scenarios }) {
  const failedScenarios = scenarios.filter((item) => item.status === 'failed');
  const requestErrors = runtime.requestLog
    .filter((item) => item.category !== 'ok')
    .map((item) => ({
      id: item.id,
      method: item.method,
      url: item.url,
      category: item.category,
      http_status: item.statusCode,
      error_code: item.errorCode,
      duration_ms: item.durationMs,
      reason: item.reason,
      body_snippet: item.bodySnippet,
    }));

  return {
    suite: 'live-school-pages',
    status: failedScenarios.length === 0 ? 'passed' : 'failed',
    timestamp_utc: new Date().toISOString(),
    git_commit: git.commit,
    git_commit_short: git.shortCommit,
    git_branch: git.branch,
    api_base: options.apiBase,
    timeout_ms: options.timeoutMs,
    duration_ms: Date.now() - startedAt,
    requests_total: runtime.requestLog.length,
    requests_failed: requestErrors.length,
    school_samples: samples,
    scenarios,
    failed_scenarios: failedScenarios.map((item) => ({
      id: item.id,
      name: item.name,
      category: item.failure?.category || 'unknown',
      reason: item.failure?.reason || 'unknown failure',
      target_url: item.failure?.target_url || null,
      http_status: item.failure?.http_status ?? null,
      error_code: item.failure?.error_code || null,
    })),
    request_errors: requestErrors,
  };
}

function printFailureDiagnostics(report) {
  console.error('========================================================================');
  console.error(`LIVE SCHOOL PAGES REGRESSION FAILED (${report.failed_scenarios.length}/${report.scenarios.length} scenarios failed)`);
  console.error(`Commit   : ${report.git_commit_short} (${report.git_branch})`);
  console.error(`API Base : ${report.api_base}`);
  console.error(`Requests : ${report.requests_total} total, ${report.requests_failed} failed`);
  for (const item of report.failed_scenarios) {
    console.error(`- [${item.id}] ${item.name}`);
    console.error(`  Category : ${item.category}`);
    console.error(`  Reason   : ${item.reason}`);
    if (item.target_url) console.error(`  Target   : ${item.target_url}`);
    if (item.http_status !== null) console.error(`  Status   : HTTP ${item.http_status}`);
    if (item.error_code) console.error(`  Code     : ${item.error_code}`);
  }
  console.error('========================================================================');
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    console.error(`ERROR: ${error.message}`);
    console.error(usage());
    process.exitCode = 2;
    return;
  }

  if (options.help) {
    console.log(usage());
    return;
  }

  const report = await runLiveRegression(options);
  console.log(JSON.stringify(report, null, 2));
  if (report.status !== 'passed') {
    printFailureDiagnostics(report);
    process.exitCode = 1;
  }
}

if (require.main === module) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}

module.exports = {
  parseArgs,
  rawOptions,
  validateSchoolFacts,
  runLiveRegression,
};
