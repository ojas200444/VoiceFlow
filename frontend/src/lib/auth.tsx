import { createClient, type SupabaseClient } from '@supabase/supabase-js'
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api, configureApi } from './api'

interface PublicConfig {
  magic_link: boolean
  supabase_url: string
  supabase_anon_key: string
  passcode: boolean
}

export interface Me {
  name: string
  role: 'owner' | 'friend'
  host: string
  has_gemini_key: boolean
  download: { windows: string; mac: string }
}

interface AuthState {
  ready: boolean
  signedIn: boolean
  name: string
  me: Me | null
  refresh: () => Promise<boolean>
  config: PublicConfig | null
  sendMagicLink: (email: string) => Promise<void>
  signInWithPasscode: (code: string) => Promise<void>
  signOut: () => Promise<void>
}

const Ctx = createContext<AuthState | null>(null)
export const PASSCODE_KEY = 'voiceflow.passcode'

// The desktop app (and its "open in browser" links) pass the access key as #vf_key=…
// so you're signed in straight away. It's stored, then removed from the address bar.
;(() => {
  if (typeof window === 'undefined') return
  const m = window.location.hash.match(/vf_key=([^&]+)/)
  if (m) {
    localStorage.setItem(PASSCODE_KEY, decodeURIComponent(m[1]))
    history.replaceState(null, '', window.location.pathname + window.location.search)
  }
})()

export function AuthProvider({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<PublicConfig | null>(null)
  const [ready, setReady] = useState(false)
  const [signedIn, setSignedIn] = useState(false)
  const [me, setMe] = useState<Me | null>(null)
  const supa = useRef<SupabaseClient | null>(null)

  const token = useCallback(async () => {
    const pass = localStorage.getItem(PASSCODE_KEY)
    if (pass) return pass
    const s = await supa.current?.auth.getSession()
    return s?.data.session?.access_token ?? null
  }, [])

  const verify = useCallback(async () => {
    try {
      setMe(await api<Me>('/api/me'))
      setSignedIn(true)
      return true
    } catch {
      setSignedIn(false)
      return false
    }
  }, [])

  const signOut = useCallback(async () => {
    localStorage.removeItem(PASSCODE_KEY)
    await supa.current?.auth.signOut().catch(() => {})
    setSignedIn(false)
  }, [])

  useEffect(() => {
    configureApi(token, () => setSignedIn(false))
    ;(async () => {
      let cfg: PublicConfig = { magic_link: false, supabase_url: '', supabase_anon_key: '', passcode: true }
      try {
        cfg = await api<PublicConfig>('/api/public-config')
      } catch {
        /* backend offline – login screen will show the error on submit */
      }
      setConfig(cfg)
      if (cfg.magic_link) {
        supa.current = createClient(cfg.supabase_url, cfg.supabase_anon_key, {
          auth: { persistSession: true, detectSessionInUrl: true, flowType: 'pkce' },
        })
        supa.current.auth.onAuthStateChange((event) => {
          if (event === 'SIGNED_IN') verify()
        })
      }
      if ((await token()) !== null) await verify()
      setReady(true)
    })()
  }, [token, verify])

  const value = useMemo<AuthState>(
    () => ({
      ready,
      signedIn,
      name: me?.name ?? '',
      me,
      refresh: verify,
      config,
      signOut,
      async sendMagicLink(email) {
        if (!supa.current) throw new Error('Email sign-in is not configured on the server.')
        const { error } = await supa.current.auth.signInWithOtp({
          email,
          options: { emailRedirectTo: window.location.origin, shouldCreateUser: true },
        })
        if (error) throw error
      },
      async signInWithPasscode(code) {
        // an invite link works here too
        const key = code.match(/\/join#(\S+)/)?.[1]
        localStorage.setItem(PASSCODE_KEY, key ? decodeURIComponent(key) : code.trim())
        if (!(await verify())) {
          localStorage.removeItem(PASSCODE_KEY)
          throw new Error("That key or link didn't work.")
        }
      },
    }),
    [ready, signedIn, me, config, signOut, verify],
  )

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useAuth() {
  const v = useContext(Ctx)
  if (!v) throw new Error('useAuth outside provider')
  return v
}
