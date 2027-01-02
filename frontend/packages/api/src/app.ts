import { fetchAPI, type ApiRequestOptions } from './client'

export interface VersionInfo {
  version: string
}

export const appApi = {
  version: (options?: ApiRequestOptions) => fetchAPI<VersionInfo>('/version', options),
}
