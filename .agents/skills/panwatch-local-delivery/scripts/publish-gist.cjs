'use strict';

// Local delivery only. The PR workflow verifies evidence and never publishes it.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {execFileSync} = require('node:child_process');
const {parseArgs} = require('node:util');
const {config, verifyQaReportZip} = require('../../../../.github/scripts/pr-policy.cjs');

const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

function command(program, args, {cwd, input} = {}) {
  return execFileSync(program, args, {
    cwd, input, encoding: 'utf8', timeout: 120000,
    env: {...process.env, GH_HOST: 'github.com', GH_PROMPT_DISABLED: '1', GIT_TERMINAL_PROMPT: '0'},
  }).trim();
}

function readEvidence(dir, names, headSha, runId) {
  if (!names.length || names.filter(name => /\.zip$/i.test(name)).length > 1) {
    throw new Error('List the sanitized files to publish, with at most one QA report.');
  }
  if (!fs.lstatSync(dir).isDirectory()) throw new Error('Expected a local publish directory.');
  return names.map(name => {
    if (!/^[a-z0-9][a-z0-9._-]*\.(zip|png|mp4|webm|mov|gif|jpe?g|webp)$/i.test(name)) {
      throw new Error('Use plain report or media filenames. Put text evidence inside the checked ZIP.');
    }
    const file = path.join(dir, name);
    const stat = fs.lstatSync(file);
    if (!stat.isFile() || !stat.size) throw new Error('Expected a nonempty regular file: ' + name);
    const zip = /\.zip$/i.test(name);
    if (zip && stat.size > config.qaReport.maxZipBytes) throw new Error('QA ZIP exceeds policy size.');
    const bytes = fs.readFileSync(file);
    const hash = sha256(bytes);
    if (zip) {
      const problems = verifyQaReportZip(bytes, {headSha, runId});
      if (problems.length) throw new Error(problems.join('\n'));
    }
    return {name, bytes, hash};
  });
}

async function verify(url, file) {
  const response = await fetch(url, {redirect: 'manual', signal: AbortSignal.timeout(60000)});
  if (response.status !== 200) throw new Error('Raw Gist returned HTTP ' + response.status + ' for ' + file.name);
  const type = (response.headers.get('content-type') || '').split(';')[0];
  if (/\.png$/i.test(file.name) && type !== 'image/png') throw new Error('Unexpected PNG type: ' + type);
  const hash = createHash('sha256');
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.length;
    if (size > file.bytes.length) throw new Error('Oversized Gist download: ' + file.name);
    hash.update(chunk);
  }
  if (size !== file.bytes.length || hash.digest('hex') !== file.hash) {
    throw new Error('Gist download differs from ' + file.name);
  }
  return {name: file.name, url, type, size, sha256: file.hash};
}

async function publish({run, pr, gist}, names, exec = command) {
  if (!run || !/^[1-9]\d*$/.test(pr)) throw new Error('Pass --run <private QA run> and --pr <number>.');
  const stat = fs.lstatSync(run);
  if (!stat.isDirectory() || (stat.mode & 0o077)) throw new Error('Expected a private QA run directory.');
  const root = fs.realpathSync(run);
  const meta = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json')));
  const head = meta.base_sha;
  if (meta.owner !== 'panwatch-isolated-qa-v1' || !meta.run_id || !/^[a-f0-9]{40}$/.test(head) ||
      fs.readFileSync(path.join(root, '.panwatch-qa-run'), 'utf8') !== meta.run_id ||
      exec('git', ['rev-parse', 'HEAD']) !== head) throw new Error('QA run or tested commit mismatch.');
  const files = readEvidence(path.join(root, 'publish'), names, head, meta.run_id);
  const delivery = path.join(root, 'delivery');
  fs.mkdirSync(delivery, {recursive: true, mode: 0o700});
  if (!fs.lstatSync(delivery).isDirectory()) throw new Error('Expected a local delivery directory.');
  const idPath = path.join(delivery, 'gist_id');
  const receiptPath = path.join(delivery, 'gist.json');
  for (const file of [idPath, receiptPath]) {
    const entry = fs.lstatSync(file, {throwIfNoEntry: false});
    if (entry && !entry.isFile()) throw new Error('Expected a local receipt file.');
  }
  const saved = fs.existsSync(idPath) && fs.readFileSync(idPath, 'utf8').trim();
  if (saved && gist && saved !== gist) throw new Error('Supplied Gist differs from the saved receipt.');
  const description = 'PanWatch PR #' + pr + ' test materials';
  const login = exec('gh', ['api', 'user', '--jq', '.login']);
  let id = saved || gist;
  if (!id) {
    const link = exec('gh', ['gist', 'create', '--desc', description, '--filename', 'README.md', '-'],
      {input: '# ' + description + '\n'});
    id = link.split('/').pop();
    if (/^[a-f0-9]{32}$/.test(id)) fs.writeFileSync(idPath, id + '\n');
  }
  if (!/^[a-f0-9]{32}$/.test(id)) throw new Error('Invalid Gist ID.');
  const owner = exec('gh', ['api', 'gists/' + id, '--jq', '[.owner.login,.public,.description] | @tsv']);
  if (owner !== [login, 'false', description].join('\t')) throw new Error('Expected your secret Gist for this PR.');
  if (!fs.existsSync(idPath)) fs.writeFileSync(idPath, id + '\n');

  const dir = fs.mkdtempSync(path.join(delivery, 'gist-'));
  const git = (...args) => exec('git', ['-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential', ...args], {cwd: dir});
  try {
    git('clone', '-q', '--depth=1', 'https://gist.github.com/' + id + '.git', '.');
    for (const {name, bytes} of files) {
      const dest = path.join(dir, name);
      if (!fs.existsSync(dest)) fs.writeFileSync(dest, bytes, {flag: 'wx'});
      else if (!fs.lstatSync(dest).isFile() || !fs.readFileSync(dest).equals(bytes)) {
        throw new Error('Use a new filename for changed evidence: ' + name);
      }
    }
    git('add', '--', ...names);
    if (git('diff', '--cached', '--name-only')) {
      git('commit', '-qm', 'test(qa): publish evidence for PanWatch #' + pr + ' at ' + head.slice(0, 8));
      git('push', '-q', 'origin', 'HEAD');
    }
    const revision = git('rev-parse', 'HEAD');
    const prefix = 'https://gist.githubusercontent.com/' + login + '/' + id + '/raw/' + revision + '/';
    const artifacts = [];
    for (const file of files) artifacts.push(await verify(prefix + file.name, file));
    const receipt = {pr, head, id, revision, artifacts};
    fs.writeFileSync(receiptPath, JSON.stringify(receipt, null, 2) + '\n');
    return receipt;
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
}

if (require.main === module) {
  const {values, positionals} = parseArgs({allowPositionals: true,
    options: {run: {type: 'string'}, pr: {type: 'string'}, gist: {type: 'string'}}});
  publish(values, positionals).then(receipt => console.log(JSON.stringify(receipt, null, 2))).catch(error => {
    console.error('Gist evidence pending. ' + error.message);
    process.exitCode = 1;
  });
}

module.exports = {publish};
