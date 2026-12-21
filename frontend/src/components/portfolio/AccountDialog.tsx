import { useTranslation } from 'react-i18next'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Label } from '@panwatch/base-ui/components/ui/label'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@panwatch/base-ui/components/ui/dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import type { AccountForm } from './types'

interface Props { open: boolean; onOpenChange: (open: boolean) => void; editing: boolean; value: AccountForm; onChange: (value: AccountForm) => void; onSubmit: () => void; onCorrectCurrency?: (currency: string) => void }
export function AccountDialog({ open, onOpenChange, editing, value, onChange, onSubmit, onCorrectCurrency }: Props) {
  const { t: stockT } = useTranslation('configuration')
  const currencies = ['CNY', 'HKD', 'USD']
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editing ? stockT('stocksPage.messages.editAccount') : stockT('stocksPage.messages.addAccountTitle')}</DialogTitle>
          <DialogDescription>{stockT('stocksPage.messages.accountInfo')}</DialogDescription>
        </DialogHeader>
        <div className="space-y-4 mt-2">
          <div>
            <Label>{stockT('stocksPage.messages.accountName')}</Label>
            <Input
              value={value.name}
              onChange={e => onChange({ ...value, name: e.target.value })}
              placeholder={stockT('stocksPage.messages.accountName')}
            />
          </div>
          <div>
            <Label htmlFor="account-available-funds">{stockT('stocksPage.messages.availableFunds')}{editing && value.cash_currency ? ` · ${value.cash_currency}` : ''}</Label>
            <Input
              id="account-available-funds"
              value={value.available_funds}
              onChange={e => onChange({ ...value, available_funds: e.target.value })}
              placeholder="0"
              className="font-mono"
              inputMode="decimal"
            />
          </div>
          {value.cash_currency && (!editing || onCorrectCurrency) && (
            <Select value={value.cash_currency} onValueChange={currency => editing ? onCorrectCurrency?.(currency) : onChange({ ...value, cash_currency: currency })}>
              <SelectTrigger aria-label={stockT(editing ? 'marketPreferences.correctCurrency' : 'marketPreferences.cashCurrency')}><SelectValue /></SelectTrigger>
              <SelectContent>{currencies.map(currency => <SelectItem key={currency} value={currency}>{currency}</SelectItem>)}</SelectContent>
            </Select>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="ghost" onClick={() => onOpenChange(false)}>{stockT('stocksPage.messages.cancel')}</Button>
            <Button onClick={onSubmit} disabled={!value.name}>
              {editing ? stockT('stocksPage.messages.save') : stockT('stocksPage.messages.create')}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
