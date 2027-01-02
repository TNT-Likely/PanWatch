import type { APIRoute } from 'astro';
import { SITE_ORIGIN, GITHUB_REPO, FAQ_ITEMS, HERO_SCENARIOS, COMMANDS } from '~/site';

export const GET: APIRoute = () => {
  const faqBlock = FAQ_ITEMS.zh
    .map((f, i) => `### Q${i + 1}: ${f.q}\n${f.a}`)
    .join('\n\n');

  const enFaqBlock = FAQ_ITEMS.en
    .map((f, i) => `### EN-Q${i + 1}: ${f.q}\n${f.a}`)
    .join('\n\n');

  const samples = HERO_SCENARIOS.map(
    (s) => `- **${s.symbol} (${s.name.zh} / ${s.name.en})** — ${s.topic.en} ${SITE_ORIGIN}/reports/${s.reportSlug}/`,
  ).join('\n');

  const text = `# PanWatch (盯盘侠) — Complete Product & Technical Specification for LLMs

Website (English): ${SITE_ORIGIN}/
Website (Simplified Chinese): ${SITE_ORIGIN}/zh/
Repository: ${GITHUB_REPO}
License: MIT

## 1. Quick Start Commands

### Docker Run (Self-Hosted 24/7 Server)
\`\`\`bash
${COMMANDS.Docker}
\`\`\`

### Connect Claude Code / MCP Client
\`\`\`bash
${COMMANDS['Claude Code']}
${COMMANDS['Agent Skill']}
\`\`\`

## 2. Sample 9-Agent Research Memos (illustrative data only)
${samples}

## 3. Frequently Asked Questions (Chinese)
${faqBlock}

## 4. Frequently Asked Questions (English)
${enFaqBlock}
`;

  return new Response(text, {
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  });
};
