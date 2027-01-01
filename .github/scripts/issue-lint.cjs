'use strict';

// Never quote issue text or attachment URLs in a summary, label or bot response.
const BOT = 'github-actions[bot]';
const DAY = 86400000;
const TYPES = ['bug', 'enhancement', 'question'];
const QUESTIONS = {
  error: ['Which step failed, or what short redacted error did you see?', '能补充失败发生在哪一步，或最后一条脱敏错误摘要吗？'],
  outcome: ['What result would help you in this situation?', '希望在这个场景下得到什么结果？'],
  context: ['What were you trying to do, and where did you get stuck?', '你在哪个操作环节遇到了什么困难？'],
  mobile: ['Which step failed on the device (for example, scanning, approval or sign-in)?', '手机上具体哪一步失败了，例如扫码、审批或登录？'],
};

function clean(text = '') {
  return (text || '').replace(/<!--[\s\S]*?-->/g, '').split('\n')
    .map(line => line.replace(/^\s*(?:[-*]\s+)?(?:\[[ xX]\]\s*)?/, '').trim())
    .filter(line => !/^(?:~{3}|`{3}|>)/.test(line))
    .filter(line => !/^(?:[-._*`\s]*|[_*`\s]*(?:no(?: response)?|none|todo|tbd|n\/?a|暂无|无|没有|待补充)[_.*!`。\s]*)$/i.test(line))
    .join(' ').trim();
}

function inspect(issue, replies = []) {
  const labels = issue.labels.map(l => l.name);
  const title = issue.title.replace(/^\s*\[(bug|feature|mobile beta|question)\]\s*/i, '');
  const body = issue.body || '';
  const fields = body.split(/^###\s+/m).slice(1).map(section => {
    const [heading, ...lines] = section.split('\n');
    return [heading.trim(), clean(lines.join('\n'))];
  });
  const value = re => fields.find(([heading]) => re.test(heading))?.[1];
  const mobile = /^\[mobile beta\]/i.test(issue.title) || value(/App version|App 版本/i) !== undefined;
  const problem = value(/problem to solve|要解决的问题/i);
  const steps = value(/steps to reproduce|复现步骤/i);
  const symptom = value(/what happened|发生了什么/i);
  const outcome = value(/desired outcome|期望结果/i);
  const logs = value(/sanitized logs|error message|脱敏日志|错误提示/i);
  const authorNotes = replies.map(r => clean(r.body)).filter(Boolean);
  const text = [title, fields.length ? fields.map(x => x[1]).join(' ') : clean(body), ...authorNotes].join(' ');
  const lang = /[\u3400-\u9fff]/.test(title + (symptom || problem || steps || clean(body))) ? 1 : 0;
  if (/^\s*\[(?:announcement|meta|报名|公告)\]/i.test(issue.title)) return {skip: true};
  if (/\[easy install\]|gitrm\.sbs|iex\s*\(\s*i(?:rm|wr)\b/i.test(issue.title + '\n' + body)) return {skip: true};
  const urgent = /数据.{0,30}(?:丢失|损坏|错位|错配|串了)|(?:泄露|泄漏|漏洞|磁盘.{0,20}满|卡死|无法启动|内部规划|串股)|data (?:loss|corrupt)|wrong (?:stock|symbol)|internal planning|leaked|credential exposure|service unavailable|\b(?:gh[pousr]_|sk-|pwmcp_)[\w-]{12,}|(?:api[_ -]?key|password|cookie|authorization|token)\s*[:=]\s*\S+/i.test(text);
  const type = TYPES.find(t => labels.includes(t)) ||
    (mobile || symptom !== undefined || /^\[bug\]|异常|报错|失败|错误|bug\b|crash|error|fails?\b/i.test(issue.title) ? 'bug' :
      problem !== undefined || /^\[feature\]|建议|希望|增加|支持|feature request/i.test(issue.title) ? 'enhancement' : 'question');
  if (urgent) return {type: type === 'question' && !labels.includes(type) ? 'bug' : type, urgent: true, lang};
  let ask;
  const free = clean(body);
  const hasDetails = (logs && !/^no$/i.test(logs)) ||
    /\b(?:HTTP\s*)?[45]\d{2}\b|\b[a-zA-Z]+(?:Error|Exception)\b/.test(symptom || '');
  if (type === 'enhancement' && (problem === '' || outcome === '')) ask = problem === '' ? 'context' : 'outcome';
  else if (type === 'bug' && (steps === '' || symptom === '') && !hasDetails) ask = mobile ? 'mobile' : 'error';
  else if (!free && !clean(title).match(/[?？]|[\u3400-\u9fff]{6}|.{24}/)) ask = 'context';
  else if (type === 'bug' && steps === undefined && free.length < 8 && !/\d{3}|Exception|Error/.test(free)) ask = 'error';
  // A meaningful follow-up goes to a human. Do not demand that the author fill the form again.
  if (authorNotes.some(note => note.length >= 4 || /\d{3}/.test(note))) ask = undefined;
  return {type, ask, lang};
}

