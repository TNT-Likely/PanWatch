'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const zlib = require('node:zlib');
const {publish} = require('../../.agents/skills/panwatch-local-delivery/scripts/publish-gist.cjs');
const {
  config,
  MARKER,
  evaluate,
  riskFor,
  meaningful,
  productionFile,
  isExemptAuthor,
  isQaReportRequired,
  isAllowedAttachmentUrl,
  downloadAttachmentZip,
  extractQaReport,
  verifyQaReportZip,
  AttachmentDownloadError,
  nextState,
  readState,
  notice,
  run,
} = require('./pr-policy.cjs');

const SHA = 'a'.repeat(40);
const ATTACHMENT_URL = 'https://github.com/user-attachments/files/12345678/panwatch-qa-report.zip';
const GIST_URL = 'https://gist.githubusercontent.com/qa-owner/' + 'b'.repeat(32) +
  '/raw/' + 'c'.repeat(40) + '/panwatch-qa-aaaaaaa.zip';
const BODY = `## Background
A report action loses its selected symbol.
## Changes
Preserve the symbol when opening the report.
## Scope
One report action; unrelated flows are excluded.
## Validation
Tested commit: ${SHA}
Commands and results:
- node --test report.test.cjs: 3 passed
## Acceptance evidence
Steps: Open a temporary symbol and request a report.
Expected: The selected symbol is used.
Observed: The selected symbol is present in the report request.
Evidence: Sanitized request output: symbol=SPY, market=US.
## Boundaries and risks
Only this action changes; no migration or real notification.
## Follow-up
None`;

// Default test PR uses an exempt maintainer login so existing non-QA policy tests stay focused;
// external-contributor QA enforcement is tested explicitly with user: {login: 'external-dev'}.
const makePr = changes => ({
  number: 1,
  title: 'fix(reports): preserve the selected symbol',
  body: BODY,
  user: {login: 'TNT-Likely'},
  head: {sha: SHA},
  base: {repo: {default_branch: 'main'}},
  labels: [],
  changed_files: 1,
  state: 'open',
  created_at: '2020-01-01T00:00:00Z',
  html_url: 'https://github.com/example/repo/pull/1',
  ...changes,
});
const FILES = [{filename: 'src/report.py', additions: 10, deletions: 2}];
const NOW = new Date('2026-10-13T00:00:00Z');

