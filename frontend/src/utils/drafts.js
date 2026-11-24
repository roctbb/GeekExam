// Scope keys to a signed-in user and a test/attempt. Storage may be unavailable
// (private browsing or a full quota); callers can still save to the server.
export function createDraftStorage(key, storage = () => window.localStorage) {
  return {
    read() {
      try { return JSON.parse(storage().getItem(key) || 'null') } catch { return null }
    },
    write(value) {
      try { storage().setItem(key, JSON.stringify(value)); return true } catch { return false }
    },
    clear() {
      try { storage().removeItem(key); return true } catch { return false }
    },
  }
}

export function createAnswerDrafts(storage) {
  let entries = storage.read()
  if (!entries || typeof entries !== 'object' || Array.isArray(entries)) entries = {}
  function persistEntry(id, entry) {
    const current = storage.read() || {}
    if (entry) current[id] = entry
    else delete current[id]
    return Object.keys(current).length ? storage.write(current) : storage.clear()
  }
  return {
    entries: () => JSON.parse(JSON.stringify(entries)),
    set(id, value) {
      entries[id] = { value: JSON.parse(JSON.stringify(value)) }
      return persistEntry(id, entries[id])
    },
    acknowledge(id, value) {
      // An older successful request must not erase a more recent local edit.
      if (JSON.stringify(entries[id]?.value) === JSON.stringify(value)) delete entries[id]
      const stored = storage.read()?.[id]
      if (JSON.stringify(stored?.value) !== JSON.stringify(value)) return true
      return persistEntry(id, entries[id])
    },
    clear() {
      const current = storage.read() || {}
      for (const [id, entry] of Object.entries(entries)) {
        if (JSON.stringify(current[id]) === JSON.stringify(entry)) delete current[id]
      }
      entries = {}
      return Object.keys(current).length ? storage.write(current) : storage.clear()
    },
  }
}

// The shared backup survives closing the browser. The tab backup preserves
// its own conflicted draft across reloads when another tab edits the same ID.
export function createTabAnswerDrafts(key) {
  const shared = createAnswerDrafts(createDraftStorage(key))
  const tab = createAnswerDrafts(createDraftStorage(key, () => window.sessionStorage))
  function update(method, ...args) {
    const savedShared = shared[method](...args)
    const savedTab = tab[method](...args)
    return savedShared || savedTab
  }
  return {
    entries: () => ({ ...shared.entries(), ...tab.entries() }),
    set: (id, value) => update('set', id, value),
    acknowledge: (id, value) => update('acknowledge', id, value),
    clear: () => update('clear'),
  }
}
