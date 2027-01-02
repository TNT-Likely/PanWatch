export type Lang = 'zh' | 'en';

export const SITE_ORIGIN = 'https://panwatch.beejz.com';
export const GITHUB_REPO = 'https://github.com/TNT-Likely/PanWatch';
export const DOCKER_HUB = 'https://hub.docker.com/r/sunxiao0721/panwatch';
export const DESKTOP_VERSION = '0.3.0';
export const DESKTOP_RELEASE = `${GITHUB_REPO}/releases/tag/desktop/${DESKTOP_VERSION}`;
export const TESTFLIGHT_URL = 'https://testflight.apple.com/join/9Dn9fx7A';
export const ANDROID_BETA_URL = `${GITHUB_REPO}/issues/307`;

export const COMMANDS = {
  Docker: 'docker run -d --name panwatch --restart unless-stopped -e TZ=Asia/Shanghai -p 8000:8000 -v panwatch_data:/app/data sunxiao0721/panwatch:latest',
  'Claude Code': 'claude mcp add --transport http panwatch http://localhost:8000/mcp --header "Authorization: Bearer pwmcp_YOUR_TOKEN"',
  'Agent Skill': 'npx skills add TNT-Likely/PanWatch --skill panwatch',
};

export function localePrefix(lang: Lang) {
  return lang === 'zh' ? '/zh' : '';
}

export function alternateUrl(pathname: string) {
  const clean = pathname.endsWith('/') ? pathname : `${pathname}/`;
  const enPath = clean.replace(/^\/zh\//, '/');
  return { zhUrl: `${SITE_ORIGIN}/zh${enPath}`, enUrl: `${SITE_ORIGIN}${enPath}` };
}

// Illustrative prices and traces for the sample reports. No market data is fetched.
export const HERO_SCENARIOS = [
  {
    symbol: '510300.SH',
    name: { zh: '沪深 300 ETF', en: 'CSI 300 ETF' },
    price: '¥4.128', change: '+1.62%', decimals: 3,
    reportSlug: '510300-csi300-etf',
    topic: { zh: '放量突破后，如何判断上方压力？', en: 'Does volume support the breakout?' },
  },
  {
    symbol: '00700.HK',
    name: { zh: '腾讯控股', en: 'Tencent' },
    price: 'HK$438.60', change: '+2.38%', decimals: 2,
    reportSlug: '00700-tencent',
    topic: { zh: '回购能抵消流动性压力吗？', en: 'Can buybacks offset liquidity pressure?' },
  },
  {
    symbol: 'NVDA',
    name: { zh: '英伟达', en: 'NVIDIA' },
    price: '$142.80', change: '−0.84%', decimals: 2,
    reportSlug: 'nvda-ai-compute',
    topic: { zh: '财报前，为什么先设提醒？', en: 'Why set an alert before earnings?' },
  },
] as const;

export const FAQ_ITEMS = {
  zh: [
    { q: '持仓数据存在哪里？', a: '持仓和提醒规则保存在运行 PanWatch 的电脑或服务器上。使用云端模型或消息推送时，相关内容会发给你配置的服务商。' },
    { q: '不装 Docker 可以用吗？', a: '可以。在 Apple 芯片 Mac 或 Windows 11 x64 上安装 Full 版即可在本机运行。已有服务器的用户可以选择 Lite 版。' },
    { q: '可以导入已有持仓吗？', a: '可以导入富途、盈透和 Ghostfolio 的持仓文件，也可以导入 TradingView 自选列表。确认预览后才会写入。' },
    { q: '可以用本地模型做投研吗？', a: '可以。把模型地址指向本机的 Ollama，或使用兼容 OpenAI 接口的服务。行情和新闻仍需从数据源获取。' },
  ],
  en: [
    { q: 'Where is my portfolio stored?', a: 'Your holdings and alerts live on the computer or server running PanWatch. Cloud models and notification services receive the content you send through them.' },
    { q: 'Do I need Docker?', a: 'The Full desktop app runs on Apple silicon Macs and Windows 11 x64 without Docker. Use Lite to connect to an existing server.' },
    { q: 'Can I import my holdings?', a: 'Import positions from IBKR, Futu or Ghostfolio, or a watchlist from TradingView. Check the preview before applying changes.' },
    { q: 'Can I run AI research locally?', a: 'Connect to Ollama on your machine or choose an OpenAI-compatible provider. Quotes and news still come from market data sources.' },
  ],
};
