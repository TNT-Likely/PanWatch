import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { createContext, useContext, useRef, useState, type ReactNode } from 'react'
import { toBlob } from 'html-to-image'
import { downloadBlob } from '@panwatch/api/download'
import { Copy, EyeOff, ImageDown, Loader2, ShieldCheck } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '@panwatch/base-ui/components/ui/dialog'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { useTranslation } from 'react-i18next'

export interface SharePrivacyState {
  privacyMode: boolean
  hideTickers: boolean
}

const SharePrivacyContext = createContext<SharePrivacyState>({
  privacyMode: true,
  hideTickers: false,
})

export function useSharePrivacy(): SharePrivacyState {
  return useContext(SharePrivacyContext)
}

/**
 * 脱敏文本中的绝对金额、货币数值与具体股数，同时保留百分比、评分和比率。
 */
export function redactShareText(text: string): string {
  if (!text) return text
  return text
    .replace(/(?:HK\$|US\$|CNY|RMB|USD|HKD|[¥￥$])\s?[+-]?\d[\d,]*(?:\.\d+)?(?:\s?[万亿KkMm])?/g, '***')
    .replace(/[+-]?\d[\d,]*(?:\.\d+)?\s*(?:CNY|RMB|USD|HKD)\b/gi, '***')
    .replace(/\b\d[\d,]*(?:\.\d+)?\s?(?:万元|亿元|元|美元|港币|股|手|shares?)\b/gi, '***')
    .replace(/\d[\d,]*(?:\.\d+)?\s?(?:万元|亿元|元|美元|港币|股|手)/g, '***')
}

interface ShareCardDialogProps {
  open: boolean
  onClose: () => void
  /** 导出 PNG 文件名(不含扩展名)。 */
  filename: string
  /** 卡片固定宽度,默认 640。 */
  width?: number
  /** 默认开启脱敏模式(安全晒单)。 */
  defaultPrivacy?: boolean
  /** 是否显示「隐藏标的」附加开关(适用于包含个股名称的卡片)。 */
  showHideTickersToggle?: boolean
  /** 卡片正脸内容,由各业务卡传入。颜色须显式内联,勿依赖主题 CSS 变量。 */
  children: ReactNode
}

/**
 * 分享卡通用外壳:统一的 Dialog + 脱敏开关 + 固定宽度卡片容器 + 品牌页脚 + 复制/下载按钮。
 */
