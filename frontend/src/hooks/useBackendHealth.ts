import { useContext } from 'react'

import { BackendHealthContext } from '../app/backendHealthContext'
import type { SystemStatusState } from './useSystemStatusPolling'

export function useBackendHealth(): SystemStatusState {
  const value = useContext(BackendHealthContext)
  if (!value) {
    throw new Error('useBackendHealth must be used inside <BackendHealthProvider>.')
  }
  return value
}
