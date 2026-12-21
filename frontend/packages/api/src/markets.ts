import { fetchAPI } from './client'

export interface MarketEntry {
  id: string
  names: Record<string, string>
  currency: string
  timezone?: string
  asset_types?: string[]
  examples?: string[]
  features?: Record<string, { state: string; reason?: string }>
}

export interface MarketVersion {
  revision: string
  catalog_version: string
}

export interface MarketCatalog extends MarketVersion {
  base_currency: string
  markets: MarketEntry[]
  disabled_ids?: string[]
}

export interface MarketSelection extends MarketVersion {
  enabled_ids: string[]
  base_currency: string
}

export interface MarketSettings extends MarketSelection {
  state: 'ready' | 'repair_required'
  base_currency_options: string[]
  markets: (MarketEntry & { position_count: number; enabled_alert_count: number; paper_position_count?: number })[]
  unavailable_ids: string[]
}

export const marketsApi = {
  catalog: (signal?: AbortSignal) => fetchAPI<MarketCatalog>('/markets', { signal }),
  settings: (signal?: AbortSignal) => fetchAPI<MarketSettings>('/markets/settings', { signal }),
  save: (value: MarketSelection, signal?: AbortSignal) =>
    fetchAPI<MarketSettings>('/markets/settings', { method: 'PUT', body: JSON.stringify(value), signal }),
}