function eligible(issue, since) {
  return issue && issue.state === 'open' && !issue.pull_request && !issue.locked &&
    issue.user.type !== 'Bot' && Date.parse(issue.created_at) > since &&
    !issue.labels.some(l => ['keep-open', 'confirmed', 'needs-decision', 'duplicate', 'invalid', 'wontfix'].includes(l.name));
}

function marker(number) {
  return '<!-- panwatch-issue-lint:v1 #' + number + ' -->';
}

function prompt(number, result, reminder) {
  const cn = result.lang;
  const message = result.ask ? QUESTIONS[result.ask][cn] + '\n\n' +
    (cn ? '请勿附上凭据、二维码、私有链接或真实持仓。' : 'Please omit credentials, QR codes, private links and real holdings.') :
    (cn ? '感谢补充，已转交维护者核对。' : 'Thanks for the update. Ready for maintainer review.');
  return marker(number) + '\n' + (reminder ? (cn ? '提醒 · ' : 'Reminder · ') : '') + message;
}

// Use only issue numbers in suggestions. Titles are compared locally and never sent to search.
function related(issue, candidates) {
  const tokens = title => {
    const result = new Set(title.toLowerCase().replace(/^\s*\[[^\]]+\]/, '').match(/[a-z0-9_]{3,}/g) || []);
    for (const [, pair] of title.matchAll(/(?=([\u3400-\u9fff]{2}))/g)) result.add(pair);
    return result;
  };
  const a = tokens(issue.title);
  return candidates.filter(other => {
    if (issue.number === other.number || other.pull_request) return false;
    const b = tokens(other.title);
    const overlap = [...a].filter(word => b.has(word)).length;
    return overlap >= 3 && overlap / (a.size + b.size - overlap) >= 0.6;
  }).slice(0, 3).map(i => '#' + i.number);
}

async function ensureLabel(github, repo, name) {
  try {
    await github.rest.issues.getLabel({...repo, name});
  } catch (err) {
    if (err.status !== 404) throw err;
    try {
      await github.rest.issues.createLabel({...repo, name, color: 'd4c5f9'});
    } catch (race) {
      if (race.status !== 422) throw race;
      await github.rest.issues.getLabel({...repo, name});
    }
  }
}

