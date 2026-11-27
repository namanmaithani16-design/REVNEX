import { LogOut, UserRound } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useAuth } from '../../hooks/useAuth'
import { fullName } from '../../lib/labels'

export function UserMenu() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [signingOut, setSigningOut] = useState(false)
  if (!user) return null

  return (
    <div className="flex items-center gap-1">
      <Link
        to="/settings?tab=account"
        className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-slate-300 hover:bg-navy-800 hover:text-white"
      >
        <UserRound aria-hidden="true" className="size-4" />
        <span className="hidden max-w-[10rem] truncate md:inline">{fullName(user)}</span>
      </Link>
      <button
        type="button"
        disabled={signingOut}
        onClick={() => {
          setSigningOut(true)
          void logout().finally(() => {
            void navigate('/login', { replace: true })
          })
        }}
        className="rounded-lg p-2 text-slate-400 hover:bg-navy-800 hover:text-white disabled:opacity-50"
        aria-label="Sign out"
        title="Sign out"
      >
        <LogOut aria-hidden="true" className="size-4" />
      </button>
    </div>
  )
}
