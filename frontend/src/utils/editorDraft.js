import { createDraftStorage } from './drafts.js'

// Editor snapshots consist of primitives (including the JSON text). Avoid
// serializing the whole test on each keystroke just to check for changes.
export function sameFields(a, b) {
  return !!a && !!b && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(key => a[key] === b[key])
}

export function sameVariants(left, right) {
  return left.length === right.length && left.every((v, i) => {
    const saved = right[i]
    return v.id === saved.id && v.title === saved.title && v.questions.length === saved.questions.length &&
      v.questions.every((q, j) => sameFields(q, saved.questions[j]))
  })
}

export function splitDraft({ variants, ...params }) {
  const rows = new Map()
  rows.set('meta', { ...params, variants: variants.map(({ questions, ...v }, i) => ({
    ...v, questions: questions.map((question, j) => {
      const id = i + '/' + j
      rows.set(id, question)
      return id
    }),
  })) })
  return rows
}

export function joinDraft(rows) {
  const meta = rows.get('meta')
  if (!meta) return null
  return { ...meta, variants: meta.variants.map(v => ({
    ...v, questions: v.questions.map(id => rows.get(id)),
  })) }
}

export function createEditorDraft(key) {
  const legacy = createDraftStorage(key)
  let db, previous = new Map(), queue = Promise.resolve()
  const range = () => IDBKeyRange.bound([key, ''], [key, '\uffff'])
  async function read() {
    try {
      db = await new Promise((resolve, reject) => {
        const open = indexedDB.open('geekexam-editor', 1)
        open.onupgradeneeded = () => open.result.createObjectStore('drafts')
        open.onerror = open.onblocked = () => reject(new Error('IndexedDB unavailable'))
        open.onsuccess = () => resolve(open.result)
      })
      const rows = new Map()
      await new Promise((resolve, reject) => {
        const tx = db.transaction('drafts')
        const cursor = tx.objectStore('drafts').openCursor(range())
        cursor.onsuccess = () => {
          const row = cursor.result
          if (row) { rows.set(row.key[1], row.value); row.continue() }
        }
        tx.oncomplete = resolve
        tx.onabort = reject
      })
      previous = rows
      return joinDraft(rows) || legacy.read()
    } catch { db = null; return legacy.read() }
  }
  async function persist(value) {
    if (!db) return value ? legacy.write(value) : legacy.clear()
    const rows = value ? splitDraft(value) : new Map()
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction('drafts', 'readwrite')
        const store = tx.objectStore('drafts')
        tx.oncomplete = resolve
        tx.onabort = reject
        if (!value) store.delete(range())
        else {
          for (const id of previous.keys()) if (!rows.has(id)) store.delete([key, id])
          for (const [id, row] of rows) {
            if (id === 'meta' || !sameFields(previous.get(id), row)) store.put(row, [key, id])
          }
        }
      })
      previous = rows
      legacy.clear()
      return true
    } catch { return false }
  }
  function write(value) {
    queue = queue.then(() => persist(value))
    return queue
  }
  return { read, write, clear: () => write(null), close: () => queue.then(() => db?.close()) }
}