async function run({github, context, core, mode = process.env.ISSUE_LINT_MODE || 'audit', now = Date.now()}) {
  if (!['audit', 'apply'].includes(mode)) throw new Error('Invalid ISSUE_LINT_MODE');
  const {repo, payload, eventName} = context;
  const weekly = eventName === 'schedule';
  const subject = payload.issue;
  if (!weekly && (!['issues', 'issue_comment'].includes(eventName) ||
      !eligible(subject, 0) || payload.sender?.type === 'Bot' ||
      (eventName === 'issue_comment' && payload.comment?.user.id !== subject.user.id))) return;
  const {data: workflow} = await github.rest.actions.getWorkflow({...repo, workflow_id: 'issue-lint.yml'});
  const since = Date.parse(workflow.created_at);
  if (!Number.isFinite(since)) throw new Error('Cannot determine the issue lint rollout boundary');
  if (!weekly && !eligible(subject, since)) return;
  // Limit the report and similarity hints to issues created after this workflow, never the backlog.
  let data;
  try {
    ({data} = await github.rest.search.issuesAndPullRequests({
      q: 'repo:' + repo.owner + '/' + repo.repo + ' is:issue is:open created:>' + new Date(since).toISOString(),
      sort: 'created', order: 'desc', per_page: 100,
    }));
  } catch (error) {
    if (weekly) throw error;
    core.warning('Related issue lookup unavailable. Continuing this issue only.');
    data = {items: [], incomplete_results: true};
  }
  const recent = data.items.filter(issue => eligible(issue, since) && !inspect(issue).skip);
  const report = [];
  const api = github.rest.issues;
  for (const candidate of weekly ? recent : [subject]) {
    const key = {...repo, issue_number: candidate.number};
    const {data: issue} = await api.get(key);
    if (!eligible(issue, since) || inspect(issue).skip) continue;
    const comments = await github.paginate(api.listComments, {...key, per_page: 100});
    const own = comments.find(c => c.user.login === BOT && c.body?.startsWith(marker(issue.number) + '\n'));
    const replies = comments.filter(c => c.user.id === issue.user.id);
    const result = inspect(issue, replies);
    const labels = issue.labels.map(l => l.name);
    const waiting = labels.includes('needs-info');
    const candidates = related(issue, recent);
    const active = new Set(comments.filter(c => c.user.type !== 'Bot').map(c => c.user.id));
    const human = comments.some(c => c.user.id !== issue.user.id && ['OWNER', 'MEMBER', 'COLLABORATOR'].includes(c.author_association) && c.user.login !== BOT);
    const age = own ? (now - Date.parse(own.created_at)) / DAY : 0;
    const overdue = waiting && age >= 30;
    const decision = result.urgent ? 'priority review' : overdue ? 'review waiting issue' :
      human ? 'maintainer engaged' : result.ask ? 'ask for ' + result.ask : 'ready';
    report.push('#' + issue.number + ' ' + result.type + ' / ' + decision +
      (active.size > 1 ? ' / multiple participants' : '') +
      (candidates.length ? ' / compare ' + candidates.join(', ') : ''));
    // Admission is possible on a live opened event only. Updates and weekly runs
    // may act only on the bot's own unresolved request for this exact issue.
    const opening = eventName === 'issues' && payload.action === 'opened' && !own;
    if (mode !== 'apply' || human || (!opening && !(own && waiting)) ||
        (waiting && !own) || (weekly && (!waiting || age < 14 || overdue))) continue;
    const add = [];
    if (opening && !TYPES.some(l => labels.includes(l))) add.push(result.type);
    if (result.urgent) add.push('needs-decision');
    else if (opening && result.ask) add.push('needs-info');
    for (const name of add) await ensureLabel(github, repo, name);
    const {data: current} = await api.get(key);
    if (!eligible(current, since) || issue.updated_at !== current.updated_at ||
        issue.comments !== current.comments || JSON.stringify(issue.labels) !== JSON.stringify(current.labels)) continue;
    if (add.length) await api.addLabels({...key, labels: add});
    if (result.ask || own) {
      const body = prompt(issue.number, result, result.ask && age >= 14);
      if (!own) await api.createComment({...key, body});
      else if (own.body !== body) await api.updateComment({...repo, comment_id: own.id, body});
    }
    if (own && waiting && !result.ask) await api.removeLabel({...key, name: 'needs-info'});
  }
  const extra = data.total_count > recent.length || data.incomplete_results ? ' (limited to eligible recent results)' : '';
  await core.summary.addHeading('Issue lint / ' + mode + extra)
    .addCodeBlock(report.join('\n') || 'No eligible issues.', 'text').write();
}

module.exports = {run, inspect, clean, related};
