'use strict';

const crypto = require('node:crypto');
const zlib = require('node:zlib');
const config = require('../pr-policy.json');

const MARKER = '<!-- panwatch-pr-policy:v1 -->';
const DAY = 86400000;
const SECTIONS = ['Background', 'Changes', 'Scope', 'Validation', 'Acceptance evidence', 'Boundaries and risks', 'Follow-up'];

const ALLOWED_DOWNLOAD_HOSTS = [
  /^github\.com$/i,
  /^objects\.githubusercontent\.com$/i,
  /^release-assets\.githubusercontent\.com$/i,
  /\.githubusercontent\.com$/i,
  /\.blob\.core\.windows\.net$/i,
  /\.amazonaws\.com$/i,
];

const FORBIDDEN_ARCHIVE_PATTERNS = [
  /(^|\/)credentials\.json$/i,
  /(^|\/)\.env(\.|$)/i,
  /\.(?:db|db-wal|db-shm|sqlite|sqlite3|pem|key)$/i,
  /(^|\/)[^/]*storage[-_]?state[^/]*\.json$/i,
];

const SECRET_TEXT_PATTERNS = [
  {name: 'AUTH_PASSWORD', pattern: /\bAUTH_PASSWORD\s*=\s*\S+/},
  {name: 'jwt_secret', pattern: /"jwt_secret"\s*:\s*"[^"]{8,}"/i},
  {name: 'bot_token', pattern: /"bot_token"\s*:\s*"\d{6,}:[A-Za-z0-9_-]{20,}"/i},
  {name: 'GitHub token', pattern: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b/},
  {name: 'OpenAI-style API key', pattern: /\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b/},
];

function substantive(text) {
  const clean = text.replace(/<!--[\s\S]*?-->/g, '').replace(/\[[ xX]\]/g, '').trim();
  return clean.length > 0 && !/^(?:[-*\s]*|TODO|TBD|N\/?A|None|<[^>]+>|\.{3})[.!\s]*$/i.test(clean);
}