function crc32(buf) {
  let crc = 0xffffffff;
  for (let i = 0; i < buf.length; i++) {
    crc ^= buf[i];
    for (let j = 0; j < 8; j++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function buildZip(fileMap, {deflate = true} = {}) {
  const locals = [];
  const centrals = [];
  let offset = 0;
  for (const [name, raw] of Object.entries(fileMap)) {
    const content = Buffer.isBuffer(raw) ? raw : Buffer.from(String(raw), 'utf8');
    const nameBuf = Buffer.from(name, 'utf8');
    const method = deflate ? 8 : 0;
    const compressed = deflate ? zlib.deflateRawSync(content) : content;
    const crc = crc32(content);

    const local = Buffer.alloc(30 + nameBuf.length);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(method, 8);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(compressed.length, 18);
    local.writeUInt32LE(content.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    nameBuf.copy(local, 30);
    locals.push(local, compressed);

    const central = Buffer.alloc(46 + nameBuf.length);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(method, 10);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(compressed.length, 20);
    central.writeUInt32LE(content.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE(offset, 42);
    nameBuf.copy(central, 46);
    centrals.push(central);

    offset += local.length + compressed.length;
  }
  const cdBuf = Buffer.concat(centrals);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(centrals.length, 8);
  eocd.writeUInt16LE(centrals.length, 10);
  eocd.writeUInt32LE(cdBuf.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cdBuf, eocd]);
}

function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

function makeValidQaZip({headSha = SHA, skillVersion = '1.3.0', prefix = 'report/', extraFiles = {}, manifestOverrides = {}, deflate = true} = {}) {
  const indexHtml = Buffer.from('<!doctype html><html><body><h1>PanWatch QA Report</h1></body></html>', 'utf8');
  const manifest = Buffer.from(JSON.stringify({
    run_id: 'run-1234',
    base_sha: headSha,
    skill_version: skillVersion,
    summary: {passed: 4, failed: 0, skipped: 0},
    ...manifestOverrides,
  }, null, 2), 'utf8');
  const entries = {
    [`${prefix}index.html`]: indexHtml,
    [`${prefix}manifest.json`]: manifest,
    ...extraFiles,
  };
  const sums = [
    `${sha256(indexHtml)}  index.html`,
    `${sha256(manifest)}  manifest.json`,
  ].join('\n') + '\n';
  entries[`${prefix}SHA256SUMS`] = Buffer.from(sums, 'utf8');
  const zip = buildZip(entries, {deflate});
  return {zip, zipSha256: sha256(zip)};
}

function bodyWithQaReport(zipSha256, url = ATTACHMENT_URL) {
  return `${BODY.replace('## Acceptance evidence', `### Test report\n\n[Download the test report (ZIP)](${url})\n\nZIP SHA256: \`${zipSha256}\`\n\n## Acceptance evidence`)}`;
}

for (const name of ['tests/test_prices.py', 'frontend/tests/view.test.tsx', 'src/__tests__/test.py', 'README.zh-CN.md', 'docs/demo.md', 'frontend/pnpm-lock.yaml', '.github/scripts/pr-policy.test.cjs']) {
  test(`exclude ${name} from production budget`, () => assert.equal(productionFile(name), false));
}
for (const name of ['src/api.py', 'frontend/src/View.tsx', 'frontend/src/i18n/locales/en-US/common.json', '.github/workflows/build.yml', 'Dockerfile']) {
  test(`include ${name} in production budget`, () => assert.equal(productionFile(name), true));
}
test('focused PR with current-head evidence passes', () => assert.deepEqual(evaluate(makePr(), FILES).problems, []));
test('title format requires scope and English', () => {
  for (const title of ['feat: add market', 'feat(market): 新增市场']) assert.match(evaluate(makePr({title}), FILES).problems.join(' '), /title/);
});
test('template-only evidence and comments fail', () => {
  const result = evaluate(makePr({body: BODY.replace('Observed: The selected symbol is present in the report request.', 'Observed: <!-- insert result -->')}), FILES);
  assert.match(result.problems.join(' '), /Observed/);
});
test('stale tested commit fails and short current SHA passes', () => {
  assert.match(evaluate(makePr({body: BODY.replace(SHA, 'b'.repeat(40))}), FILES).problems.join(' '), /current PR head/);
  assert.deepEqual(evaluate(makePr({body: BODY.replace(SHA, SHA.slice(0, 7))}), FILES).problems, []);
});
test('missing report sections fail', () => assert.match(evaluate(makePr({body: '## Background\nAn issue.'}), FILES).problems.join(' '), /Acceptance evidence/));
test('size sums additions and deletions; tests do not inflate it', () => {
  const files = [{filename: 'src/large.py', additions: 401, deletions: 400}, {filename: 'tests/test_big.py', additions: 2000, deletions: 0}];
  const pr = makePr({changed_files: 2});
  assert.match(evaluate(pr, files).problems.join(' '), /Scope exceeds/);
  assert.deepEqual(evaluate(pr, files, true).problems, []);
});
test('file count budget applies independently of line count', () => {
  const files = Array.from({length: 21}, (_, i) => ({filename: `src/${i}.py`, additions: 1, deletions: 0}));
  assert.match(evaluate(makePr({changed_files: 21}), files).problems.join(' '), /Scope exceeds/);
});
test('source renamed to documentation still counts', () => {
  const files = [{filename: 'docs/old.md', previous_filename: 'src/old.py', additions: 900, deletions: 0}];
  assert.equal(evaluate(makePr(), files).productionChanges, 900);
});
test('incomplete file API data fails safely', () => assert.throws(() => evaluate(makePr({changed_files: 2}), FILES), /Incomplete file list/));
test('scope exception does not waive maintainer evidence requests', () => {
  assert.match(evaluate(makePr({labels: [{name: config.labels.needsEvidence}]}), FILES, true).problems.join(' '), /maintainer requested acceptance/);
});

// --- Isolated QA report enforcement tests ---

test('repository owner (TNT-Likely) PRs are automatically exempted from mandatory QA ZIP', () => {
  assert.equal(isExemptAuthor({user: {login: 'TNT-Likely'}}), true);
  assert.equal(isExemptAuthor({user: {login: 'tnt-likely'}}), true);
  assert.equal(isExemptAuthor({user: {login: 'external-dev'}}), false);
  assert.equal(isExemptAuthor({}), false);
  assert.equal(isQaReportRequired(makePr({user: {login: 'TNT-Likely'}}), 1, false), false);
  assert.deepEqual(evaluate(makePr({user: {login: 'TNT-Likely'}}), FILES).problems, []);
});

test('external docs/test-only PRs (0 production files) are automatically exempted from QA ZIP', () => {
  const testOnly = [{filename: 'tests/test_evaluations_api.py', additions: 8, deletions: 2}];
  const pr = makePr({user: {login: 'external-dev'}});
  const result = evaluate(pr, testOnly);
  assert.equal(result.qaReportRequired, false);
  assert.deepEqual(result.problems, []);
});

test('external production PR without QA report ZIP link and SHA256 fails', () => {
  const pr = makePr({user: {login: 'external-dev'}});
  const result = evaluate(pr, FILES);
  assert.equal(result.qaReportRequired, true);
  assert.match(result.problems.join('\n'), /panwatch-local-delivery/);
  assert.match(result.problems.join('\n'), /ZIP SHA256/);
});

test('external production PR with non-GitHub ZIP URL is rejected (SSRF guard)', () => {
  const {zipSha256} = makeValidQaZip();
  assert.equal(isAllowedAttachmentUrl(ATTACHMENT_URL), true);
  assert.equal(isAllowedAttachmentUrl('https://evil.example.com/report.zip'), false);
  assert.equal(isAllowedAttachmentUrl('http://github.com/user-attachments/files/1/r.zip'), false);
  const pr = makePr({user: {login: 'external-dev'}, body: bodyWithQaReport(zipSha256, 'https://evil.example.com/report.zip')});
  const result = evaluate(pr, FILES);
  assert.match(result.problems.join('\n'), /rejected external link/);
});

test('only canonical, revision-pinned Gist ZIPs are eligible for QA', () => {
  assert.equal(isAllowedAttachmentUrl(GIST_URL), true);
  for (const url of [
    GIST_URL.replace('https:', 'http:'),
    GIST_URL.replace('gist.githubusercontent.com', 'gist.github.com'),
    GIST_URL.replace('.com/', '.com.example.org/'),
    GIST_URL.replace('.com/', '.com:444/'),
    GIST_URL.replace('https://', 'https://user@'),
    GIST_URL.replace('b'.repeat(32), 'unrecognized'),
    GIST_URL.replace('c'.repeat(40) + '/', ''),
    GIST_URL.replace('c'.repeat(40), 'HEAD'),
    GIST_URL.replace('c'.repeat(40), 'c'.repeat(7)),
    GIST_URL.replace('/raw/', '/temp/../raw/'),
    GIST_URL.replace('/panwatch-', '/nested%2Fpanwatch-'),
    GIST_URL.replace('.zip', '.png'), GIST_URL + '?download=1', GIST_URL + '#fragment',
  ]) {
    assert.equal(isAllowedAttachmentUrl(url), false, url);
    assert.equal(extractQaReport(bodyWithQaReport('f'.repeat(64), url)).url, null, url);
  }
  const migrated = bodyWithQaReport('f'.repeat(64), GIST_URL).replace('### Test report', ATTACHMENT_URL);
  assert.equal(extractQaReport(migrated).url, GIST_URL);
  assert.equal(extractQaReport(migrated.replace('## Validation', '## Testing')).url, GIST_URL);
});

test('Gist downloads stay on the pinned URL and retain byte limits', async t => {
  const {zip} = makeValidQaZip();
  const request = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, GIST_URL);
    assert.equal(init.redirect, 'manual');
    return new Response(zip, {headers: {'content-type': 'application/octet-stream'}});
  });
  assert.deepEqual(await downloadAttachmentZip(GIST_URL), zip);
  await assert.rejects(downloadAttachmentZip(GIST_URL, {maxZipBytes: 5}), /maximum size/);
  request.mock.mockImplementation(async () => new Response(zip, {status: 206}));
  await assert.rejects(downloadAttachmentZip(GIST_URL), /HTTP 206/);
  request.mock.mockImplementation(async () => Response.redirect(ATTACHMENT_URL));
  await assert.rejects(downloadAttachmentZip(GIST_URL), /redirect/i);
  await assert.rejects(downloadAttachmentZip(GIST_URL.replace('c'.repeat(40), 'main')), /Gist/);
  assert.equal(request.mock.callCount(), 4);
});

function deliveryRun(t) {
  const run = fs.mkdtempSync(path.join(os.tmpdir(), 'panwatch-publish-'));
  t.after(() => fs.rmSync(run, {recursive: true, force: true}));
  const meta = {owner: 'panwatch-isolated-qa-v1', base_sha: SHA, run_id: 'run-1234'};
  fs.writeFileSync(path.join(run, 'manifest.json'), JSON.stringify(meta));
  fs.writeFileSync(path.join(run, '.panwatch-qa-run'), meta.run_id);
  const dir = path.join(run, 'publish');
  fs.mkdirSync(dir);
  return {run, dir, options: {run, pr: '77'}};
}

test('publisher rejects unsafe files, stale reports and mismatched runs before GitHub access', async t => {
  const {dir, options} = deliveryRun(t);
  const exec = (program, args) => {
    assert.equal(program, 'git');
    assert.deepEqual(args, ['rev-parse', 'HEAD']);
    return SHA;
  };
  fs.symlinkSync('../manifest.json', path.join(dir, 'linked.png'));
  for (const names of [[], ['../secret.png'], ['private.json'], ['a.zip', 'b.zip'], ['linked.png']]) {
    await assert.rejects(publish(options, names, exec), /report|regular file/i);
  }
  for (const [changes, error] of [
    [{headSha: 'c'.repeat(40)}, /base_sha/],
    [{manifestOverrides: {run_id: 'other'}}, /run_id/],
    [{extraFiles: {'report/credentials.json': '{}'}}, /private file/],
  ]) {
    fs.writeFileSync(path.join(dir, 'qa.zip'), makeValidQaZip(changes).zip);
    await assert.rejects(publish(options, ['qa.zip'], exec), error);
  }
});

test('publisher refuses another owner, public Gist or unrelated PR before cloning', async t => {
  const {dir, options} = deliveryRun(t);
  fs.writeFileSync(path.join(dir, 'qa.zip'), makeValidQaZip().zip);
  for (const identity of ['other\tfalse\t77', 'qa-owner\ttrue\t77', 'qa-owner\tfalse\t88']) {
    const [owner, visibility, pr] = identity.split('\t');
    const exec = (program, args) => {
      if (program === 'git') {
        assert.deepEqual(args, ['rev-parse', 'HEAD']);
        return SHA;
      }
      assert.equal(args[0], 'api');
      if (args[1] === 'user') return 'qa-owner';
      return [owner, visibility, 'PanWatch PR #' + pr + ' test materials'].join('\t');
    };
    await assert.rejects(publish({...options, gist: 'b'.repeat(32)}, ['qa.zip'], exec), /secret Gist/);
  }
});

test('publisher retries in place, verifies every file and only stages explicit names', async t => {
  const {run, dir, options} = deliveryRun(t);
  const {zip, zipSha256} = makeValidQaZip();
  const png = Buffer.from('89504e470d0a1a0a', 'hex');
  const names = ['panwatch-qa-aaaaaaa.zip', 'after.png'];
  fs.writeFileSync(path.join(dir, names[0]), zip);
  fs.writeFileSync(path.join(dir, names[1]), png);
  fs.writeFileSync(path.join(dir, 'unlisted.png'), png);
  const delivery = path.join(run, 'delivery');
  const id = 'b'.repeat(32);
  let creates = 0, pushes = 0;
  const exec = (program, args, {cwd} = {}) => {
    if (program === 'gh') {
      if (args[1] === 'user') return 'qa-owner';
      if (args[1] === 'gists/' + id) return 'qa-owner\tfalse\tPanWatch PR #77 test materials';
      assert.deepEqual(args.slice(0, 2), ['gist', 'create']);
      assert.ok(!args.includes('--public') && !args.includes('--web'));
      creates++;
      return 'https://gist.github.com/qa-owner/' + id;
    }
    if (!cwd) return SHA;
    if (args.includes('clone') && pushes) {
      fs.writeFileSync(path.join(cwd, names[0]), zip);
      fs.writeFileSync(path.join(cwd, names[1]), png);
    }
    if (args.includes('add')) assert.deepEqual(args.slice(args.indexOf('--') + 1), names);
    if (args.includes('diff')) return pushes ? '' : names.join('\n');
    if (args.includes('push')) pushes++;
    if (args.includes('rev-parse')) return 'c'.repeat(40);
  };
  let valid = false;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.redirect, 'manual');
    assert.equal(init.headers, undefined);
    if (url === GIST_URL) return new Response(zip);
    assert.equal(url, GIST_URL.replace(names[0], names[1]));
    return new Response(valid ? png : Buffer.alloc(png.length), {headers: {'Content-Type': 'image/png'}});
  });
  await assert.rejects(publish(options, names, exec), /differs/);
  assert.deepEqual(fs.readdirSync(delivery), ['gist_id']);
  valid = true;
  const receipt = await publish(options, names, exec);
  assert.equal(receipt.artifacts[0].url, GIST_URL);
  assert.deepEqual(receipt.artifacts.map(a => a.sha256), [zipSha256, sha256(png)]);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(delivery, 'gist.json'))), receipt);
  fs.writeFileSync(path.join(dir, names[1]), Buffer.concat([png, png]));
  await assert.rejects(publish(options, names, exec), /new filename/);
  assert.equal(creates, 1);
  assert.equal(pushes, 1);
});

