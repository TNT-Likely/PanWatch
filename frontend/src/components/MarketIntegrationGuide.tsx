import { BookOpen, Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@panwatch/base-ui/components/ui/dialog'

const definitionPath = 'src/platform/markets/definitions/<id>/market.yaml'
const testCommand = 'python -m pytest -q tests/markets/test_market_registry.py'
const templateUrl = `${import.meta.env.BASE_URL}guides/market.example.yaml`

export function MarketIntegrationGuide() {
  const { t } = useTranslation('configuration')

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" size="sm">
          <BookOpen className="size-3.5" aria-hidden="true" />
          {t('marketIntegration.open')}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader className="pr-8">
          <DialogTitle>{t('marketIntegration.title')}</DialogTitle>
          <DialogDescription>{t('marketIntegration.description')}</DialogDescription>
        </DialogHeader>
        <ol className="list-decimal space-y-4 pl-5 text-sm">
          <li>
            <p className="font-medium">{t('marketIntegration.define')}</p>
            <p className="mt-1 text-muted-foreground">{t('marketIntegration.defineHint')}</p>
            <code className="mt-2 block break-all rounded-md bg-muted px-2 py-1.5 text-xs">{definitionPath}</code>
          </li>
          <li>
            <p className="font-medium">{t('marketIntegration.verify')}</p>
            <p className="mt-1 text-muted-foreground">{t('marketIntegration.verifyHint')}</p>
            <code className="mt-2 block break-words rounded-md bg-muted px-2 py-1.5 text-xs">{testCommand}</code>
          </li>
          <li>
            <p className="font-medium">{t('marketIntegration.enable')}</p>
            <p className="mt-1 text-muted-foreground">{t('marketIntegration.enableHint')}</p>
          </li>
        </ol>
        <div className="mt-5 border-t border-border pt-4">
          <Button asChild variant="outline" size="sm">
            <a href={templateUrl} download="market.example.yaml">
              <Download className="size-3.5" aria-hidden="true" />
              {t('marketIntegration.download')}
            </a>
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
