import type { ReactNode } from 'react'

import { useSystemStatusPolling } from '../hooks/useSystemStatusPolling'
import { BackendHealthContext } from './backendHealthContext'
import { appConfig } from './config'

export function BackendHealthProvider({ children }: { children: ReactNode }) {
  const value = useSystemStatusPolling(appConfig.healthPollIntervalMs)
  return <BackendHealthContext value={value}>{children}</BackendHealthContext>
}