test('extractQaReport parses both panwatch-local-delivery and explicit QA report field styles', () => {
  const sha = 'f'.repeat(64);
  const a = extractQaReport(bodyWithQaReport(sha));
  assert.equal(a.url, ATTACHMENT_URL);
  assert.equal(a.sha256, sha);
  const b = extractQaReport(`${BODY}\nQA report: ${ATTACHMENT_URL}\nQA report SHA256: ${sha}\n`);
  assert.equal(b.url, null); // Outside Validation / Acceptance evidence sections
  const c = extractQaReport(BODY.replace('Evidence:', `QA report: ${ATTACHMENT_URL}\nQA report SHA256: ${sha}\nEvidence:`));
  assert.equal(c.url, ATTACHMENT_URL);
  assert.equal(c.sha256, sha);
});

test('verifyQaReportZip passes for valid deflated and stored QA report archives', () => {
  for (const deflate of [true, false]) {
    const {zip, zipSha256} = makeValidQaZip({deflate});
    assert.deepEqual(verifyQaReportZip(zip, {expectedSha256: zipSha256, headSha: SHA}), []);
  }
});

test('verifyQaReportZip catches SHA256 mismatch, stale head, old skill version, failing summary, tampered checksums and secrets', () => {
  const {zip} = makeValidQaZip();
  assert.match(verifyQaReportZip(zip, {expectedSha256: '0'.repeat(64), headSha: SHA}).join('\n'), /SHA256 mismatch/);

  const stale = makeValidQaZip({headSha: 'b'.repeat(40)});
  assert.match(verifyQaReportZip(stale.zip, {expectedSha256: stale.zipSha256, headSha: SHA}).join('\n'), /base_sha/);

  const oldSkill = makeValidQaZip({skillVersion: '1.0.0'});
  assert.match(verifyQaReportZip(oldSkill.zip, {expectedSha256: oldSkill.zipSha256, headSha: SHA}).join('\n'), /skill_version/);

  const failedRun = makeValidQaZip({manifestOverrides: {summary: {passed: 2, failed: 1}}});
  assert.match(verifyQaReportZip(failedRun.zip, {expectedSha256: failedRun.zipSha256, headSha: SHA}).join('\n'), /failing acceptance checks/);

  const leakedFile = makeValidQaZip({extraFiles: {'report/private/credentials.json': '{"password":"secret"}'}});
  assert.match(verifyQaReportZip(leakedFile.zip, {expectedSha256: leakedFile.zipSha256, headSha: SHA}).join('\n'), /disallowed private file/);

  const leakedToken = makeValidQaZip({extraFiles: {'report/notes.txt': 'AUTH_PASSWORD=supersecret'}});
  assert.match(verifyQaReportZip(leakedToken.zip, {expectedSha256: leakedToken.zipSha256, headSha: SHA}).join('\n'), /unsanitized sensitive data/);

  const tampered = buildZip({
    'index.html': '<h1>Modified</h1>',
    'manifest.json': JSON.stringify({run_id: 'r1', base_sha: SHA, skill_version: '1.3.0'}),
    'SHA256SUMS': `${'1'.repeat(64)}  index.html\n${'2'.repeat(64)}  manifest.json\n`,
  });
  assert.match(verifyQaReportZip(tampered, {expectedSha256: sha256(tampered), headSha: SHA}).join('\n'), /checksum mismatch/);
});