export default function ShareCardDialog({
  open,
  onClose,
  filename,
  width = 640,
  defaultPrivacy = true,
  showHideTickersToggle = false,
  children,
}: ShareCardDialogProps) {
  const { t } = useTranslation('configuration')
  const { toast } = useToast()
  const shareT = t as unknown as (key: string, options?: Record<string, unknown>) => string
  const tr = (key: string, options?: Record<string, unknown>) => shareT(`p5.share.${key}`, options)
  const cardRef = useRef<HTMLDivElement>(null)
  const [busy, setBusy] = useState(false)
  const [copying, setCopying] = useState(false)
  const [privacyMode, setPrivacyMode] = useState(defaultPrivacy)
  const [hideTickers, setHideTickers] = useState(false)

  const handleDownload = async () => {
    if (busy || !cardRef.current) return
    setBusy(true)
    try {
      const blob = await toBlob(cardRef.current, { pixelRatio: 2, cacheBust: true })
      if (!blob) throw new Error(tr('imageFailedRetry'))
      downloadBlob(blob, `${filename}${privacyMode ? '-privacy' : ''}.png`)
    } catch (e) {
      toast(e instanceof Error ? tr('imageFailed', { message: e.message }) : tr('imageFailedRetry'), 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleCopyImage = async () => {
    if (copying || busy || !cardRef.current) return
    if (typeof navigator === 'undefined' || !navigator.clipboard?.write || typeof ClipboardItem === 'undefined') {
      toast(tr('copyUnsupported'), 'error')
      return
    }
    setCopying(true)
    try {
      const blob = await toBlob(cardRef.current, { pixelRatio: 2, cacheBust: true })
      if (!blob) throw new Error(tr('imageFailedRetry'))
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
      toast(tr('copiedImage'), 'success')
    } catch (e) {
      toast(e instanceof Error ? tr('imageFailed', { message: e.message }) : tr('imageFailedRetry'), 'error')
    } finally {
      setCopying(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{tr('title')}</DialogTitle>
          <DialogDescription>{tr('description')}</DialogDescription>
        </DialogHeader>

        {/* 脱敏控制栏 */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/60 bg-accent/25 px-3.5 py-2">
          <div className="flex flex-wrap items-center gap-4">
            <label htmlFor="share-privacy-switch" className="flex items-center gap-2 text-xs font-medium text-foreground cursor-pointer">
              <Switch id="share-privacy-switch" checked={privacyMode} onCheckedChange={setPrivacyMode} aria-label={tr('privacyMode')} />
              <ShieldCheck className="w-3.5 h-3.5 text-primary shrink-0" />
              <span>{tr('privacyMode')}</span>
            </label>
            {showHideTickersToggle && (
              <label htmlFor="share-mask-tickers-switch" className="flex items-center gap-2 text-xs font-medium text-foreground cursor-pointer">
                <Switch id="share-mask-tickers-switch" checked={hideTickers} onCheckedChange={setHideTickers} aria-label={tr('hideTickers')} />
                <EyeOff className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
                <span>{tr('hideTickers')}</span>
              </label>
            )}
          </div>
          <span className="text-[11px] text-muted-foreground">{tr('privacyHint')}</span>
        </div>

        {/* 预览区:外层用主题背景,内层卡片自带显式配色 */}
        <SharePrivacyContext.Provider value={{ privacyMode, hideTickers }}>
          <div className="flex justify-center overflow-x-auto rounded-xl bg-accent/30 p-4 scrollbar">
            {/* 导出卡片:固定宽度,所有颜色显式内联,不依赖主题 CSS 变量 */}
            <div
              ref={cardRef}
              style={{
                width,
                boxSizing: 'border-box',
                background: 'linear-gradient(180deg, #ffffff 0%, #f8fafc 100%)',
                borderRadius: 24,
                padding: '32px 36px',
                border: '1px solid #e2e8f0',
                fontFamily:
                  '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif',
                color: '#0f172a',
              }}
            >
              {/* 业务卡正脸 */}
              {children}

              {/* 分割线 */}
              <div style={{ height: 1, background: '#e2e8f0', margin: '24px 0 16px' }} />

              {/* 页脚:免责 + 精简 GitHub 水印 + 脱敏标记 */}
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
                <div style={{ fontSize: 12, color: '#94a3b8', lineHeight: 1.6 }}>
                  {tr('disclaimer')}
                </div>
                {privacyMode && (
                  <span
                    style={{
                      flexShrink: 0,
                      fontSize: 11,
                      fontWeight: 600,
                      color: '#047857',
                      background: '#ecfdf5',
                      border: '1px solid #a7f3d0',
                      borderRadius: 999,
                      padding: '2px 9px',
                    }}
                  >
                    {tr('privacyBadge')}
                  </span>
                )}
              </div>
              <div
                style={{
                  marginTop: 8,
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  fontSize: 13.5,
                  fontWeight: 700,
                  color: '#0f172a',
                }}
              >
                <span
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    width: 22,
                    height: 22,
                    borderRadius: 6,
                    background: '#0f172a',
                    color: '#ffffff',
                    fontSize: 13,
                    fontWeight: 900,
                    flexShrink: 0,
                  }}
                >
                  P
                </span>
                <span>PanWatch</span>
                <span style={{ color: '#cbd5e1', fontWeight: 400 }}>·</span>
                <span style={{ color: '#64748b', fontWeight: 500, fontSize: 12.5 }}>
                  github.com/TNT-Likely/PanWatch
                </span>
              </div>
            </div>
          </div>
        </SharePrivacyContext.Provider>

        {/* 操作区 */}
        <div className="mt-4 flex flex-wrap items-center justify-end gap-2.5">
          <Button variant="outline" size="sm" className="h-9" onClick={onClose} disabled={busy || copying}>
            {tr('close')}
          </Button>
          <Button variant="secondary" size="sm" className="h-9" onClick={() => void handleCopyImage()} disabled={busy || copying}>
            {copying ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Copy className="w-3.5 h-3.5" />}
            {copying ? tr('generating') : tr('copyImage')}
          </Button>
          <Button size="sm" className="h-9" onClick={() => void handleDownload()} disabled={busy || copying}>
            {busy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <ImageDown className="w-3.5 h-3.5" />
            )}
            {busy ? tr('generating') : tr('download')}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
