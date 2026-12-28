import type { ImportSource } from '@panwatch/api'

export const IMPORT_SOURCES = [
  { id: 'tradingview', name: 'TradingView', extension: '.txt' },
  { id: 'ghostfolio', name: 'Ghostfolio', extension: '.json' },
  { id: 'ibkr', name: 'IBKR', extension: '.csv' },
  { id: 'futu', name: 'Futu', extension: '.json' },
] as const satisfies ReadonlyArray<{ id: ImportSource; name: string; extension: string }>
