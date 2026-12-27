import { BookA, CalendarDays, FileText, LogOut, Mic, Radio, Settings, Users } from 'lucide-react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../lib/auth'
import { clock } from '../lib/format'
import { useRecording } from '../lib/recording'
import Feedback from './Feedback'
import { cx } from './ui'

const NAV = [
  { to: '/', label: 'Today', icon: CalendarDays, end: true },
  { to: '/dictate', label: 'Dictate', icon: Mic },
  { to: '/record', label: 'Record meeting', short: 'Record', icon: Radio },
  { to: '/dictionary', label: 'Dictionary', icon: BookA },
  { to: '/templates', label: 'MOM templates', short: 'Templates', icon: FileText, desktopOnly: true },
  { to: '/friends', label: 'Friends', icon: Users, desktopOnly: true, ownerOnly: true },
  { to: '/settings', label: 'Settings', icon: Settings },
]

function Logo() {
  return (
    <div className="flex items-center gap-2.5">
      <svg viewBox="0 0 32 32" className="size-7">
        <rect width="32" height="32" rx="9" fill="#1c1917" />
        <g fill="#fafaf9">
          <rect x="7" y="13" width="3" height="6" rx="1.5" />
          <rect x="12" y="9" width="3" height="14" rx="1.5" />
          <rect x="17" y="6" width="3" height="20" rx="1.5" />
          <rect x="22" y="11" width="3" height="10" rx="1.5" />
        </g>
      </svg>
      <span className="text-[15px] font-semibold tracking-tight">VoiceFlow</span>
    </div>
  )
}

function LivePill() {
  const { phase, elapsed } = useRecording()
  const { pathname } = useLocation()
  if (phase === 'idle' || pathname === '/record') return null
  return (
    <NavLink
      to="/record"
      className="flex items-center gap-2 rounded-full bg-red-50 px-3 py-1.5 text-sm font-medium text-red-700 ring-1 ring-red-200"
    >
      <span className={cx('size-2 rounded-full bg-red-500', phase === 'recording' && 'animate-pulse')} />
      {phase === 'uploading' ? 'Uploading…' : phase === 'paused' ? 'Paused' : 'Recording'} · {clock(elapsed)}
    </NavLink>
  )
}

export default function Layout() {
  const { signOut, name, me } = useAuth()
  const nav = NAV.filter((n) => !n.ownerOnly || me?.role === 'owner')
  return (
    <div className="min-h-dvh md:flex">
      {/* Sidebar (desktop) */}
      <aside className="sticky top-0 hidden h-dvh w-60 shrink-0 flex-col border-r border-stone-200/80 bg-stone-100/60 px-3 py-5 md:flex">
        <div className="px-2.5">
          <Logo />
        </div>
        <nav className="mt-8 flex flex-col gap-0.5">
          {nav.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                cx(
                  'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm font-medium transition-colors',
                  isActive ? 'bg-white text-stone-900 shadow-xs ring-1 ring-stone-200/80' : 'text-stone-600 hover:bg-stone-200/50 hover:text-stone-900',
                )
              }
            >
              <Icon className="size-4" />
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto px-1">
          <Feedback />
        </div>
        <div className="mt-3 flex items-center justify-between px-2.5 text-sm text-stone-500">
          <span className="truncate">{name}</span>
          <button onClick={signOut} title="Sign out" className="rounded-md p-1.5 hover:bg-stone-200/60 hover:text-stone-800">
            <LogOut className="size-4" />
          </button>
        </div>
      </aside>

      {/* Top bar (mobile) */}
      <header className="sticky top-0 z-20 flex items-center justify-between border-b border-stone-200/80 bg-stone-50/90 px-4 py-3 backdrop-blur md:hidden">
        <Logo />
        <div className="flex items-center gap-1">
          <LivePill />
          <Feedback compact />
        </div>
      </header>

      <main className="min-w-0 flex-1 pb-24 md:pb-0">
        <div className="mx-auto max-w-4xl px-4 py-6 md:px-8 md:py-10">
          <div className="mb-4 hidden justify-end md:flex">
            <LivePill />
          </div>
          {me?.role === 'friend' && !me.has_gemini_key && (
            <div className="mb-5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              Add your free Google key in{' '}
              <NavLink to="/settings" className="font-medium underline">
                Settings
              </NavLink>{' '}
              to start dictating.
            </div>
          )}
          <Outlet />
        </div>
      </main>

      {/* Bottom nav (mobile) */}
      <nav className="fixed inset-x-0 bottom-0 z-20 flex border-t border-stone-200 bg-white/95 pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden">
        {nav.filter((n) => !n.desktopOnly).map(({ to, label, short, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              cx('flex flex-1 flex-col items-center gap-1 py-2.5 text-[11px] font-medium', isActive ? 'text-stone-900' : 'text-stone-400')
            }
          >
            <Icon className="size-5" />
            {short ?? label}
          </NavLink>
        ))}
      </nav>
    </div>
  )
}