// --- Policy workflow state & sweep tests ---

test('old PR gets a fresh full notice window', () => {
  const state = nextState({problems: ['missing'], hold: false}, {}, NOW);
  assert.equal(state.since, NOW.toISOString());
  assert.equal(state.review, false);
});
test('7-day reminders and 30-day triage never mark a PR for closure', () => {
  const previous = {since: '2026-10-01T00:00:00Z'};
  assert.equal(nextState({problems: ['different'], hold: false}, previous, NOW).reminder, true);
  assert.equal(nextState({problems: ['different'], hold: false}, previous, NOW).review, false);
  assert.equal(nextState({problems: ['different'], hold: false}, previous, new Date('2026-10-31T00:00:00Z')).review, true);
});
test('hold and compliance clear the clock; releasing hold gets a new window', () => {
  const paused = nextState({problems: ['missing'], hold: true}, {since: '2020-01-01T00:00:00Z'}, NOW);
  assert.equal(paused.review, false);
  assert.equal(paused.since, null);
  assert.equal(nextState({problems: ['missing'], hold: false}, paused, NOW).since, NOW.toISOString());
  assert.equal(nextState({problems: [], hold: false}, {since: '2020-01-01T00:00:00Z'}, NOW).since, null);
});
test('only the policy bot can provide persisted state', () => {
  const body = `${MARKER}\n<!-- state:{"since":"2020-01-01T00:00:00Z"} -->`;
  assert.deepEqual(readState({user: {login: 'contributor'}, body}), {});
  assert.equal(readState({user: {login: 'github-actions[bot]'}, body}).since, '2020-01-01T00:00:00Z');
  assert.deepEqual(readState({user: {login: 'github-actions[bot]'}, body: `${MARKER}\n<!-- state:{"since":"invalid"} -->`}), {});
});

