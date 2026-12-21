import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastProvider } from '@panwatch/base-ui/components/ui/toast'
import { MarketColorProvider } from '@/hooks/use-market-colors'
import '@/i18n'
import DiagnosticsShareCard from '@/components/DiagnosticsShareCard'
import DigestShareCard from '@/components/DigestShareCard'
import { redactShareText } from '@/components/ShareCardDialog'

vi.mock('html-to-image', () => ({
  toPng: vi.fn().mockResolvedValue('data:image/png;base64,AAAA'),
  toBlob: vi.fn().mockResolvedValue(new Blob(['png'], { type: 'image/png' })),
}))

afterEach(cleanup)

describe('Share card privacy mode', () => {
  it('redacts absolute amounts and share counts while preserving percentages and ratios', () => {
    const input = '持仓 1000股 市值 ¥156,000（$21,500），当日涨幅 +3.42%，仓位占比 35%，AI 评分 8.5/10'
    const out = redactShareText(input)
    expect(out).not.toContain('1000股')
    expect(out).not.toContain('156,000')
    expect(out).not.toContain('$21,500')
    expect(out).toContain('+3.42%')
    expect(out).toContain('35%')
    expect(out).toContain('8.5/10')
  })

  it('redacts signed base-currency amounts in ISO suffix notation', () => {
    expect(redactShareText('−1,250.00 HKD, -26.67 USD, +500 CNY, 3.2%'))
      .toBe('−***, ***, ***, 3.2%')
  })

  it('masks exact position count in DiagnosticsShareCard by default and reveals when toggled off', async () => {
    const user = userEvent.setup()
    render(
      <MarketColorProvider>
        <ToastProvider>
          <DiagnosticsShareCard
            open
            onClose={vi.fn()}
            diag={{
              position_count: 7,
              total_market_value: 250000,
              hhi: 0.31,
              max_weight: 0.35,
              by_market: { CN: 150000, US: 100000 },
              by_strategy: {},
              total_unrealized_pnl: 12000,
              alerts: [],
            }}
          />
        </ToastProvider>
      </MarketColorProvider>,
    )

    expect(screen.getByText('••')).toBeTruthy()
    expect(screen.getByText(/已脱敏|Privacy/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /复制图片|Copy image/i })).toBeTruthy()

    await user.click(screen.getByRole('switch', { name: /脱敏模式|Privacy mode/i }))
    expect(screen.getByText('7')).toBeTruthy()
  })

  it('redacts amounts and optionally masks stock names in DigestShareCard', async () => {
    const user = userEvent.setup()
    render(
      <MarketColorProvider>
        <ToastProvider>
          <DigestShareCard
            open
            onClose={vi.fn()}
            date="2026-12-15"
            items={[
              { type: 'holding', name: '贵州茅台', symbol: '600519', why: '持仓 200股 浮盈 ¥12,500（+4.2%）', change_pct: 4.2 },
            ]}
          />
        </ToastProvider>
      </MarketColorProvider>,
    )

    expect(screen.getByText('贵州茅台')).toBeTruthy()
    expect(screen.queryByText(/12,500/)).toBeNull()
    expect(screen.getByText(/\+4\.2%/)).toBeTruthy()

    await user.click(screen.getByRole('switch', { name: /隐藏标的|Mask symbols/i }))
    expect(screen.queryByText('贵州茅台')).toBeNull()
    expect(screen.getByText(/#1/)).toBeTruthy()
  })
})
