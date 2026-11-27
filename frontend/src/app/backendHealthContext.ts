import { createContext } from 'react'

import type { SystemStatusState } from '../hooks/useSystemStatusPolling'

/** One shared health poller for the whole app (see BackendHealthProvider). */
export const BackendHealthContext = createContext<SystemStatusState | null>(null)