function harness({pr = makePr(), previous = null, latest = null, files = FILES, fetchZip = null} = {}) {
  let current = structuredClone(pr);
  let reads = 0;
  let comments = previous ? [{id: 11, html_url: 'https://github.com/example/repo/pull/1#issuecomment-11', user: {login: 'github-actions[bot]'}, body: notice({problems: ['missing'], productionFiles: 1, productionChanges: 12, hold: false}, previous, 'https://example.com/policy')}] : [];
  const writes = [];
  const write = (method, action) => async args => {writes.push({method, args}); return action ? action(args) : {data: {}};};
  const github = {rest: {
    pulls: {list: async () => [current], get: async () => ({data: structuredClone(++reads > 1 && latest ? latest : current)}), listFiles: async () => files,
      update: write('close', args => {current.state = args.state; return {data: current};})},
    issues: {getLabel: async () => ({data: {}}), listComments: async () => comments,
      addLabels: write('addLabels', args => {current.labels.push(...args.labels.map(name => ({name})));}),
      removeLabel: write('removeLabel', args => {current.labels = current.labels.filter(label => label.name !== args.name);}),
      updateComment: write('updateComment', args => {comments[0].body = args.body;}),
      createComment: write('createComment', args => {const comment = {id: 12, html_url: 'https://github.com/example/repo/pull/1#issuecomment-12', body: args.body, user: {login: 'github-actions[bot]'}}; comments.push(comment); return {data: comment};})},
    repos: {createCommitStatus: write('status')}
  }, paginate: async (fn, args) => fn(args)};
  const summary = {addHeading() {return this;}, addCodeBlock() {return this;}, async write() {}};
  return {
    github,
    context: {repo: {owner: 'example', repo: 'repo'}, serverUrl: 'https://github.com', payload: {}},
    core: {info() {}, summary},
    fetchZip: fetchZip || (async () => { throw new Error('unexpected fetchZip'); }),
    writes,
  };
}
async function execute(h, mode = 'enforce') {
  const old = process.env.PR_POLICY_MODE;
  process.env.PR_POLICY_MODE = mode;
  try { await run(h); } finally {if (old === undefined) delete process.env.PR_POLICY_MODE; else process.env.PR_POLICY_MODE = old;}
}
const EXPIRED = {since: '2020-01-01T00:00:00Z', scopeSha: null};

