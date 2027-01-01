'use strict';

const {execFileSync, spawnSync} = require('node:child_process');
const fs = require('node:fs');

function matrix(paths) {
  const app = paths.some(p => !/^(?:docs\/|\.github\/(?:ISSUE_TEMPLATE|scripts|workflows)\/|\.agents\/|skills\/|[^/]+\.md$)/i.test(p)
    || p === '.github/workflows/ci.yml');
  return {
    app,
    zones: paths.some(p => /^(?:\.github\/workflows\/timezones\.yml|Dockerfile$|requirements[^/]*\.txt$|frontend\/|src\/|packages\/marketdata\/|tests\/|docs\/timezones)/.test(p)),
    runtime: paths.some(p => /^(?:\.github\/workflows\/javascript-runtime\.yml|src\/platform\/marketdata\/javascript_runtime\.py|tests\/test_marketdata_javascript_runtime\.py|requirements(?:-runtime)?\.txt)$/.test(p)),
    policy: paths.some(p => p.startsWith('.github/')),
    python: paths.some(p => /\.pyi?$/.test(p)),
    javascript: paths.some(p => /\.[cm]?[jt]sx?$/.test(p)),
  };
}

function diff(base) {
  const names = execFileSync('git', ['diff', '--name-status', '--find-renames', '-z', base, 'HEAD', '--'],
    {encoding: 'utf8', maxBuffer: 16 * 1024 * 1024}).split('\0');
  const entries = [];
  for (let n = 0; n < names.length - 1;) {
    const status = names[n++][0];
    const first = names[n++];
    const last = status === 'R' ? names[n++] : first;
    entries.push([status === 'A' ? null : first, status === 'D' ? null : last]);
  }
  return entries;
}

function diagnose(path, text) {
  const lines = text.split('\n');
  let messages;
  if (/\.pyi?$/.test(path)) {
    const run = spawnSync('ruff', ['check', '--isolated', '--no-cache', '--output-format=json',
      '--select=F821,F822,F823,F706', '--stdin-filename', path, '-'], {input: text, encoding: 'utf8'});
    if (![0, 1].includes(run.status)) throw run.error || new Error('Ruff could not check the input');
    messages = JSON.parse(run.stdout).map(m => [m.code, m.message, m.location.row]);
  } else if (/\.[cm]?[jt]sx?$/.test(path)) {
    const {Linter} = require('eslint');
    const parser = require('@typescript-eslint/parser');
    const rules = ['no-const-assign', 'no-dupe-keys', 'no-duplicate-case', 'no-func-assign',
      'no-unreachable', 'no-unsafe-finally', 'valid-typeof'];
    const results = new Linter().verify(text, {
      languageOptions: {parser, parserOptions: {ecmaFeatures: {jsx: /x$/.test(path)}}},
      rules: Object.fromEntries(rules.map(rule => [rule, 'error'])),
    }, {allowInlineConfig: false});
    messages = results.filter(m => m.severity === 2).map(m => [m.ruleId || 'parse', m.message, m.line]);
  } else return [];
  return messages.map(([rule, message, line]) => ({
    rule, message, line, key: JSON.stringify([rule, message, lines[line - 1]?.trim()]),
  }));
}

// A moved diagnostic is debt. A second instance on an identical line is new.
function added(before, after) {
  const counts = new Map();
  for (const {key} of before) counts.set(key, (counts.get(key) || 0) + 1);
  return after.filter(({key}) => {
    const n = counts.get(key) || 0;
    if (n === 0) return true;
    counts.set(key, n - 1);
    return false;
  });
}

function check(base, entries) {
  const findings = [];
  const read = (rev, file) => execFileSync('git', ['cat-file', 'blob', rev + ':' + file],
    {encoding: 'utf8', maxBuffer: 32 * 1024 * 1024});
  for (const [old, file] of entries) {
    if (!file || !/\.(?:pyi?|[cm]?[jt]sx?)$/.test(file)) continue;
    const before = old ? diagnose(old, read(base, old)) : [];
    for (const {line, rule, message} of added(before, diagnose(file, read('HEAD', file)))) {
      findings.push({file, line, rule, message});
    }
  }
  return findings;
}

function passed(needs) {
  if (needs.scope?.result !== 'success' || needs.lint?.result !== 'success') return false;
  return Object.entries({backend: 'app', frontend: 'app', timezones: 'zones', runtime: 'runtime'})
    .every(([job, flag]) => {
      const enabled = needs.scope.outputs?.[flag];
      return ['true', 'false'].includes(enabled) && needs[job]?.result === (enabled === 'true' ? 'success' : 'skipped');
    });
}

if (require.main === module) {
  const [cmd, base] = process.argv.slice(2);
  if (cmd === 'summary') {
    const needs = JSON.parse(process.env.JOBS);
    const lines = Object.entries(needs).map(([id, job]) => '- ' + id + ' — ' + job.result);
    fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, ['## PR lint', 'Head ' + process.env.HEAD_SHA,
      'Tested merge ' + process.env.GITHUB_SHA, ...lines, ''].join('\n'));
    if (!passed(needs)) throw new Error('An applicable check did not complete successfully.');
  } else if (!/^[a-f0-9]{40}$/.test(base)) {
    throw new Error('Expected a full base commit');
  } else if (cmd === 'scope') {
    const flags = matrix(diff(base).flat().filter(Boolean));
    for (const [key, value] of Object.entries(flags)) fs.appendFileSync(process.env.GITHUB_OUTPUT, key + '=' + value + '\n');
  } else if (cmd === 'lint') {
    const findings = check(base, diff(base));
    // JSON escaping prevents paths and parser output from injecting runner commands.
    for (const f of findings.slice(0, 50)) console.log(JSON.stringify(f));
    console.log('New lint findings: ' + findings.length);
    if (findings.length) process.exitCode = 1;
  } else throw new Error('Unknown lint command');
}

module.exports = {matrix, diff, diagnose, added, check, passed};
