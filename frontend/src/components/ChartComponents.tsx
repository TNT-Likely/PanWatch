import { useEffect, useState } from 'react'
import { CheckCircle2, Download, LineChart } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { fetchPanWatch } from '@panwatch/api/desktop'
import { Button } from '@panwatch/base-ui/components/ui/button'

type ChartStatus = {
  state: 'missing' | 'checking' | 'downloading' | 'verifying' | 'ready' | 'failed'
  total: number
  received: number
}

export function ChartComponents() {
  const { t } = useTranslation('common')
  const [request, setRequest] = useState({ install: false })
  const [status, setStatus] = useState<ChartStatus>()
  const [unavailable, setUnavailable] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    async function refresh(install: boolean) {
      try {
        const response = await fetchPanWatch('/_desktop/chart-runtime', {
          method: install ? 'POST' : 'GET', signal: controller.signal,
        })
        if (!response.ok) throw new Error()
        const result: ChartStatus = await response.json()
        if (controller.signal.aborted) return
        setStatus(result)
        if (['checking', 'downloading', 'verifying'].includes(result.state)) {
          timer = window.setTimeout(() => void refresh(false), 600)
        }
      } catch {
        if (!controller.signal.aborted) setUnavailable(true)
      }
    }
    void refresh(request.install)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [request])

  const state = unavailable ? 'unavailable' : status?.state ?? 'checking'
  const percent = status?.total ? Math.floor(100 * status.received / status.total) : 0
  const size = Math.round((status?.total ?? 0) / 1024 ** 2)
  return (
    <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-border pt-4">
      <LineChart className="h-5 w-5 shrink-0 text-primary" aria-hidden />
      <div className="min-w-0 flex-[1_1_14rem]">
        <h4 className="text-sm font-medium">{t('desktop.chart.title')}</h4>
        <p role="status" className="mt-1 text-xs text-muted-foreground">
          {t(`desktop.chart.${state}`, { size, percent })}
        </p>
        {state === 'downloading' && (
          <progress className="mt-2 block h-1.5 w-full overflow-hidden rounded-full bg-muted accent-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary" aria-label={t('desktop.chart.title')} max={100} value={percent} />
        )}
      </div>
      {state === 'ready' && <CheckCircle2 className="h-5 w-5 text-success" aria-hidden />}
      {(state === 'missing' || state === 'failed' || state === 'unavailable') && (
        <Button type="button" size="sm" variant="outline" onClick={() => {
          setStatus(undefined)
          setUnavailable(false)
          setRequest({ install: state !== 'unavailable' })
        }}>
          <Download className="h-3.5 w-3.5" aria-hidden />
          {state === 'missing' ? t('desktop.chart.download') : t('actions.retry')}
        </Button>
      )}
    </div>
  )
}
