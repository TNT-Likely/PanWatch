'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {run, inspect, clean, related} = require('./issue-lint.cjs');

const START = '2027-01-01T00:00:00Z';
const DAY = 86400000;
const fixture = overrides => ({
  number: 23, created_at: '2027-01-02T00:00:00Z', updated_at: '2027-01-03T00:00:00Z',
  state: 'open', user: {type: 'User', id: 5}, labels: [], comments: 0,
  title: '[Bug] 盘中分析没有建议',
  body: '### What happened? / 发生了什么？\n分析降级无建议\n### Steps to reproduce / 复现步骤\nNO\n### Sanitized logs\n```shell\nNO\n```',
  ...overrides,
});

function harness(overrides, mode = 'apply') {
  const item = fixture(overrides);
  const comments = [], writes = [], summary = [];
  const api = {
    get: async () => ({data: structuredClone(item)}),
    listComments: async () => structuredClone(comments),
    getLabel: async () => ({}),
    addLabels: async ({labels}) => {
      writes.push(['add', labels]);
      item.labels.push(...labels.map(name => ({name})));
    },
    removeLabel: async ({name}) => {
      writes.push(['remove', name]);
      item.labels = item.labels.filter(l => l.name !== name);
    },
    createComment: async ({body}) => {
      writes.push(['create', body]);
      comments.push({id: 10, user: {login: 'github-actions[bot]', type: 'Bot'}, body, created_at: item.created_at});
    },
    updateComment: async ({comment_id, body}) => {
      writes.push(['edit', body]);
      comments.find(c => c.id === comment_id).body = body;
    },
  };
  const github = {rest: {
    issues: api, actions: {getWorkflow: async () => ({data: {created_at: START}})},
    search: {issuesAndPullRequests: async ({q}) => {
      assert.match(q, /is:issue is:open created:>2027-01-01/);
      return {data: {items: [item]}};
    }},
  }, paginate: fn => fn()};
  const check = async (action = 'opened', days = 0) => {
    const eventName = action === 'schedule' ? 'schedule' : action === 'created' ? 'issue_comment' : 'issues';
    const payload = {issue: item, action, sender: {type: 'User'}, comment: comments.at(-1)};
    const core = {warning() {}, summary: {
      addHeading() {return this;}, addCodeBlock(msg) {summary.push(msg); return this;}, async write() {},
    }};
    await run({github, context: {repo: {owner: 'test', repo: 'repo'}, eventName, payload}, core,
      mode, now: Date.parse(item.created_at) + DAY * days});
  };
  return {check, comments, item, writes, summary, github, api};
}

