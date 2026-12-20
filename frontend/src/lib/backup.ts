// Crash-safe recording: every few seconds the recorder writes audio chunks to IndexedDB.
// If the tab crashes or is closed mid-meeting, the Record page offers to recover it.

export interface SessionMeta {
  id: string
  title: string
  attendees: string
  template: string
  bookmarks: { t: number; note?: string }[]
  startedAt: number
  elapsed: number
  mime: string
}

const DB = 'voiceflow-recordings'

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB, 1)
    req.onupgradeneeded = () => {
      const db = req.result
      db.createObjectStore('sessions', { keyPath: 'id' })
      const chunks = db.createObjectStore('chunks', { autoIncrement: true })
      chunks.createIndex('session', 'session')
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

async function tx<T>(stores: string[], mode: IDBTransactionMode, fn: (t: IDBTransaction) => Promise<T> | T): Promise<T> {
  const db = await open()
  return new Promise<T>((resolve, reject) => {
    const t = db.transaction(stores, mode)
    let result: T
    Promise.resolve(fn(t)).then((r) => (result = r), reject)
    t.oncomplete = () => {
      db.close()
      resolve(result)
    }
    t.onerror = () => reject(t.error)
  })
}

const req = <T>(r: IDBRequest<T>) =>
  new Promise<T>((res, rej) => {
    r.onsuccess = () => res(r.result)
    r.onerror = () => rej(r.error)
  })

export const backup = {
  async saveMeta(meta: SessionMeta) {
    await tx(['sessions'], 'readwrite', (t) => void t.objectStore('sessions').put(meta)).catch(() => {})
  },
  async addChunk(session: string, blob: Blob) {
    await tx(['chunks'], 'readwrite', (t) => void t.objectStore('chunks').add({ session, blob })).catch(() => {})
  },
  async list(): Promise<SessionMeta[]> {
    try {
      return await tx(['sessions'], 'readonly', (t) => req(t.objectStore('sessions').getAll() as IDBRequest<SessionMeta[]>))
    } catch {
      return []
    }
  },
  async assemble(meta: SessionMeta): Promise<Blob> {
    const rows = await tx(['chunks'], 'readonly', (t) =>
      req(t.objectStore('chunks').index('session').getAll(meta.id) as IDBRequest<{ blob: Blob }[]>),
    )
    return new Blob(rows.map((r) => r.blob), { type: meta.mime })
  },
  async remove(id: string) {
    await tx(['sessions', 'chunks'], 'readwrite', async (t) => {
      t.objectStore('sessions').delete(id)
      const keys = await req(t.objectStore('chunks').index('session').getAllKeys(id))
      keys.forEach((k) => t.objectStore('chunks').delete(k))
    }).catch(() => {})
  },
}
