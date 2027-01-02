import { getDesktopRuntime } from '@panwatch/api/desktop'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { useTranslation } from 'react-i18next'
import { ChartComponents } from './ChartComponents'

export function DesktopWorkspaceLabel({ className }: { className?: string }) {
  const { t } = useTranslation('common')
  const workspace = getDesktopRuntime()
  if (!workspace) return null
  const label = workspace.mode === 'local'
    ? t('desktop.local')
    : t('desktop.remote', { host: new URL(workspace.serviceOrigin).host })
  return <span className={className} title={label}>{label}</span>
}

export function DesktopWorkspaceDetails({ version }: { version: string }) {
  const { t } = useTranslation('common')
  const workspace = getDesktopRuntime()
  if (!workspace) return null
  const serviceVersion = version || workspace.serviceVersion
  return (
    <section id="sec-desktop" className="card p-4 lg:col-span-12 md:p-6">
      <h3 className="text-sm font-semibold">{t('desktop.workspace')}</h3>
      <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-sm">
        <DesktopWorkspaceLabel className="font-medium" />
        <span className="text-muted-foreground">{t('desktop.appVersion', { version: workspace.appVersion })}</span>
        {serviceVersion && <span className="text-muted-foreground">{t('desktop.serviceVersion', { version: serviceVersion })}</span>}
      </p>
      {workspace.mode === 'remote' && <p className="mt-1 break-all text-xs text-muted-foreground">{workspace.serviceOrigin}</p>}
      <p className="mt-2 text-xs text-muted-foreground">{t('desktop.switchWorkspace')}</p>
      {workspace.mode === 'local' && <ChartComponents />}
    </section>
  )
}

export function DesktopConnectionNotice({ retry }: { retry: () => void }) {
  const { t } = useTranslation('common')
  const workspace = getDesktopRuntime()
  if (workspace?.mode !== 'remote') return null
  return (
    <div role="status" className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-sm text-muted-foreground">
      <span className="min-w-0 flex-1 break-words">{t('desktop.disconnected', { host: new URL(workspace.serviceOrigin).host })}</span>
      <Button type="button" variant="secondary" size="sm" onClick={retry}>{t('actions.retry')}</Button>
    </div>
  )
}
