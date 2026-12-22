import { createContext, useMemo, useState } from 'react'
import type { ReactNode } from 'react'

type AgentPanelContextValue = {
  isOpen: boolean
  open: () => void
  close: () => void
  toggle: () => void
}

export const AgentPanelContext = createContext<AgentPanelContextValue | null>(null)

export function AgentPanelProvider({ children }: { children: ReactNode }) {
  const [isOpen, setIsOpen] = useState(false)

  const value = useMemo<AgentPanelContextValue>(
    () => ({
      isOpen,
      open: () => setIsOpen(true),
      close: () => setIsOpen(false),
      toggle: () => setIsOpen((prev) => !prev),
    }),
    [isOpen],
  )

  return <AgentPanelContext.Provider value={value}>{children}</AgentPanelContext.Provider>
}
