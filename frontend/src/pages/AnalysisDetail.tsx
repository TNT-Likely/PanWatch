import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { useEffect, useState, type ReactNode } from 'react'
import { useParams, useNavigate, useSearchParams } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  ArrowLeft,
  FileDown,
  ImageDown,
  List,
  ChevronDown,
  Target,
  TrendingUp,
  MessageSquare,
  Newspaper,
  BarChart3,
  Scale,
  ShieldAlert,
  History,
  type LucideIcon,
} from 'lucide-react'
import {
  tradingAgentsApi,
  type DeepAnalysisResult,
  type HistoryComparisonResponse,
} from '@panwatch/api'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { useTranslation } from 'react-i18next'
import { buildAnalysisSections } from '@panwatch/biz-ui/analysis-sections'
import { AnalysisMetadata } from '@panwatch/biz-ui/components/analysis-metadata'
import { AnalysisReader } from '@panwatch/biz-ui/components/analysis-reader'
import ShareCardModal from '../components/ShareCardModal'
import { suggestionPresentation, type SuggestionStateInput } from '@panwatch/biz-ui/components/suggestion-action'
import { marketSignTextClass } from '@/lib/market-colors'

const DECISION_COLOR: Record<string, string> = {
  buy: 'text-market-up',
  add: 'text-market-up',
  hold: 'text-amber-500',
  reduce: 'text-market-down',
  sell: 'text-market-down',
}

/** 各 section 配图标(决策/技术/情绪/新闻/基本面/辩论/风控),与 buildAnalysisSections 的 id 对齐 */
const SECTION_ICON: Record<string, LucideIcon> = {
  decision: Target,
  market: TrendingUp,
  social: MessageSquare,
  news: Newspaper,
  fundamentals: BarChart3,
  debate: Scale,
  risk: ShieldAlert,
}

/** 二级目录显示开关的 localStorage 键(记住用户选择) */
const TOC_SUB_KEY = 'panwatch_toc_show_sub'

function pctClass(v: number | null | undefined): string {
  return marketSignTextClass(v)
}

function fmtPct(v: number | null | undefined): string {
  if (v == null) return '-'
  return `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
}

/** 标题 → 锚点 slug(去掉 markdown 强调/井号/emoji,空白转连字符)。
 *  解析目录与渲染标题两侧用同一份逻辑,保证 id 一致、点击可跳。 */
function slugify(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[*_`#~]/g, '')
    .replace(/\s+/g, '-')
    .replace(/[^\w一-龥-]/g, '')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
}

/** 从 ReactMarkdown 标题节点的 children 里递归取纯文本(用于算锚点 id)。 */
function nodeText(children: ReactNode): string {
  if (typeof children === 'string') return children
  if (typeof children === 'number') return String(children)
  if (Array.isArray(children)) return children.map(nodeText).join('')
  if (children && typeof children === 'object' && 'props' in children) {
    return nodeText((children as { props?: { children?: ReactNode } }).props?.children)
  }
  return ''
}

