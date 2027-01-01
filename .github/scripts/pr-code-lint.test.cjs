'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {execFileSync} = require('node:child_process');
const {matrix, added, passed} = require('./pr-code-lint.cjs');

test('docs and workflow paths remain explicit, application and contract checks follow either side of renames', () => {
  assert.deepEqual(matrix(['README.md', 'docs/fix.md']), {
    app:false, zones:false, runtime:false, policy:false, python:false, javascript:false,
  });
  assert.equal(matrix(['.github/scripts/issue-lint.cjs']).policy, true);
  assert.equal(matrix(['frontend/src/menu.tsx']).javascript, true);
  assert.equal(matrix(['packages/marketdata/test.py']).python, true);
  assert.equal(matrix(['docs/timezones.md']).zones, true);
  assert.equal(matrix(['docs/example.md', 'src/platform/marketdata/javascript_runtime.py']).runtime, true);
  assert.equal(matrix(['packages/common/api.ts']).app, true);
  assert.equal(matrix(['requirements-runtime.txt']).zones, true);
  assert.equal(matrix(['README.md', 'new-runtime.conf']).app, true);
});
test('line moves do not create findings, extra copies still count', () => {
  assert.deepEqual(added([{key: 'x', line: 2}], [{key: 'x', line: 5}, {key: 'x', line: 6}]), [{key: 'x', line: 6}]);
});
test('missing or cancelled dependencies and unexplained skips fail the aggregate', () => {
  const ok = {result:'success'};
  const skip = {result:'skipped'};
  const jobs = {scope:{...ok, outputs:{app:'true', zones:'false', runtime:'true'}}, lint:ok, backend:ok, frontend:ok,
    timezones:skip, runtime:ok};
  assert.equal(passed(jobs),true);
  assert.equal(passed({...jobs,scope:{...ok,outputs:{app:'false',zones:'false',runtime:'false'}},
    frontend:skip,backend:skip,runtime:skip}),true);
  for (const job of ['scope','lint','backend','frontend','runtime']) {
    for (const result of ['cancelled','failure','skipped',undefined]) {
      assert.equal(passed({...jobs,[job]:{result}}),false);
    }
  }
  assert.equal(passed({...jobs,scope:ok}),false);
  assert.equal(passed({...jobs,runtime:undefined}),false);
});
test('lint CLI checks committed blobs, renamed paths, deletions and typed JSX with isolated tools',
  {skip: process.env.TEST_CODE_LINT !== '1'}, t => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(),'pw-code-lint-'));
    t.after(() => fs.rmSync(dir, {recursive:true, force:true}));
    const options = {cwd:dir, encoding:'utf8', env:{...process.env, GIT_DIR:undefined, GIT_WORK_TREE:undefined}};
    const git = (...args) => execFileSync('git',args,options).trim();
    const write = (name, content) => fs.writeFileSync(path.join(dir,name),content);
    const commit = () => {
      git('add','.');
      git('-c','user.name=fixture','-c','user.email=fixture@example.invalid','commit','-q','-m','test(ci): run a fixture');
      return git('rev-parse','HEAD');
    };
    git('init','-q');
    write('original.py','print(existing)\n');
    write('delete.js','const v = 1; v++;\n');
    const base = commit();
    git('mv','original.py','renamed file.py');
    git('rm','delete.js');
    write('component.tsx','const render = (v: number) => <p>{v}</p>;\n');
    const clean = commit();
    const script = path.resolve(__dirname,'pr-code-lint.cjs');
    const lint = rev => execFileSync(process.execPath,[script,'lint',rev],options);
    assert.match(lint(base),/findings: 0/);
    write('renamed file.py','# new header\nprint(existing)\nprint(created)\n');
    write('bad.ts','function f(v: string) { return v; v.trim(); }');
    write('bad.jsx','const x = 1; x = 2;');
    commit();
    write('bad.ts','');
    assert.throws(() => lint(clean), err => {
      assert.equal(err.status,1);
      assert.match(err.stdout,/findings: 3/);
      assert.match(err.stdout,/F821/);
      assert.match(err.stdout,/no-unreachable/);
      assert.match(err.stdout,/no-const-assign/);
      assert.doesNotMatch(err.stdout,/existing/);
      return true;
    });
  });