test('audit performs no mutations even for expired invalid PRs', async () => {
  const h = harness({pr: makePr({body: ''}), previous: EXPIRED});
  await execute(h, 'audit');
  assert.deepEqual(h.writes, []);
});
test('first enforced notice never closes old backlog immediately', async () => {
  const h = harness({pr: makePr({body: ''})});
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'close'), false);
  assert.equal(h.writes.find(write => write.method === 'status').args.sha, SHA);
});
test('daily sweep leaves overdue PRs open for maintainer triage', async () => {
  const h = harness({pr: makePr({body: ''}), previous: EXPIRED});
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'close'), false);
  assert.match(h.writes.find(w => w.method === 'updateComment').args.body, /Waiting for maintainer triage/);
});
test('metadata updates do not close PRs', async () => {
  const h = harness({pr: makePr({body: ''}), previous: EXPIRED});
  h.context.payload = {action: 'edited', pull_request: makePr({body: ''})};
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'close'), false);
});
test('reopening gets a fresh correction period', async () => {
  const h = harness({pr: makePr({body: ''}), previous: EXPIRED});
  h.context.payload = {action: 'reopened', pull_request: makePr({body: ''})};
  await execute(h);
  const state = readState({user: {login: 'github-actions[bot]'}, body: h.writes.find(write => write.method === 'updateComment').args.body});
  assert.ok(Date.parse(state.since) > Date.parse(EXPIRED.since));
});
test('a late hold or head/body update prevents stale writes', async () => {
  for (const changes of [{labels: [{name: config.labels.hold}]}, {head: {sha: 'b'.repeat(40)}}, {body: BODY}]) {
    const h = harness({pr: makePr({body: ''}), previous: EXPIRED, latest: makePr({body: '', ...changes})});
    await execute(h);
    assert.deepEqual(h.writes, []);
  }
});
test('hold does not make the merge status green', async () => {
  const h = harness({pr: makePr({labels: [{name: config.labels.hold}]})});
  await execute(h);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'pending');
});
test('scope exception is bound to the approved head and revoked on a push', async () => {
  const h = harness({pr: makePr({labels: [{name: config.labels.scopeApproved}]}), previous: {...EXPIRED, scopeSha: 'b'.repeat(40)}});
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'removeLabel' && write.args.name === config.labels.scopeApproved), true);
});
test('scope exception never waives missing evidence and overdue PRs stay open', async () => {
  const h = harness({pr: makePr({body: '', labels: [{name: config.labels.scopeApproved}]}), previous: {...EXPIRED, scopeSha: SHA}});
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'close'), false);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'failure');
});
test('a compliant PR awaiting maintainer review is kept open', async () => {
  const h = harness({previous: EXPIRED});
  await execute(h);
  assert.equal(h.writes.some(write => write.method === 'close'), false);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'success');
});

test('external production PR passes end-to-end when a valid QA ZIP is attached', async () => {
  const {zip, zipSha256} = makeValidQaZip();
  const pr = makePr({user: {login: 'external-dev'}, body: bodyWithQaReport(zipSha256)});
  const h = harness({pr, fetchZip: async () => zip});
  await execute(h);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'success');
});

test('both gates verify the report against the PR head, independently of the Gist revision', async () => {
  for (const lintMode of ['audit', 'enforce']) {
    for (const bad of ['none', 'head', 'checksum']) {
      const {zip, zipSha256} = makeValidQaZip({headSha: bad === 'head' ? 'c'.repeat(40) : SHA});
      const body = bodyWithQaReport(bad === 'checksum' ? '0'.repeat(64) : zipSha256, GIST_URL);
      const pr = makePr({user: {login: 'external-dev'}, body});
      const files = [{...FILES[0], filename: '.github/scripts/pr-policy.cjs'}];
      const h = harness({pr, files, fetchZip: async url => {
        assert.equal(url, GIST_URL);
        return zip;
      }});
      h.lintMode = lintMode;
      await execute(h);
      assert.equal(h.writes.find(w => w.method === 'status').args.state, bad === 'none' ? 'success' : 'failure');
    }
  }
});

