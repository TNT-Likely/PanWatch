import ShareCardDialog, { redactShareText, useSharePrivacy } from './ShareCardDialog'
import { useTranslation } from 'react-i18next'
import { useMarketColors } from '@/hooks/use-market-colors'
import type { MarketColorPalette } from '@/lib/market-colors'

/** digest 单条:与 Dashboard 的 feed(CurateCandidate & { why }）同构。 */
export interface DigestItem {
  type: string // alert | holding | watch | risk | opportunity
  name?: string
  symbol?: string
  why: string
  change_pct?: number | null
}

interface DigestShareCardProps {
  open: boolean
  onClose: () => void
  date: string
  items: DigestItem[]
}

function moveColor(palette: MarketColorPalette, v?: number | null): string {
  if (v == null || !isFinite(v)) return '#94a3b8'
  if (v > 0) return palette.up.text
  if (v < 0) return palette.down.text
  return '#94a3b8'
}
function pct(v?: number | null): string {
  if (v == null || !isFinite(v)) return ''
  return `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
}

/** 各类型的徽标:文字 + 配色(emoji 作图标,纯文本可被 PNG 正确渲染,无外部图片)。 */
const TYPE_BADGE: Record<string, { key: string; icon: string; color: string; bg: string }> = {
  alert: { key: 'alert', icon: '🔔', color: '#e11d48', bg: '#fff1f2' },
  holding: { key: 'holding', icon: '📊', color: '#059669', bg: '#ecfdf5' },
  watch: { key: 'watch', icon: '👀', color: '#475569', bg: '#f1f5f9' },
  risk: { key: 'risk', icon: '⚠️', color: '#d97706', bg: '#fffbeb' },
  opportunity: { key: 'opportunity', icon: '✨', color: '#6366f1', bg: '#eef2ff' },
}
const FALLBACK_BADGE = { key: 'other', icon: '•', color: '#475569', bg: '#f1f5f9' }

/**
 * 每日 digest 卡:今日盯盘要点(持仓异动 / 机会 / 风险 / 提醒)。保持可扫读。
 */
function DigestCardBody({ date, items }: { date: string; items: DigestItem[] }) {
  const { t } = useTranslation('configuration')
  const { palette } = useMarketColors()
  const { privacyMode, hideTickers } = useSharePrivacy()
  const shareT = t as unknown as (key: string, options?: Record<string, unknown>) => string
  const tr = (key: string, options?: Record<string, unknown>) => shareT(`p5.share.digest.${key}`, options)
  const list = (items || []).slice(0, 8)

  return (
    <>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 12 }}>
        <div style={{ fontSize: 22, fontWeight: 800, lineHeight: 1.2, color: '#0f172a' }}>{tr('title')}</div>
        <div style={{ fontSize: 14, color: '#94a3b8', fontWeight: 500, flexShrink: 0 }}>{date}</div>
      </div>
      <div style={{ marginTop: 6, fontSize: 13, color: '#64748b' }}>
        {tr('subtitle')}
      </div>

      {/* 要点列表 */}
      <div style={{ marginTop: 16, display: 'flex', flexDirection: 'column', gap: 10 }}>
        {list.length === 0 ? (
          <div
            style={{
              background: '#ecfdf5',
              border: '1px solid #a7f3d0',
              borderRadius: 10,
              padding: '14px 16px',
              fontSize: 14,
              color: '#065f46',
            }}
          >
            {tr('noEvents')}
          </div>
        ) : (
          list.map((it, i) => {
            const badge = TYPE_BADGE[it.type] || FALLBACK_BADGE
            const change = pct(it.change_pct)
            const displayName = it.name
              ? (hideTickers ? `${tr(`badges.${badge.key}`)} #${i + 1}` : it.name)
              : undefined
            const displayWhy = privacyMode ? redactShareText(it.why) : it.why
            return (
              <div
                key={i}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 12,
                  background: '#ffffff',
                  border: '1px solid #e2e8f0',
                  borderRadius: 12,
                  padding: '11px 14px',
                }}
              >
                <span
                  style={{
                    flexShrink: 0,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    background: badge.bg,
                    color: badge.color,
                    borderRadius: 8,
                    padding: '4px 9px',
                    fontSize: 12,
                    fontWeight: 700,
                  }}
                >
                  <span style={{ fontSize: 13 }}>{badge.icon}</span>
                  {tr(`badges.${badge.key}`)}
                </span>
                <div style={{ minWidth: 0, flex: 1 }}>
                  {displayName && (
                    <div
                      style={{
                        fontSize: 14,
                        fontWeight: 700,
                        color: '#0f172a',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {displayName}
                    </div>
                  )}
                  <div
                    style={{
                      fontSize: 12.5,
                      color: '#64748b',
                      lineHeight: 1.5,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {displayWhy}
                  </div>
                </div>
                {change && (
                  <span
                    style={{
                      flexShrink: 0,
                      fontSize: 14,
                      fontWeight: 800,
                      color: moveColor(palette, it.change_pct),
                      fontVariantNumeric: 'tabular-nums',
                    }}
                  >
                    {change}
                  </span>
                )}
              </div>
            )
          })
        )}
      </div>
    </>
  )
}

export default function DigestShareCard({ open, onClose, date, items }: DigestShareCardProps) {
  const { t } = useTranslation('configuration')
  const shareT = t as unknown as (key: string, options?: Record<string, unknown>) => string
  return (
    <ShareCardDialog open={open} onClose={onClose} filename={shareT('p5.share.digest.filename', { date })} showHideTickersToggle>
      <DigestCardBody date={date} items={items} />
    </ShareCardDialog>
  )
}