function sections(body) {
  const clean = (body || '').replace(/<!--[\s\S]*?-->/g, '');
  const headings = [...clean.matchAll(/^##\s+(.+?)\s*$/gm)];
  return Object.fromEntries(headings.map((match, index) => [match[1].toLowerCase(), clean.slice(match.index + match[0].length, headings[index + 1]?.index).trim()]));
}

function field(text, name) {
  const pattern = new RegExp(`^\\s*(?:[-*]\\s+)?${name}:\\s*([\\s\\S]*?)(?=^\\s*(?:[-*]\\s+)?[A-Za-z][A-Za-z ]+:|$(?![\\s\\S]))`, 'mi');
  return text.match(pattern)?.[1]?.trim() || '';
}

function productionFile(path) {
  return !(/(^|\/)(tests?|__tests__|docs)\//.test(path)
    || /(^|\/)(?:test_[^/]+\.py|[^/]+\.(?:test|spec)\.[cm]?[jt]sx?)$/.test(path)
    || /\.md$/i.test(path)
    || /(^|\/)(?:pnpm-lock\.yaml|package-lock\.json|yarn\.lock|uv\.lock|poetry\.lock)$/.test(path));
}

function isExemptAuthor(pr, qaConfig = config.qaReport) {
  const login = String(pr?.user?.login || '').trim().toLowerCase();
  if (!login) return false;
  const exempt = (qaConfig?.exemptAuthors || []).map(name => String(name).trim().toLowerCase()).filter(Boolean);
  return exempt.includes(login);
}

function isQaReportRequired(pr, productionFiles, qaExemptApproved = false, qaConfig = config.qaReport) {
  if (!qaConfig?.required) return false;
  if (productionFiles <= 0) return false;
  if (qaExemptApproved) return false;
  if (isExemptAuthor(pr, qaConfig)) return false;
  return true;
}

// Match the exact wire URL before URL normalization. The raw revision is a
// Gist commit. The separate PR commit is checked inside the ZIP manifest.
const PINNED_GIST_ZIP = /^https:\/\/gist\.githubusercontent\.com\/[a-z0-9]+(?:-[a-z0-9]+)*\/[a-f0-9]{32}\/raw\/[a-f0-9]{40}\/[a-z0-9][a-z0-9._-]*\.zip$/i;
const GIST_HINT = 'Use a commit-pinned Gist ZIP (https://gist.githubusercontent.com/<owner>/<gist-id>/raw/<40-hex-revision>/<report>.zip).';

function isAllowedAttachmentUrl(rawUrl, repo = null) {
  if (PINNED_GIST_ZIP.test(rawUrl)) return true;
  // Continue to verify report attachments on existing pull requests.
  let parsed;
  try { parsed = new URL(rawUrl); } catch { return false; }
  if (parsed.protocol !== 'https:' || parsed.hostname.toLowerCase() !== 'github.com') return false;
  if (!/\.zip$/i.test(parsed.pathname)) return false;
  if (/^\/user-attachments\/files\/\d+\/[^/]+\.zip$/i.test(parsed.pathname)) return true;
  if (repo?.owner && repo?.repo) {
    const prefix = `/${repo.owner}/${repo.repo}/files/`.toLowerCase();
    if (parsed.pathname.toLowerCase().startsWith(prefix) && /\/files\/\d+\/[^/]+\.zip$/i.test(parsed.pathname)) return true;
  } else if (/^\/[^/]+\/[^/]+\/files\/\d+\/[^/]+\.zip$/i.test(parsed.pathname)) {
    return true;
  }
  return false;
}

function extractQaReport(body, repo = null) {
  const parts = sections(body);
  const scope = [parts.validation || parts.testing || '', parts['acceptance evidence'] || ''].join('\n');
  const urls = [...scope.matchAll(/https:\/\/[^\s)<>"']+\.zip(?=[)\s>"']|$)/gi)].map(match => match[0]);
  const allowedUrl = urls.find(url => PINNED_GIST_ZIP.test(url)) || urls.find(url => isAllowedAttachmentUrl(url, repo)) || null;
  const shaMatch = scope.match(/(?:^|\n)\s*(?:[-*]\s+)?(?:ZIP|QA\s+report)\s+SHA256:\s*`?([a-f0-9]{64})`?/i);
  return {
    url: allowedUrl,
    invalidUrl: !allowedUrl && urls.length > 0 ? urls[0] : null,
    sha256: shaMatch ? shaMatch[1].toLowerCase() : null,
  };
}

function parseSemver(version) {
  const match = String(version || '').trim().match(/^(\d+)\.(\d+)\.(\d+)/);
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
}

function semverGte(actual, minimum) {
  const a = parseSemver(actual);
  const b = parseSemver(minimum);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] > b[i];
  }
  return true;
}

function parseZipEntries(buffer, {maxEntries = 500, maxUncompressedBytes = 52428800} = {}) {
  if (!Buffer.isBuffer(buffer) || buffer.length < 22) throw new Error('Archive is not a valid ZIP file.');
  const minOffset = Math.max(0, buffer.length - 65557);
  let eocd = -1;
  for (let i = buffer.length - 22; i >= minOffset; i--) {
    if (buffer.readUInt32LE(i) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error('Archive is missing ZIP end-of-central-directory record.');
  const entryCount = buffer.readUInt16LE(eocd + 10);
  const cdSize = buffer.readUInt32LE(eocd + 12);
  const cdOffset = buffer.readUInt32LE(eocd + 16);
  if (entryCount === 0) throw new Error('ZIP archive is empty.');
  if (entryCount > maxEntries) throw new Error(`ZIP archive has too many entries (${entryCount} > ${maxEntries}).`);
  if (cdOffset + cdSize > buffer.length) throw new Error('ZIP central directory exceeds archive size.');

  const entries = new Map();
  let totalUncompressed = 0;
  let pos = cdOffset;
  for (let idx = 0; idx < entryCount; idx++) {
    if (pos + 46 > buffer.length || buffer.readUInt32LE(pos) !== 0x02014b50) {
      throw new Error('Corrupt ZIP central directory header.');
    }
    const method = buffer.readUInt16LE(pos + 10);
    const compressedSize = buffer.readUInt32LE(pos + 20);
    const uncompressedSize = buffer.readUInt32LE(pos + 24);
    const nameLen = buffer.readUInt16LE(pos + 28);
    const extraLen = buffer.readUInt16LE(pos + 30);
    const commentLen = buffer.readUInt16LE(pos + 32);
    const localHeaderOffset = buffer.readUInt32LE(pos + 42);
    const rawName = buffer.subarray(pos + 46, pos + 46 + nameLen).toString('utf8');
    pos += 46 + nameLen + extraLen + commentLen;

    if (rawName.includes('\\') || rawName.startsWith('/') || rawName.split('/').includes('..')) {
      throw new Error(`ZIP contains an unsafe entry path: ${rawName}`);
    }
    if (rawName.endsWith('/')) continue;

    if (localHeaderOffset + 30 > buffer.length || buffer.readUInt32LE(localHeaderOffset) !== 0x04034b50) {
      throw new Error(`Corrupt ZIP local file header for ${rawName}.`);
    }
    const lfNameLen = buffer.readUInt16LE(localHeaderOffset + 26);
    const lfExtraLen = buffer.readUInt16LE(localHeaderOffset + 28);
    const dataStart = localHeaderOffset + 30 + lfNameLen + lfExtraLen;
    if (dataStart + compressedSize > buffer.length) {
      throw new Error(`ZIP entry data out of bounds for ${rawName}.`);
    }
    const remainingBudget = maxUncompressedBytes - totalUncompressed;
    if (uncompressedSize > remainingBudget) {
      throw new Error(`ZIP uncompressed size exceeds limit (${maxUncompressedBytes} bytes).`);
    }
    const compressed = buffer.subarray(dataStart, dataStart + compressedSize);
    let content;
    if (method === 0) {
      content = Buffer.from(compressed);
    } else if (method === 8) {
      content = zlib.inflateRawSync(compressed, {maxOutputLength: remainingBudget});
    } else {
      throw new Error(`Unsupported ZIP compression method (${method}) for ${rawName}.`);
    }
    totalUncompressed += content.length;
    if (totalUncompressed > maxUncompressedBytes) {
      throw new Error(`ZIP uncompressed size exceeds limit (${maxUncompressedBytes} bytes).`);
    }
    if (entries.has(rawName)) throw new Error(`ZIP contains duplicate entry: ${rawName}`);
    entries.set(rawName, content);
  }
  return entries;
}

function stripCommonRoot(entries) {
  const names = [...entries.keys()];
  const firstSegments = new Set(names.map(name => name.includes('/') ? name.split('/')[0] : ''));
  if (firstSegments.size === 1) {
    const [prefix] = firstSegments;
    if (prefix && names.every(name => name.startsWith(`${prefix}/`))) {
      return new Map(names.map(name => [name.slice(prefix.length + 1), entries.get(name)]));
    }
  }
  return entries;
}

function sha256Hex(buffer) {
  return crypto.createHash('sha256').update(buffer).digest('hex');
}

function verifyQaReportZip(buffer, {expectedSha256, headSha, runId, minSkillVersion = config.qaReport?.minSkillVersion || '1.3.0', maxEntries = config.qaReport?.maxEntries || 500, maxUncompressedBytes = config.qaReport?.maxUncompressedBytes || 52428800} = {}) {
  const problems = [];
  if (!Buffer.isBuffer(buffer) || buffer.length === 0) {
    return ['QA report ZIP is empty or unreadable.'];
  }
  const actualSha = sha256Hex(buffer);
  if (expectedSha256 && actualSha !== expectedSha256.toLowerCase()) {
    return [`QA report ZIP SHA256 mismatch: expected ${expectedSha256.toLowerCase()}, got ${actualSha}.`];
  }

  let rawEntries;
  try {
    rawEntries = parseZipEntries(buffer, {maxEntries, maxUncompressedBytes});
  } catch (error) {
    return [`QA report ZIP could not be verified: ${error.message}`];
  }

  for (const name of rawEntries.keys()) {
    if (FORBIDDEN_ARCHIVE_PATTERNS.some(pattern => pattern.test(name))) {
      problems.push(`QA report ZIP contains a disallowed private file: ${name}. Remove credentials, databases and env files before uploading.`);
    }
  }

  const entries = stripCommonRoot(rawEntries);
  const indexHtml = entries.get('index.html');
  const manifestBuf = entries.get('manifest.json');
  const sumsBuf = entries.get('SHA256SUMS');

  if (!indexHtml || !indexHtml.toString('utf8').trim()) {
    problems.push('QA report ZIP must include a non-empty index.html.');
  }
  if (!manifestBuf) {
    problems.push('QA report ZIP must include manifest.json.');
  }
  if (!sumsBuf) {
    problems.push('QA report ZIP must include SHA256SUMS.');
  }

  if (manifestBuf) {
    let manifest;
    try {
      manifest = JSON.parse(manifestBuf.toString('utf8'));
    } catch {
      problems.push('QA report manifest.json is not valid JSON.');
    }
    if (manifest && typeof manifest === 'object') {
      const recordedSha = String(manifest.base_sha || manifest.commit_sha || manifest.tested_commit || '').trim().toLowerCase();
      if (!/^[a-f0-9]{7,40}$/.test(recordedSha) || !String(headSha || '').toLowerCase().startsWith(recordedSha)) {
        problems.push(`QA report manifest.json base_sha (${recordedSha || 'missing'}) does not match the current PR head; rerun isolated QA after pushing.`);
      }
      if (!String(manifest.run_id || '').trim()) {
        problems.push('QA report manifest.json must record a non-empty run_id from isolated QA.');
      } else if (runId && runId !== manifest.run_id) {
        problems.push('QA report run_id differs from the local QA run.');
      }
      if (!semverGte(manifest.skill_version, minSkillVersion)) {
        problems.push(`QA report manifest.json skill_version (${manifest.skill_version || 'missing'}) must be at least ${minSkillVersion} (use .agents/skills/panwatch-local-delivery).`);
      }
      const failedCount = Number(manifest.failed_count ?? manifest.summary?.failed ?? 0);
      if (Number.isFinite(failedCount) && failedCount > 0 || String(manifest.status || '').toUpperCase() === 'FAIL') {
        problems.push('QA report manifest.json records failing acceptance checks; resolve failures and upload a passing report.');
      }
    }
  }

  if (sumsBuf) {
    const lines = sumsBuf.toString('utf8').split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    if (!lines.length) {
      problems.push('QA report SHA256SUMS is empty.');
    } else {
      const listed = new Set();
      for (const line of lines) {
        const match = line.match(/^([a-f0-9]{64})\s+\*?(.+)$/i);
        if (!match) {
          problems.push(`QA report SHA256SUMS has an invalid line: ${line.slice(0, 60)}.`);
          break;
        }
        const expected = match[1].toLowerCase();
        const relPath = match[2].replace(/^\.\//, '');
        listed.add(relPath);
        const content = entries.get(relPath);
        if (!content) {
          problems.push(`QA report SHA256SUMS references a missing file: ${relPath}.`);
          break;
        }
        if (sha256Hex(content) !== expected) {
          problems.push(`QA report SHA256SUMS checksum mismatch for ${relPath}.`);
          break;
        }
      }
      if (!listed.has('manifest.json') || !listed.has('index.html')) {
        problems.push('QA report SHA256SUMS must cover both index.html and manifest.json.');
      }
    }
  }

  for (const [name, content] of entries.entries()) {
    if (!/\.(?:html?|json|md|txt|csv|log|js|css|svg)$/i.test(name) && name !== 'SHA256SUMS') continue;
    const text = content.toString('utf8');
    for (const rule of SECRET_TEXT_PATTERNS) {
      if (rule.pattern.test(text)) {
        problems.push(`QA report file ${name} appears to contain unsanitized sensitive data (${rule.name}); redact secrets and re-upload.`);
        break;
      }
    }
  }

  return problems;
}

class AttachmentDownloadError extends Error {
  constructor(message, {transient = false} = {}) {
    super(message);
    this.transient = transient;
  }
}

async function downloadAttachmentZip(url, {maxZipBytes = config.qaReport?.maxZipBytes || 20971520, timeoutMs = config.qaReport?.fetchTimeoutMs || 15000, repo = null} = {}) {
  if (!isAllowedAttachmentUrl(url, repo)) {
    throw new AttachmentDownloadError(GIST_HINT);
  }
  let current = url;
  for (let redirects = 0; redirects < 6; redirects++) {
    const parsed = new URL(current);
    if (parsed.protocol !== 'https:' || !ALLOWED_DOWNLOAD_HOSTS.some(pattern => pattern.test(parsed.hostname))) {
      throw new AttachmentDownloadError(`QA report redirect target host is not allowed: ${parsed.hostname}.`);
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let response;
    try {
      response = await fetch(current, {redirect: 'manual', signal: controller.signal, headers: {'User-Agent': 'panwatch-pr-policy'}});
    } catch (error) {
      clearTimeout(timer);
      throw new AttachmentDownloadError(`Failed to fetch QA report ZIP: ${error.message}`, {transient: true});
    }
    if (response.status >= 300 && response.status < 400) {
      clearTimeout(timer);
      if (PINNED_GIST_ZIP.test(url)) {
        throw new AttachmentDownloadError('A pinned Gist report must download directly without redirects.');
      }
      const location = response.headers.get('location');
      if (!location) throw new AttachmentDownloadError('QA report attachment returned a redirect without a Location header.');
      current = new URL(location, current).toString();
      continue;
    }
    if (response.status >= 500) {
      clearTimeout(timer);
      throw new AttachmentDownloadError(`GitHub report host returned HTTP ${response.status}.`, {transient: true});
    }
    if (!response.ok || (PINNED_GIST_ZIP.test(url) && response.status !== 200)) {
      clearTimeout(timer);
      throw new AttachmentDownloadError(`QA report ZIP is not accessible (HTTP ${response.status}). Check anonymous access to the pinned report.`);
    }
    const contentLength = Number(response.headers.get('content-length') || 0);
    if (contentLength > maxZipBytes) {
      clearTimeout(timer);
      throw new AttachmentDownloadError(`QA report ZIP exceeds the maximum size (${maxZipBytes} bytes).`);
    }
    const chunks = [];
    let total = 0;
    try {
      for await (const chunk of response.body) {
        const buf = Buffer.from(chunk);
        total += buf.length;
        if (total > maxZipBytes) {
          throw new AttachmentDownloadError(`QA report ZIP exceeds the maximum size (${maxZipBytes} bytes).`);
        }
        chunks.push(buf);
      }
    } catch (error) {
      clearTimeout(timer);
      if (error instanceof AttachmentDownloadError) throw error;
      throw new AttachmentDownloadError(`Interrupted while downloading QA report ZIP: ${error.message}`, {transient: true});
    }
    clearTimeout(timer);
    return Buffer.concat(chunks);
  }
  throw new AttachmentDownloadError('QA report attachment exceeded maximum redirect hops.');
}

// Keep the existing gate active during the read-only comparison period.
function meaningful(text = '') {
  return text.replace(/<!--[\s\S]*?-->/g, '').split('\n').some(line => {
    const value = line.trim().replace(/^(?:[-*]\s*)?(?:\[[ xX]\]\s*)?/, '')
      .replace(/^[`_*]+|[`_*!.。\s]+$/g, '');
    return !/^(?:#|~{3}|`{3}|>)/.test(line.trim()) &&
      !/^(?:no(?: response)?|yes|无|暂无|待补充|[-–—]+)$/i.test(value) && substantive(value);
  });
}

function riskFor(files) {
  const paths = files.flatMap(f => [f.filename, f.previous_filename]).filter(Boolean);
  const code = paths.filter(p => productionFile(p) || /(?:lock\.yaml|lock\.json|\.lock)$/i.test(p));
  const high = code.some(p => [
    /^\.github\/|^Dockerfile|^requirements.*\.txt$|^pyproject\.toml$/,
    /(?:^|\/)(?:package(?:-lock)?\.json|pnpm-lock\.yaml|[^/]+\.lock|pyproject\.toml)$/,
    /^src\/(?:platform\/(?:persistence|notifications|marketdata\/fx)|modules\/(?:portfolio|strategy|paper_trading|mobile|administration\/mcp_write))/,
    /(?:^|\/)(?:auth|security|permissions|migration|backup|credentials|device_grant|pairing|price_alert|notif|import|positions?|holdings?|valuation|trading)[^/]*[/.]/i,
  ].some(re => re.test(p)));
  const ui = code.some(p => /^frontend\/.*\.(?:tsx|jsx|css)$/.test(p));
  const tests = files.some(f => f.additions > 0 && /(?:^|\/)(?:tests?\/|__tests__\/|test_[^/]+\.py$)|\.(?:test|spec)\.[cm]?[jt]sx?$/.test(f.filename));
  return {high, ui, tests, kind: high ? 'high risk' : ui ? 'UI' : code.length ? 'standard' : tests ? 'tests' : 'docs'};
}

function lintMaterials(pr, risk, parts, problems) {
  const validation = parts.validation || parts.testing || '';
  const changes = parts.changes || parts.summary || '';
  const evidence = parts['acceptance evidence'] || '';
  const docs = risk.kind === 'docs';
  const shortDocs = docs && !Object.keys(parts).length && meaningful(pr.body || '') &&
    /\b(?:checked|verified|rendered|previewed|tested|validated)\b.{4,}/i.test((pr.body || '').replace(/<!--[\s\S]*?-->/g, ''));
  if (!shortDocs && !meaningful(changes)) problems.push('Describe the behavior change under Changes or Summary.');
  if (!docs && risk.kind !== 'tests' && !meaningful(parts.background || parts.why)) {
    problems.push('Explain the user impact under Background or Why.');
  }
  const tested = field(validation, 'Tested commit').replace(/`/g, '');
  if (tested && (!/^[a-f0-9]{7,40}$/i.test(tested) || !pr.head.sha.startsWith(tested.toLowerCase()))) {
    problems.push('Refresh stale manual evidence for this head or remove the obsolete Tested commit field.');
  }
  const results = /^[-*\s]*Commands and results:/im.test(validation)
    ? field(validation, 'Commands and results')
    : validation.replace(/^(?:[-*\s]*)(?:Tested commit|ZIP SHA256|QA report SHA256):.*$/gim, '');
  if (!shortDocs && !meaningful(results.replace(/^\s*(?:Evidence|Regression):\s*/gim, ''))) problems.push('Describe the checks and actual outcomes under Validation or Testing.');
  const steps = ['Steps', 'Expected', 'Observed', 'Evidence'].every(key => meaningful(field(evidence, key)));
  if (risk.kind !== 'docs' && /^fix\(|^hotfix\(/.test(pr.title) && !risk.tests && !steps &&
      !meaningful(field(validation, 'Regression'))) {
    problems.push('Add a regression test or describe a repeatable before/after check on a Regression: line.');
  }
  if (risk.ui && !risk.tests && !meaningful(field(evidence, 'Evidence') || field(validation, 'Evidence'))) {
    problems.push('Show the UI change with a focused test or sanitized Evidence: link or reproduction.');
  }
  if (risk.high && (!meaningful(parts['boundaries and risks'] || parts.risks) || !steps)) {
    problems.push('Describe Risks and recovery, plus Steps, Expected, Observed and Evidence in Acceptance evidence.');
  }
}

function evaluate(pr, files, scopeApproved = false, options = {}) {
  if (pr.changed_files !== files.length) throw new Error(`Incomplete file list for #${pr.number}: ${files.length}/${pr.changed_files}`);
  const production = files.filter(file => productionFile(file.filename) || (file.previous_filename && productionFile(file.previous_filename)));
  const changes = production.reduce((sum, file) => sum + file.additions + file.deletions, 0);
  const problems = [];
  if (!/^(?:feat|fix|refactor|perf|test|docs|chore|build|ci|hotfix|release)\([a-z0-9][a-z0-9-]*\): [\x21-\x7e][\x20-\x7e]*$/.test(pr.title)) {
    problems.push('Use an English Conventional Commit title: type(scope): subject.');
  }
  const parts = sections(pr.body);
  const risk = riskFor(files);
  if (options.lint) {
    lintMaterials(pr, risk, parts, problems);
  } else {
    for (const name of SECTIONS) {
      const value = parts[name.toLowerCase()] || '';
      if (name === 'Follow-up' ? !value.trim() : !substantive(value)) problems.push(`Fill the "${name}" section; comments/placeholders do not count.`);
    }
    const validation = parts.validation || '';
    const tested = field(validation, 'Tested commit').replace(/`/g, '');
    if (!/^[a-f0-9]{7,40}$/i.test(tested) || !pr.head.sha.startsWith(tested.toLowerCase())) {
      problems.push('Validation must name the current PR head in "Tested commit:" (7–40 hexadecimal characters).');
    }
    if (!substantive(field(validation, 'Commands and results'))) problems.push('Validation needs "Commands and results:" with actual outcomes, or a justified non-applicability statement.');
    for (const name of ['Steps', 'Expected', 'Observed', 'Evidence']) {
      if (!substantive(field(parts['acceptance evidence'] || '', name))) problems.push(`Acceptance evidence needs "${name}:"; link evidence or include sanitized output where appropriate.`);
    }
  }
  if (!scopeApproved && (production.length > config.maxProductionFiles || changes > config.maxProductionChanges)) {
    problems.push(`Scope exceeds the budget: ${production.length} production files / ${changes} added+deleted lines; split into independently usable PRs or request a maintainer scope exception.`);
  }

  const qaConfig = options.qaConfig || config.qaReport;
  const qaExemptApproved = Boolean(options.qaExemptApproved);
  const qaReportRequired = options.lint
    ? risk.high && qaConfig.required && !qaExemptApproved
    : isQaReportRequired(pr, production.length, qaExemptApproved, qaConfig);
  const qaReport = qaReportRequired ? extractQaReport(pr.body, options.repo || null) : null;
  if (qaReportRequired) {
    if (!qaReport.url) {
      problems.push(
        qaReport.invalidUrl
          ? `QA report rejected external link. ${GIST_HINT}`
          : `Run isolated QA (.agents/skills/panwatch-local-delivery) and link the sanitized ZIP under Validation, Testing or Acceptance evidence. ${GIST_HINT}`
      );
    }
    if (!qaReport.sha256) {
      problems.push('PRs requiring isolated QA must include "ZIP SHA256: <64-hex>" matching the linked isolated QA report ZIP.');
    }
    if (Array.isArray(options.qaZipProblems) && options.qaZipProblems.length) {
      // ZIP paths and manifest strings are untrusted, including in Markdown summaries.
      problems.push(options.qaZipProblems.some(p => p.includes('base_sha'))
        ? 'QA report base_sha does not match the current PR head.'
        : 'The QA report failed verification. Check ZIP integrity, the manifest, checksums and redaction.');
    }
  }

  const labels = new Set(pr.labels.map(label => label.name));
  if (labels.has(config.labels.needsSplit)) problems.push('A maintainer requested a scope split (pr:needs-split); ask for re-review after narrowing the PR.');
  if (labels.has(config.labels.needsEvidence)) problems.push('A maintainer requested acceptance evidence (pr:needs-evidence); ask for re-review after supplying it.');
  return {
    problems,
    risk: risk.kind,
    draft: Boolean(pr.draft),
    head: pr.head.sha,
    productionFiles: production.length,
    productionChanges: changes,
    hold: labels.has(config.labels.hold),
    qaReportRequired,
    qaReport,
  };
}

function nextState(result, previous = {}, now = new Date(), scopeSha = null, qaExemptSha = null) {
  const waiting = result.problems.length && !result.hold && !result.draft;
  const moved = previous.head && previous.head !== result.head;
  const since = waiting ? (!moved && previous.since || now.toISOString()) : null;
  const age = since ? (now - new Date(since)) / DAY : 0;
  return {
    since, scopeSha, qaExemptSha, head: result.head,
    reminder: age >= config.reminderDays,
    review: age >= config.reviewDays,
  };
}

function readState(comment) {
  if (comment?.user?.login !== 'github-actions[bot]' || !comment.body?.startsWith(MARKER)) return {};
  const raw = comment.body.match(/<!-- state:(\{[^\n]+\}) -->/)?.[1];
  try {
    const state = JSON.parse(raw || '{}');
    if (state.since && !Number.isFinite(Date.parse(state.since))) return {};
    return state;
  } catch { return {}; }
}

function notice(result, state, policyUrl) {
  const {since, scopeSha, qaExemptSha, head} = state;
  const message = result.draft ? 'Draft preview. No action is required until this is ready for review.'
    : result.hold ? 'A maintainer has paused this PR.'
    : state.review ? 'Waiting for maintainer triage. This PR stays open.'
    : state.reminder ? 'Reminder — please address the outstanding checks when ready.'
    : result.problems.length ? 'Please address the following checks.' : 'Materials checked. Awaiting maintainer review.';
  const issues = result.draft ? [] : result.problems.slice(0, 3);
  return [MARKER, `<!-- state:${JSON.stringify({since, scopeSha, qaExemptSha, head})} -->`,
    '### PanWatch contribution check', message,
    `${result.productionFiles} production files, ${result.productionChanges} lines added or removed.`,
    ...issues.map(problem => '- ' + problem),
    ...(result.problems.length > issues.length && !result.draft ? ['See the Actions summary for additional findings.'] : []),
    `[Contribution policy](${policyUrl})`].join('\n\n');
}

async function run({github, context, core, fetchZip = downloadAttachmentZip, lintMode = process.env.PR_LINT_MODE || 'audit'}) {
  const mode = process.env.PR_POLICY_MODE || 'audit';
  if (!['audit', 'enforce'].includes(mode) || !['audit', 'enforce'].includes(lintMode)) {
    throw new Error('Unknown PR policy or lint mode');
  }
  const repo = context.repo;
  const mutate = mode === 'enforce';
  const sweep = !context.payload.pull_request;
  if (mutate) {
    for (const name of Object.values(config.labels)) {
      try { await github.rest.issues.getLabel({...repo, name}); }
      catch (error) {
        if (error.status !== 404) throw error;
        await github.rest.issues.createLabel({...repo, name, color: 'fbca04', description: 'PanWatch contribution policy; see docs/pr-policy.md'});
      }
    }
  }
  const prs = sweep ? await github.paginate(github.rest.pulls.list, {...repo, state: 'open', per_page: 100}) : [context.payload.pull_request];
  const summary = [];
  for (const candidate of prs) {
    const {data: pr} = await github.rest.pulls.get({...repo, pull_number: candidate.number});
    if (pr.state !== 'open') continue;
    const files = await github.paginate(github.rest.pulls.listFiles, {...repo, pull_number: pr.number, per_page: 100});
    const comments = await github.paginate(github.rest.issues.listComments, {...repo, issue_number: pr.number, per_page: 100});
    const comment = comments.find(item => item.user?.login === 'github-actions[bot]' && item.body?.startsWith(MARKER));
    const previous = readState(comment);
    const labels = new Set(pr.labels.map(label => label.name));
    const justApproved = context.payload.action === 'labeled' && context.payload.label?.name === config.labels.scopeApproved && context.payload.pull_request?.head.sha === pr.head.sha;
    const scopeSha = labels.has(config.labels.scopeApproved) && (justApproved || previous.scopeSha === pr.head.sha) ? pr.head.sha : null;
    const justQaExempt = Boolean(config.labels.qaExempt) && context.payload.action === 'labeled' && context.payload.label?.name === config.labels.qaExempt && context.payload.pull_request?.head.sha === pr.head.sha;
    const qaExemptSha = Boolean(config.labels.qaExempt) && labels.has(config.labels.qaExempt) && (justQaExempt || previous.qaExemptSha === pr.head.sha) ? pr.head.sha : null;

    const options = {qaExemptApproved: Boolean(qaExemptSha), repo};
    const preview = evaluate(pr, files, Boolean(scopeSha), {...options, lint: true});
    const enforcing = lintMode === 'enforce';
    let result = enforcing ? preview : evaluate(pr, files, Boolean(scopeSha), options);
    if (!pr.draft && result.qaReportRequired && result.qaReport?.url && result.qaReport?.sha256) {
      let qaZipProblems = [];
      try {
        const zipBuffer = await fetchZip(result.qaReport.url, {repo});
        qaZipProblems = verifyQaReportZip(zipBuffer, {
          expectedSha256: result.qaReport.sha256,
          headSha: pr.head.sha,
        });
      } catch (error) {
        if (error instanceof AttachmentDownloadError && !error.transient) {
          qaZipProblems = [error.message];
        } else {
          throw error;
        }
      }
      if (qaZipProblems.length) {
        result = evaluate(pr, files, Boolean(scopeSha), {...options, lint: enforcing, qaZipProblems});
      }
    }

    const renewed = ['reopened', 'edited', 'ready_for_review'].includes(context.payload.action) ||
      (context.payload.action === 'unlabeled' && context.payload.label?.name === config.labels.hold);
    const state = nextState(result, renewed ? {...previous, since: null} : previous, new Date(), scopeSha, qaExemptSha);
    const lint = enforcing ? result : preview;
    summary.push(`#${pr.number} @ ${pr.head.sha} / ${lint.risk} / ${result.productionFiles} production files / ${result.productionChanges} lines`,
      `Lint (${lintMode}): ${lint.problems.length} finding(s)${pr.draft ? ' / draft' : ''}${state.review ? ' / manual triage' : ''}`,
      ...lint.problems.map(p => '- ' + p),
      ...(!enforcing ? ['Current gate:', ...result.problems.map(p => '- ' + p)] : []));
    if (!mutate) continue;
    const {data: latest} = await github.rest.pulls.get({...repo, pull_number: pr.number});
    const fingerprint = p => JSON.stringify([p.head.sha, p.base.sha, p.draft, p.title, p.body, p.labels.map(l => l.name).sort()]);
    if (latest.state !== 'open' || fingerprint(pr) !== fingerprint(latest)) continue;
    // Head-bound maintainer exceptions cover one reviewed head; a new push must be reviewed again.
    if (labels.has(config.labels.scopeApproved) && !scopeSha) await github.rest.issues.removeLabel({...repo, issue_number: pr.number, name: config.labels.scopeApproved});
    if (config.labels.qaExempt && labels.has(config.labels.qaExempt) && !qaExemptSha) await github.rest.issues.removeLabel({...repo, issue_number: pr.number, name: config.labels.qaExempt});
    if (!pr.draft && result.problems.length && !labels.has(config.labels.needsWork)) await github.rest.issues.addLabels({...repo, issue_number: pr.number, labels: [config.labels.needsWork]});
    if ((pr.draft || !result.problems.length) && labels.has(config.labels.needsWork)) await github.rest.issues.removeLabel({...repo, issue_number: pr.number, name: config.labels.needsWork});
    const policyUrl = `${context.serverUrl}/${repo.owner}/${repo.repo}/blob/${pr.base.repo.default_branch}/docs/pr-policy.md`;
    const body = notice(result, state, policyUrl);
    let target = comment?.html_url || pr.html_url;
    if (comment && comment.body !== body) await github.rest.issues.updateComment({...repo, comment_id: comment.id, body});
    else if (!comment && ((!pr.draft && (result.problems.length || result.hold)) || scopeSha || qaExemptSha)) {
      const {data: created} = await github.rest.issues.createComment({...repo, issue_number: pr.number, body});
      target = created.html_url;
    }
    await github.rest.repos.createCommitStatus({...repo, sha: pr.head.sha, context: config.statusContext,
      state: pr.draft || result.hold ? 'pending' : result.problems.length ? 'failure' : 'success', target_url: target,
      description: pr.draft ? 'Draft preview; waiting for review readiness' : result.hold ? 'Maintainer hold; automatic closure paused' : result.problems.length ? `${result.problems.length} contribution requirement(s) need attention` : 'Materials and scope checked; maintainer review required'});
  }
  core.info(`Checked ${prs.length} PR(s). See the job summary for results.`);
  await core.summary.addHeading(`PR policy: ${mode}`).addCodeBlock(summary.join('\n'), 'text').write();
}

module.exports = {
  config,
  MARKER,
  sections,
  field,
  productionFile,
  riskFor,
  meaningful,
  isExemptAuthor,
  isQaReportRequired,
  isAllowedAttachmentUrl,
  extractQaReport,
  parseZipEntries,
  verifyQaReportZip,
  AttachmentDownloadError,
  downloadAttachmentZip,
  evaluate,
  nextState,
  readState,
  notice,
  run,
};