test('rejects placeholders, preserves valid negative answers and errors', () => {
  for (const text of ['NO', '_No response_', '<!-- filler -->', '[ ]', '```shell\nTODO\n```', '无']) assert.equal(clean(text), '');
  assert.equal(clean('No results after clicking Save'), 'No results after clicking Save');
  assert.equal(inspect(fixture()).ask, 'error');
  assert.equal(inspect(fixture({body: '### Steps to reproduce\nNO\n### Error message\nHTTP 504 after save'})).ask, undefined);
});
test('English and Chinese free text, form and mobile feedback', () => {
  assert.equal(inspect(fixture({title: 'Crash on save', body: 'Save an account twice. The second write fails.'})).type, 'bug');
  assert.equal(inspect(fixture({title: '批量添加自选', body: '一行一只股票，导入时保留顺序。'})).ask, undefined);
  assert.equal(inspect(fixture({title: '[Feature] grouping', body: '### Problem to solve\nMany accounts\n### Desired outcome\n_No response_'})).ask, 'outcome');
  assert.equal(inspect(fixture({title: '[Mobile beta] signing in', body: '### Steps to reproduce\nNO'})).ask, 'mobile');
  assert.equal(inspect(fixture({title: 'Which data provider supports HK?', body: ''})).type, 'question');
});
test('similarity reports only numbers, does not flag weak matches', () => {
  for (const title of ['[Bug] Cannot save my selected model', '持仓列表没有刷新']) {
    assert.deepEqual(related(fixture({title}), [fixture({number: 4, title}), fixture({title}), fixture({number: 5, title: '持仓账户'})]), ['#4']);
  }
});
test('default audit mode summarizes without writing or echoing private text', async () => {
  const h = harness({body: 'token=synthetic-private-value'}, 'audit');
  await h.check();
  assert.deepEqual(h.writes, []);
  assert.match(h.summary.join(), /priority review/);
  assert.doesNotMatch(h.summary.join(), /synthetic/);
});
test('no admission before workflow creation, even on edited, reopened, reply and weekly events', async () => {
  for (const created_at of [START, '2026-09-01', 'invalid']) {
    const h = harness({created_at});
    h.api.get = () => assert.fail('old issue read');
    for (const event of ['opened', 'reopened', 'edited', 'schedule']) await h.check(event);
    assert.deepEqual(h.writes, []);
  }
});
test('no rollout boundary fails closed', async () => {
  const h = harness();
  h.github.rest.actions.getWorkflow = async () => ({data: {}});
  await assert.rejects(h.check(), /boundary/);
  assert.deepEqual(h.writes, []);
});
test('skip special, manual, bot, locked, spam, closed and PR threads', async () => {
  for (const overrides of [{pull_request: {}}, {locked: true}, {state: 'closed'}, {user: {type: 'Bot'}},
    {title: '[Easy Install] example'}, ...['keep-open', 'needs-info', 'confirmed', 'needs-decision'].map(name => ({labels: [{name}]}))]) {
    const h = harness(overrides);
    await h.check();
    assert.deepEqual(h.writes, []);
  }
});
test('free text with evidence does not receive a template prompt', async () => {
  const h = harness({body: 'Tap Save twice and look at the second response.'});
  await h.check();
  assert.deepEqual(h.writes, [['add', ['bug']]]);
});
test('sensitive or critical reports receive priority without a public prompt', async () => {
  const h = harness({body: '数据丢失 password=synthetic'});
  await h.check();
  assert.deepEqual(h.writes, [['add', ['bug', 'needs-decision']]]);
  assert.doesNotMatch(JSON.stringify(h.summary), /synthetic/);
});
test('opening twice, then an author reply, results in a single updated comment and no closure', async () => {
  const h = harness();
  await h.check();
  await h.check();
  assert.equal(h.comments.length, 1);
  assert.match(h.comments[0].body, /脱敏/);
  h.comments.push({user: {id: 5}, body: 'The API returned HTTP 504'});
  await h.check('created');
  await h.check('reopened');
  assert.deepEqual(h.writes.map(w => w[0]), ['add', 'create', 'edit', 'remove']);
  assert.equal(h.item.state, 'open');
  assert.deepEqual(h.item.labels, [{name: 'bug'}]);
});
test('reopens, edits and weekly summaries cannot start a new request', async () => {
  const h = harness();
  for (const action of ['reopened', 'edited', 'schedule']) await h.check(action);
  assert.deepEqual(h.writes, []);
});
test('issue body update resolves missing evidence, never removes human labels', async () => {
  const h = harness({labels: [{name: 'enhancement'}], body: '### Desired outcome\nTODO'});
  await h.check();
  h.item.body = '### Desired outcome\nBatch add securities';
  await h.check('edited');
  assert.deepEqual(h.item.labels, [{name: 'enhancement'}]);
});
test('old prompt without bot authorship, other replies and late manual intervention cannot trigger writes', async () => {
  const h = harness();
  await h.check();
  h.writes.length = 0;
  h.comments[0].user = {id: 200, login: 'other'};
  await h.check('created');
  await h.check('schedule', 18);
  assert.deepEqual(h.writes, []);
  const raced = harness();
  let calls = 0;
  raced.api.get = async () => ({data: ++calls === 1 ? raced.item : fixture({labels: [{name: 'keep-open'}]})});
  await raced.check();
  assert.deepEqual(raced.writes, []);
});
test('one in-place reminder after 14 days, manual review only at 30', async () => {
  const h = harness();
  await h.check();
  for (const days of [7, 14, 21, 31]) await h.check('schedule', days);
  assert.equal(h.writes.filter(w => w[0] === 'edit').length, 1);
  assert.match(h.summary.at(-1), /review waiting/);
  assert.equal(h.item.state, 'open');
});

test('recognized announcements and maintainer engagement suppress automated requests', async () => {
  const post = harness({title:'[公告] 加入测试'});
  await post.check();
  assert.deepEqual(post.writes, []);
  const h = harness();
  await h.check();
  h.comments.push({user: {id: 11, login: 'maintainer'}, author_association:'OWNER', body:'I will look at this'});
  h.writes.length = 0;
  await h.check('schedule', 15);
  assert.deepEqual(h.writes, []);
});

test('suggestion lookup failure does not prevent triage and unknown modes are rejected', async () => {
  const h = harness();
  h.github.rest.search.issuesAndPullRequests = async () => {throw new Error('timeout');};
  await h.check();
  assert.equal(h.comments.length,1);
  const invalid = harness({}, 'invalid');
  await assert.rejects(invalid.check(), /Invalid/);
  assert.deepEqual(invalid.writes,[]);
});
test('author changes on a pre-rollout issue do not even trigger a similarity query', async () => {
  const h = harness({created_at:'2026-01-01'});
  h.comments.push({user:{id:5}, body:'New information.'});
  h.github.rest.search.issuesAndPullRequests = () => assert.fail('No search for a historical issue');
  await h.check('created');
  assert.deepEqual(h.writes,[]);
});