test('external production PR fails when downloaded QA ZIP has a stale head SHA', async () => {
  const {zip, zipSha256} = makeValidQaZip({headSha: 'c'.repeat(40)});
  const pr = makePr({user: {login: 'external-dev'}, body: bodyWithQaReport(zipSha256)});
  const h = harness({pr, fetchZip: async () => zip});
  await execute(h);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'failure');
  const comment = h.writes.find(write => write.method === 'createComment').args.body;
  assert.match(comment, /base_sha/);
});

test('external production PR fails cleanly when ZIP attachment returns 404', async () => {
  const {zipSha256} = makeValidQaZip();
  const pr = makePr({user: {login: 'external-dev'}, body: bodyWithQaReport(zipSha256)});
  const h = harness({pr, fetchZip: async () => { throw new AttachmentDownloadError('QA report ZIP is not accessible (HTTP 404)'); }});
  await execute(h);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'failure');
});

test('transient attachment host outage throws without starting a closure clock', async () => {
  const {zipSha256} = makeValidQaZip();
  const pr = makePr({user: {login: 'external-dev'}, body: bodyWithQaReport(zipSha256)});
  const h = harness({pr, fetchZip: async () => { throw new AttachmentDownloadError('HTTP 503', {transient: true}); }});
  await assert.rejects(() => execute(h), /HTTP 503/);
  assert.equal(h.writes.some(write => write.method === 'close' || write.method === 'status'), false);
});

test('pr:qa-exempt label exempts an external PR for that head and is revoked on a new push', async () => {
  const pr = makePr({user: {login: 'external-dev'}, labels: [{name: config.labels.qaExempt}]});
  const h1 = harness({pr});
  h1.context.payload = {action: 'labeled', label: {name: config.labels.qaExempt}, pull_request: pr};
  await execute(h1);
  assert.equal(h1.writes.find(write => write.method === 'status').args.state, 'success');

  const h2 = harness({pr, previous: {...EXPIRED, qaExemptSha: 'b'.repeat(40)}});
  await execute(h2);
  assert.equal(h2.writes.some(write => write.method === 'removeLabel' && write.args.name === config.labels.qaExempt), true);
  assert.equal(h2.writes.find(write => write.method === 'status').args.state, 'failure');
});

test('day-seven reminder edits the persistent notice once', async () => {
  const h = harness({pr: makePr({body: ''}), previous: {since: new Date(Date.now() - 8 * 86400000).toISOString()}});
  await execute(h);
  await execute(h);
  assert.equal(h.writes.filter(w => w.method === 'updateComment' && w.args.body.includes('Reminder')).length, 1);
  assert.equal(h.writes.some(w => w.method === 'createComment'), false);
});
test('stale label events cannot approve a newer head', async () => {
  const h = harness({pr: makePr({labels: [{name: config.labels.scopeApproved}]}), previous: EXPIRED});
  h.context.payload = {action: 'labeled', label: {name: config.labels.scopeApproved}, pull_request: makePr({head: {sha: 'b'.repeat(40)}})};
  await execute(h);
  assert.ok(h.writes.some(write => write.method === 'removeLabel'));
});
test('a new maintainer scope approval exempts size for exactly that head', async () => {
  const files = [{filename: 'src/large.py', additions: 1000, deletions: 0}];
  const pr = makePr({labels: [{name: config.labels.scopeApproved}]});
  const h = harness({pr, files});
  h.context.payload = {action: 'labeled', label: {name: config.labels.scopeApproved}, pull_request: pr};
  await execute(h);
  assert.equal(h.writes.find(write => write.method === 'status').args.state, 'success');
});

test('removing a hold grants a new window even if no paused sweep ran', async () => {
  const h = harness({pr: makePr({body: ''}), previous: EXPIRED});
  h.context.payload = {action: 'unlabeled', label: {name: config.labels.hold}, pull_request: makePr({body: ''})};
  await execute(h);
  const state = readState({user: {login: 'github-actions[bot]'}, body: h.writes.find(write => write.method === 'updateComment').args.body});
  assert.ok(Date.parse(state.since) > Date.parse(EXPIRED.since));
});

const lint = (pr, files = FILES, options = {}) =>
  evaluate(makePr({changed_files: files.length, ...pr}), files, false, {lint: true, ...options});
const brief = '## Why\nClicking twice loses the selection.\n## Summary\nKeep the selected symbol.\n## Testing\nRegression: click twice, selection now persists.';

