// Socket events invalidate the HTTP snapshot. Intermediate check results also
// carry a versioned payload because they are not stored as final grades.
export function createLiveRefresh({ socket, room, fetchSnapshot, applySnapshot,
  applyAnswerUpdate = () => {},
  proveSocket, onError = () => {}, shouldPoll = () => true, pollOnError = true, interval = 5000,
  page = globalThis.document, network = globalThis.window }) {
  let stopped = true, running = null, queued = false, timer = null
  const events = ['attempt_checked', 'attempt_finished', 'time_limit_updated']

  function answerChecked(payload) {
    if (stopped) return
    applyAnswerUpdate(payload)
    return refresh()
  }

  function refresh() {
    if (stopped) return Promise.resolve()
    queued = true
    clearTimeout(timer)
    if (running) return running
    // Defer execution so even synchronously throwing fetchers share one promise.
    running = Promise.resolve().then(async () => {
      let failed = false
      do {
        queued = false
        try {
          const data = await fetchSnapshot()
          if (!stopped && !queued) { applySnapshot(data); onError(null) }
          failed = false
        } catch (error) {
          failed = true
          if (!stopped && !queued) onError(error)
        }
      } while (!stopped && queued)
      if (!stopped && ((failed && pollOnError) || shouldPoll())) timer = setTimeout(refresh, interval)
    }).finally(() => { running = null })
    return running
  }

  function connect() {
    socket.emit('join', { room }, async reply => {
      if (!stopped && reply?.guard_proof && proveSocket) {
        try {
          const { guard_ticket: ticket, proof_ids } = await proveSocket(reply.guard_proof)
          if (!stopped) socket.emit('join', { room, guard: { ticket, proof_ids } }, ack => {
            if (!stopped && ack?.error) onError(new Error('Guard не подтвердил подключение'))
          })
        } catch (error) { if (!stopped) onError(error) }
      }
      if (stopped) return
      if (reply?.error) onError(new Error('Не удалось подписаться на обновления'))
      refresh()
    })
    // Also work with a lost acknowledgement; the reply triggers another fetch.
    refresh()
  }
  function visible() { if (!page?.hidden) refresh() }

  return {
    refresh,
    start() {
      if (!stopped) return
      stopped = false
      socket.on('connect', connect)
      socket.on('answer_checked', answerChecked)
      socket.on('execution_created', refresh)
      for (const event of events) socket.on(event, refresh)
      page?.addEventListener('visibilitychange', visible)
      network?.addEventListener('online', refresh)
      if (socket.connected) connect()
      else socket.connect()
      return refresh()
    },
    stop() {
      stopped = true
      queued = false
      clearTimeout(timer)
      socket.off('connect', connect)
      socket.off('answer_checked', answerChecked)
      socket.off('execution_created', refresh)
      for (const event of events) socket.off(event, refresh)
      socket.disconnect()
      page?.removeEventListener('visibilitychange', visible)
      network?.removeEventListener('online', refresh)
    },
  }
}
