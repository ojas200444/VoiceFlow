// Tiny fetch wrapper. Every call carries the signed-in user's token.

export const API_BASE = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '')

let getToken: () => Promise<string | null> = async () => null
let onUnauthorized: () => void = () => {}

export function configureApi(tokenFn: () => Promise<string | null>, unauthorized: () => void) {
  getToken = tokenFn
  onUnauthorized = unauthorized
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** `token`: ask as someone else than the signed-in person (invite links). */
type Opts = { method?: string; json?: unknown; form?: FormData; signal?: AbortSignal; token?: string }

export async function api<T = unknown>(path: string, opts: Opts = {}): Promise<T> {
  const headers: Record<string, string> = {}
  const token = opts.token ?? (await getToken())
  if (token) headers.Authorization = `Bearer ${token}`
  let body: BodyInit | undefined
  if (opts.json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.json)
  } else if (opts.form) {
    body = opts.form
  }
  let res: Response
  try {
    res = await fetch(API_BASE + path, {
      method: opts.method ?? (body ? 'POST' : 'GET'),
      headers,
      body,
      signal: opts.signal,
    })
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and that the backend is running.")
  }
  if (res.status === 401 && !opts.token && !path.startsWith('/api/public')) onUnauthorized()
  if (!res.ok) {
    let msg = res.statusText || 'Something went wrong'
    try {
      const j = await res.json()
      msg = typeof j.detail === 'string' ? j.detail : Array.isArray(j.detail) ? j.detail[0]?.msg ?? msg : msg
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, friendly(res.status, msg))
  }
  return (await res.json()) as T
}

function friendly(status: number, msg: string) {
  if (status === 429 || /RESOURCE_EXHAUSTED|quota/i.test(msg))
    return 'Gemini free-tier limit reached. Wait a minute (or until tomorrow for daily limits) and try again.'
  if (status === 401) return 'Your session has expired. Please sign in again.'
  return msg
}

// ----------------------------------------------------------------- types
export type Profile = 'messaging' | 'formal_email' | 'technical' | 'general'

export interface Dictation {
  id: string
  created_at: string
  cleaned_text: string
  app_context: string | null
  window_title?: string | null
  formatting_profile: Profile | null
  source?: string
  duration_seconds?: number | null
  word_count?: number
  tags?: string[]
}

export interface ActionItem {
  item: string
  owner: string
  timeline: string
  done?: boolean
}

export interface Bookmark {
  t: number
  note?: string
}

export interface Meeting {
  id: string
  created_at: string
  title: string
  attendees: string[]
  template_used: string
  duration_seconds: number | null
  bookmarks?: Bookmark[]
  diarized_transcript?: string | null
  mom_markdown?: string | null
  action_items: ActionItem[]
  tags?: string[]
  audio_path?: string | null
  status: 'recording' | 'uploading' | 'processing' | 'completed' | 'failed'
  error?: string | null
  can_retry?: boolean
  stalled?: boolean
  has_recording?: boolean
}

export interface DailyData {
  date: string
  timezone: string
  stats: {
    meetings: number
    meeting_minutes: number
    dictations: number
    dictated_words: number
    open_action_items: number
    completed_action_items: number
  }
  meetings: Meeting[]
  dictations_by_app: Record<string, Dictation[]>
  open_action_items: (ActionItem & { meeting_id: string; meeting_title: string })[]
}

export interface Term {
  id: string
  term: string
  category: string | null
  phonetic_hints: string[]
  notes: string | null
}

export interface Template {
  slug: string
  name: string
  instructions: string
  extra_sections: string[]
}

export interface ProfileRule {
  id: string
  match: string
  profile: Profile
  priority: number
}

export const PROFILE_LABELS: Record<Profile, string> = {
  messaging: 'Chat message',
  formal_email: 'Email',
  technical: 'Technical / prompt',
  general: 'General',
}