test('both formats accept a small external fix and compute scope without requiring a ZIP', () => {
  for (const body of [brief, BODY]) {
    const result = lint({body, user: {login: 'contributor'}});
    assert.deepEqual(result.problems, []);
    assert.equal(result.productionChanges, 12);
    assert.equal(result.qaReportRequired, false);
  }
});
test('standalone placeholders, empty checkboxes and stale manual proof fail for all authors', () => {
  for (const bad of ['NO', ' _No response_', 'TODO', '```shell\nNO\n```', '- [ ]', '无', '<!-- demo -->']) {
    assert.equal(meaningful(bad), false);
    assert.ok(lint({body: BODY.replace('A report action loses its selected symbol.', bad)}).problems.length);
  }
  assert.equal(meaningful('No matches after clearing the search'), true);
  assert.match(lint({body: BODY.replace(SHA, 'aaaaaab')}).problems.join(), /stale/);
  assert.ok(lint({body: BODY.replace('- node --test report.test.cjs: 3 passed', 'NO')}).problems.length);
});
test('concise docs and test-only PRs are exempt from unrelated acceptance steps', () => {
  assert.deepEqual(lint({title:'docs(site): fix link', body:'Fix the link. Verified the target loads.'}, [{filename:'docs/a.md'}]).problems, []);
  assert.deepEqual(lint({title:'test(site): add coverage', body:'## Changes\nExercise invalid links.\n## Validation\nTwo tests passed.'},
    [{filename:'tests/test_reports.py', additions: 10}]).problems, []);
});
test('a production fix requires a regression check or a focused test', () => {
  const body = brief.replace('Regression:', 'Smoke:');
  assert.match(lint({body}).problems.join(), /regression/i);
  assert.deepEqual(lint({body}, [...FILES, {filename:'tests/test_reports.py', additions:2}]).problems, []);
  assert.match(lint({body}, [...FILES, {filename:'tests/test_reports.py', deletions:2}]).problems.join(), /regression/i);
});
test('scope, UI and sensitive paths maintain independent requirements', () => {
  assert.match(lint({body:brief}, [{...FILES[0],filename:'frontend/src/pages/Panel.tsx'}]).problems.join(), /UI/);
  for (const path of ['frontend/pnpm-lock.yaml', 'src/modules/portfolio/position_import.py', 'src/platform/persistence/database.py',
    'src/modules/administration/api/auth.py', 'src/modules/strategy/strategy_engine.py', '.github/workflows/ci.yml']) {
    const files = [{...FILES[0], filename:'docs/doc.md', previous_filename:path}];
    assert.equal(riskFor(files).high, true, path);
    for (const login of ['TNT-Likely', 'contributor']) {
      assert.equal(lint({user:{login}}, files).qaReportRequired, true);
      assert.equal(lint({user:{login}}, files,{qaExemptApproved:true}).qaReportRequired, false);
      assert.match(lint({body:brief, user:{login}}, files,{qaExemptApproved:true}).problems.join(), /recovery/);
    }
  }
});
test('a draft receives pending status, no reminders, uploads, or action labels', async () => {
  const h = harness({pr: makePr({draft:true, body:'',user:{login:'external'}})});
  await execute(h);
  assert.deepEqual(h.writes.map(w => w.method), ['status']);
  assert.equal(h.writes[0].args.state, 'pending');
  assert.equal(nextState({draft:true,problems:['missing']}, EXPIRED).since, null);
});
test('new head starts a new wait and review has no deadline', () => {
  assert.equal(nextState({head:SHA,problems:['fix']},{...EXPIRED,head:'b'.repeat(40)},NOW).since, NOW.toISOString());
  assert.equal(nextState({head:SHA,problems:[]}, EXPIRED).since,null);
});
test('shadow and enforcement share the one established status and never waive a hold', async () => {
  for (const [lintMode, hold, expected] of [['audit',false,'failure'],['enforce',false,'success'],['enforce',true,'pending']]) {
    const h = harness({pr:makePr({body:brief,labels:hold ? [{name:'pr:hold'}] : []})});
    h.lintMode = lintMode;
    await execute(h);
    const statuses = h.writes.filter(w => w.method === 'status');
    assert.equal(statuses.length,1);
    assert.equal(statuses[0].args.context,'PR policy');
    assert.equal(statuses[0].args.state,expected);
  }
});

test('enforced risk-based mode verifies real ZIPs for owner and external heads alike', async () => {
  for (const login of ['TNT-Likely', 'external-dev']) {
    for (const headSha of [SHA, 'b'.repeat(40)]) {
      const {zip,zipSha256} = makeValidQaZip({headSha});
      const files = [{...FILES[0], filename:'src/platform/persistence/migrations.py'}];
      const h = harness({pr: makePr({user:{login},body:bodyWithQaReport(zipSha256)}), files, fetchZip: async () => zip});
      h.lintMode = 'enforce';
      await execute(h);
      assert.equal(h.writes.find(w => w.method === 'status').args.state, headSha === SHA ? 'success' : 'failure');
    }
  }
});
test('untrusted report link is never repeated in an automated notice', () => {
  const pr = makePr({user: {login:'external'}, body: bodyWithQaReport('1'.repeat(64), 'https://example.test/private-sentinel.zip')});
  const result = evaluate(pr, FILES);
  assert.match(result.problems.join(), /rejected external link/);
  assert.doesNotMatch(notice(result, EXPIRED, 'policy'),/private-sentinel/);
});