/** 从一段 markdown 里抽出 2~4 级标题(用于二级目录)。 */
function parseHeadings(markdown: string): { text: string; slug: string }[] {
  const out: { text: string; slug: string }[] = []
  for (const raw of markdown.split('\n')) {
    const m = /^(#{2,4})\s+(.+?)\s*#*$/.exec(raw)
    if (!m) continue
    const text = m[2].replace(/[*_`]/g, '').trim()
    if (text) out.push({ text, slug: slugify(m[2]) })
  }
  return out
}

export default function AnalysisDetailPage() {
  const { t, i18n } = useTranslation('configuration')
  const { toast } = useToast()
  const analysisT = t as unknown as (key: string, options?: Record<string, unknown>) => string
  const { symbol = '', date = '' } = useParams()
  const [params] = useSearchParams()
  const market = params.get('market') || undefined
  const navigate = useNavigate()
  const [result, setResult] = useState<DeepAnalysisResult | null>(null)
  const [history, setHistory] = useState<HistoryComparisonResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [activeId, setActiveId] = useState('')
  const [tocOpen, setTocOpen] = useState(false)
  const [showSub, setShowSub] = useState(() => {
    try {
      return localStorage.getItem(TOC_SUB_KEY) !== '0'
    } catch {
      return true
    }
  })
  const [pdfBusy, setPdfBusy] = useState(false)
  const [shareOpen, setShareOpen] = useState(false)
  const [readingMode, setReadingMode] = useState<'map' | 'document'>('document')

  const handleExportPdf = async () => {
    if (pdfBusy) return
    setPdfBusy(true)
    try {
      await tradingAgentsApi.downloadAnalysisPdf(symbol, date, market || result?.stock_market)
    } catch (e) {
      toast(e instanceof Error ? e.message : analysisT('assistantPage.analysis.exportFailed'), 'error')
    } finally {
      setPdfBusy(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setResult(null)
    setHistory(null)
    tradingAgentsApi
      .getAnalysisByDate(symbol, date, market)
      .then(report => {
        if (cancelled) return
        setResult(report)
        const reportMarket = report?.stock_market || market
        if (report && reportMarket) {
          void tradingAgentsApi.getHistoryComparison(symbol, reportMarket, 90)
            .then(comparison => { if (!cancelled) setHistory(comparison) })
            .catch(() => {})
        }
      })
      .catch(() => {})
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [symbol, date, market])

  // 记住二级目录开关
  useEffect(() => {
    try {
      localStorage.setItem(TOC_SUB_KEY, showSub ? '1' : '0')
    } catch {
      /* ignore */
    }
  }, [showSub])

  const rawData = (result?.raw_data || {}) as Partial<DeepAnalysisResult['raw_data']>
  const sug = rawData.suggestion
  const view = suggestionPresentation(sug || {})
  const localizedAction = (action?: string, label?: string, state?: SuggestionStateInput) =>
    analysisT(`bizUi:${suggestionPresentation({ ...state, action, action_label: label }).labelKey}`)
  const decisionLabel = analysisT(`bizUi:${view.labelKey}`)
  const decisionColor = view.review ? 'text-orange-500' : DECISION_COLOR[view.action] || ''
  const sections = buildAnalysisSections(rawData, {
    english: (i18n.resolvedLanguage || i18n.language).toLowerCase().startsWith('en'),
  })
  const stats = history?.stats
  const items = history?.items || []

  // 完整目录:每个 section(一级) + 其 markdown 内 2~4 级标题(二级) + 历史决策对比
  const fullToc: { id: string; title: string; level: 0 | 1 }[] = []
  for (const s of sections) {
    fullToc.push({ id: `sec-${s.id}`, title: s.title, level: 0 })
    for (const h of parseHeadings(s.markdown)) {
      fullToc.push({ id: `h-${s.id}-${h.slug}`, title: h.text, level: 1 })
    }
  }
  fullToc.push({ id: 'sec-history', title: analysisT('assistantPage.analysis.history'), level: 0 })
  // 开关决定是否展示/联动二级目录
  const toc = showSub ? fullToc : fullToc.filter((t) => t.level === 0)

  // 滚动联动:正文滚动时自动高亮当前段(取视口内最靠上、避开顶部导航的标题)
  useEffect(() => {
    if (!result) return
    const els = toc
      .map((t) => document.getElementById(t.id))
      .filter((el): el is HTMLElement => !!el)
    if (!els.length) return
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)
        if (visible[0]) setActiveId(visible[0].target.id)
      },
      { rootMargin: '-100px 0px -55% 0px', threshold: 0 },
    )
    els.forEach((el) => observer.observe(el))
    return () => observer.disconnect()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result, toc.length, readingMode])

  if (loading) {
    return <div className="p-12 text-center text-muted-foreground">{analysisT('assistantPage.analysis.loading')}</div>
  }
  if (!result) {
    return (
      <div className="p-12 text-center text-muted-foreground space-y-3">
        <div>{analysisT('assistantPage.analysis.notFound', { symbol, date })}</div>
        <button onClick={() => navigate(-1)} className="text-primary hover:underline">
          {analysisT('assistantPage.analysis.back')}
        </button>
      </div>
    )
  }

  const scrollTo = (id: string) => {
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' })
  }

  // 当前所在段标题(移动端折叠条上显示,让用户知道读到哪了)
  const currentTitle = toc.find((t) => t.id === activeId)?.title || ''

  // markdown 标题渲染:挂上与目录一致的锚点 id + 顶部留白(避开吸顶导航)
  const headingComponents = (sectionId: string) => {
    const make = (Tag: 'h2' | 'h3' | 'h4') =>
      function Heading({ children }: { children?: ReactNode }) {
        const id = `h-${sectionId}-${slugify(nodeText(children))}`
        return (
          <Tag id={id} className="scroll-mt-24">
            {children}
          </Tag>
        )
      }
    return { h2: make('h2'), h3: make('h3'), h4: make('h4') }
  }

  // 目录头(标题 + 二级目录开关),桌面右栏 / 移动下拉共用
  const tocHeader = (
    <div className="flex items-center justify-between gap-2 mb-2 px-2">
      <span className="text-[11px] font-medium text-muted-foreground/70">{analysisT('assistantPage.analysis.toc')}</span>
      <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <span className="cursor-pointer select-none" onClick={() => setShowSub((v) => !v)}>
          {analysisT('assistantPage.analysis.subToc')}
        </span>
        <Switch checked={showSub} onCheckedChange={setShowSub} />
      </div>
    </div>
  )

  // 目录列表(桌面右栏 / 移动下拉共用);onAfter 用于移动端选完自动收起
  const tocNav = (onAfter?: () => void) => (
    <nav className="space-y-0.5 text-[13px]">
      {toc.map((t) => (
        <button
          key={t.id}
          onClick={() => {
            scrollTo(t.id)
            onAfter?.()
          }}
          className={`block w-full text-left py-1 rounded-md transition-colors truncate ${
            t.level === 1 ? 'pl-5 pr-2 text-[12px]' : 'px-2'
          } ${
            activeId === t.id
              ? 'bg-accent text-foreground font-medium'
              : 'text-muted-foreground hover:text-foreground hover:bg-accent/50'
          }`}
        >
          {t.title}
        </button>
      ))}
    </nav>
  )

  return (
    <div className="min-h-screen">
      <div className={`${readingMode === 'map' ? 'max-w-6xl' : 'max-w-5xl'} mx-auto px-4 pb-12 flex gap-8`}>
        {/* 左列:标题栏 + 正文(标题栏只占左列宽度,不压到右侧目录) */}
        <div className={`flex-1 min-w-0 ${readingMode === 'document' ? 'max-w-3xl' : ''}`}>
          {/* 顶部栏 */}
          <div className="border-b border-border/40 pb-3 mb-4 flex items-center gap-3">
            <button
              onClick={() => navigate(-1)}
              className="w-8 h-8 rounded-lg flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-accent transition-all shrink-0"
              aria-label={analysisT('assistantPage.analysis.back')}
            >
              <ArrowLeft className="w-4 h-4" />
            </button>
            <h1 className="text-base font-bold truncate min-w-0">{result.title || `${symbol} ${analysisT('assistantPage.analysis.depthAnalysis')}`}</h1>
            <span className="text-[12px] text-muted-foreground shrink-0">{date}</span>
            <button
              onClick={() => setShareOpen(true)}
              className="ml-auto shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border/50 text-[12.5px] text-muted-foreground hover:text-foreground hover:bg-accent transition-all"
              title={analysisT('assistantPage.analysis.shareTitle')}
            >
              <ImageDown className="w-3.5 h-3.5" />
              {analysisT('assistantPage.analysis.share')}
            </button>
            <button
              onClick={handleExportPdf}
              disabled={pdfBusy}
              className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border/50 text-[12.5px] text-muted-foreground hover:text-foreground hover:bg-accent transition-all disabled:opacity-50"
              title={analysisT('assistantPage.analysis.exportPdf')}
            >
              <FileDown className="w-3.5 h-3.5" />
              {pdfBusy ? analysisT('assistantPage.analysis.exporting') : analysisT('assistantPage.analysis.exportPdf')}
            </button>
          </div>

          {/* 正文 */}
          <article>
          <div className="mb-4"><AnalysisMetadata result={result} /></div>
          {/* 决策摘要(移动端在正文顶部;桌面端移到右侧目录区,见下方 aside) */}
          {sug && (
            <div className="lg:hidden rounded-xl bg-accent/30 p-4 mb-6 flex items-center gap-3 flex-wrap">
              <span className={`text-[24px] font-bold ${decisionColor}`}>
                {decisionLabel}
              </span>
              {view.review && <span className="text-[12px] text-orange-600">{analysisT('assistantPage.analysis.reviewHint')}</span>}
              <span className="text-[13px] text-muted-foreground">
                {analysisT('assistantPage.analysis.confidence')} {sug.confidence?.toFixed(1) ?? '-'} / 10
              </span>
            </div>
          )}

          <AnalysisReader result={result} onModeChange={setReadingMode} documentView={() => <>
          {/* 移动端目录:吸顶折叠条,显示当前段,展开下拉(覆盖式),选完/点外部收起(桌面隐藏) */}
          <div className="lg:hidden sticky top-16 z-30 mb-6">
            <div className="relative">
              <button
                onClick={() => setTocOpen((o) => !o)}
                className="w-full flex items-center gap-2 px-3.5 py-2.5 rounded-xl border border-border/50 bg-card/95 backdrop-blur text-[13px] font-medium shadow-sm"
              >
                <List className="w-4 h-4 shrink-0" />
                <span className="truncate">{currentTitle || analysisT('assistantPage.analysis.toc')}</span>
                <ChevronDown
                  className={`w-4 h-4 ml-auto shrink-0 transition-transform ${tocOpen ? 'rotate-180' : ''}`}
                />
              </button>
              {tocOpen && (
                <>
                  <div className="fixed inset-0 z-0" onClick={() => setTocOpen(false)} />
                  <div className="absolute left-0 right-0 top-full mt-1 z-10 rounded-xl border border-border/50 bg-card/95 backdrop-blur shadow-lg max-h-[60vh] overflow-y-auto scrollbar p-2">
                    {tocHeader}
                    {tocNav(() => setTocOpen(false))}
                  </div>
                </>
              )}
            </div>
          </div>

          {/* 各部分长文 */}
          {sections.map((s) => {
            const Icon = SECTION_ICON[s.id]
            return (
              <section key={s.id} id={`sec-${s.id}`} className="mb-12 scroll-mt-24">
                <h2 className="flex items-center gap-2 text-[18px] font-bold mb-4 pb-2 border-b border-border/40">
                  {Icon && <Icon className="w-[18px] h-[18px] text-primary/70 shrink-0" />}
                  {s.title}
                </h2>
                <div className="prose prose-base dark:prose-invert max-w-none leading-relaxed prose-headings:mt-6 prose-headings:mb-2 prose-h2:text-[16px] prose-h3:text-[15px] prose-h4:text-[14px] prose-h2:font-semibold prose-h3:font-semibold prose-p:my-3 prose-p:text-foreground/90 prose-li:my-1 prose-table:my-4 prose-th:px-3 prose-th:py-2 prose-td:px-3 prose-td:py-2 prose-strong:text-foreground">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={headingComponents(s.id)}>
                    {s.markdown}
                  </ReactMarkdown>
                </div>
              </section>
            )
          })}
          </>} />

          {/* 历史决策对比 */}
          <section id="sec-history" className="mb-10 scroll-mt-24">
            <h2 className="flex items-center gap-2 text-[18px] font-bold mb-4 pb-2 border-b border-border/40">
              <History className="w-[18px] h-[18px] text-primary/70 shrink-0" />
              {analysisT('assistantPage.analysis.historyVsActual')}
            </h2>
            {stats && (
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4 text-[13px]">
                <div className="rounded-lg bg-accent/30 p-3">
                  <div className="text-[11px] text-muted-foreground mb-1">{analysisT('assistantPage.analysis.hitRate')}</div>
                  <div className="font-bold">{stats.overall_hit_rate != null ? `${(stats.overall_hit_rate * 100).toFixed(0)}%` : '-'}</div>
                </div>
                <div className="rounded-lg bg-accent/30 p-3">
                  <div className="text-[11px] text-muted-foreground mb-1">{analysisT('assistantPage.analysis.buyHit')}</div>
                  <div className="font-bold">{stats.buy_hit_rate != null ? `${(stats.buy_hit_rate * 100).toFixed(0)}%` : '-'}</div>
                </div>
                <div className="rounded-lg bg-accent/30 p-3">
                  <div className="text-[11px] text-muted-foreground mb-1">{analysisT('assistantPage.analysis.sellHit')}</div>
                  <div className="font-bold">{stats.sell_hit_rate != null ? `${(stats.sell_hit_rate * 100).toFixed(0)}%` : '-'}</div>
                </div>
                <div className="rounded-lg bg-accent/30 p-3">
                  <div className="text-[11px] text-muted-foreground mb-1">{analysisT('assistantPage.analysis.avg20d')}</div>
                  <div className={`font-bold ${pctClass(stats.avg_return_20d_pct)}`}>{fmtPct(stats.avg_return_20d_pct)}</div>
                </div>
              </div>
            )}
            {items.length > 0 ? (
              <div className="overflow-x-auto scrollbar">
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="border-b border-border text-muted-foreground text-[12px]">
                      <th className="text-left py-2 pr-3">{analysisT('assistantPage.analysis.date')}</th>
                      <th className="text-left py-2 px-2">{analysisT('assistantPage.analysis.decision')}</th>
                      <th className="text-right py-2 px-2">{analysisT('assistantPage.analysis.analysisPrice')}</th>
                      <th className="text-right py-2 px-2">1D</th>
                      <th className="text-right py-2 px-2">5D</th>
                      <th className="text-right py-2 px-2">20D</th>
                      <th className="text-right py-2 pl-2">{analysisT('assistantPage.analysis.hit')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((it, i) => (
                      <tr key={i} className="border-b border-border/50">
                        <td className="py-2 pr-3">{it.analysis_date}</td>
                        <td className="py-2 px-2">{localizedAction(it.action, it.action_label, it)}{it.confidence != null ? ` (${it.confidence.toFixed(1)})` : ''}</td>
                        <td className="text-right py-2 px-2">{it.price_at_analysis ?? '-'}</td>
                        <td className={`text-right py-2 px-2 ${pctClass(it.return_1d_pct)}`}>{fmtPct(it.return_1d_pct)}</td>
                        <td className={`text-right py-2 px-2 ${pctClass(it.return_5d_pct)}`}>{fmtPct(it.return_5d_pct)}</td>
                        <td className={`text-right py-2 px-2 ${pctClass(it.return_20d_pct)}`}>{fmtPct(it.return_20d_pct)}</td>
                        <td className="text-right py-2 pl-2">{it.hit_20d == null ? '-' : it.hit_20d ? '✓' : '✗'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="text-[13px] text-muted-foreground py-4">{analysisT('assistantPage.analysis.noHistory')}</div>
            )}
          </section>

          {/* 免责 */}
          <div className="text-[11px] text-muted-foreground/70 italic border-t border-border/30 pt-4">
            {analysisT('assistantPage.analysis.disclaimer')}
          </div>
          </article>
        </div>

        {/* 右列:最终决策 + 目录合并到同一张卡片(与标题同高起始,不被标题压住;主题 token 适配日/夜) */}
        <aside className={`${readingMode === 'map' ? 'hidden' : 'hidden lg:block'} w-52 shrink-0`}>
          <div className="sticky top-24 rounded-xl border border-border bg-card overflow-hidden">
            {/* 最终决策摘要 */}
            {sug && (
              <div className="p-3.5 border-b border-border">
                <div className="flex items-baseline justify-between gap-2">
                  <span className={`text-[22px] font-bold leading-none ${decisionColor}`}>
                    {decisionLabel}
                  </span>
                </div>
                {view.review && (
                  <p className="mt-2 text-[11px] leading-4 text-orange-600">
                    {analysisT('assistantPage.analysis.unsafe')}
                  </p>
                )}
                {sug.confidence != null && (
                  <div className="mt-2.5">
                    <div className="flex items-center justify-between text-[11px] text-muted-foreground mb-1">
                      <span>{analysisT('assistantPage.analysis.confidence')}</span>
                      <span className="font-medium text-foreground">{sug.confidence.toFixed(1)} / 10</span>
                    </div>
                    <div className="h-1.5 rounded-full bg-muted overflow-hidden">
                      <div
                        className={`h-full rounded-full ${
                          sug.action === 'buy'
                            ? 'bg-market-up'
                            : sug.action === 'sell'
                              ? 'bg-market-down'
                              : 'bg-amber-500'
                        }`}
                        style={{ width: `${Math.max(0, Math.min(100, sug.confidence * 10))}%` }}
                      />
                    </div>
                  </div>
                )}
              </div>
            )}
            {/* 目录 */}
            <div className="p-2">
              {tocHeader}
              <div className="max-h-[calc(100vh-19rem)] overflow-y-auto scrollbar">{tocNav()}</div>
            </div>
          </div>
        </aside>
      </div>

      {/* 分享卡片(导出 PNG) */}
      <ShareCardModal
        open={shareOpen}
        onClose={() => setShareOpen(false)}
        result={result}
        symbol={symbol}
        date={date}
      />
    </div>
  )
}
