// Socket events invalidate the HTTP snapshot. Intermediate check results also
// carry a versioned payload because they are not stored as final grades.
export function createLiveRefresh({ socket, room, fetchSnapshot, applySnapshot,
  applyAnswerUpdate = () => {}, onBusy = () => {}, subscribeFirst = false,
  proveSocket, onError = () => {}, shouldPoll = () => true, pollOnError = true, interval = 5000, retryInterval = interval,
  page = globalThis.document, network = globalThis.window }) {
  let stopped = true, running = null, queued = false, fullRequested = false, timer = null, initiallyLoaded = false, pollWhileJoining = false
  let joined = false, connection = 0, joinFallback
  const events = ['attempt_checked', 'attempt_finished', 'time_limit_updated']

  function answerChecked(payload) {
    if (stopped) return
    applyAnswerUpdate(payload)
    return refresh()
  }

  function refresh(conditional = false) {
    if (stopped) return Promise.resolve()
    clearTimeout(joinFallback); joinFallback = null
    queued = true
    if (conditional !== true) fullRequested = true
    clearTimeout(timer)
    if (running) return running
    onBusy(true)
    // Defer execution so even synchronously throwing fetchers share one promise.
    running = Promise.resolve().then(async () => {
      let failed = false
      do {
        queued = false
        const conditional = !fullRequested
        fullRequested = false
        try {
          const data = await fetchSnapshot(conditional)
          if (!stopped && !queued) { applySnapshot(data); onError(null) }
          if (queued && !conditional) fullRequested = true
          failed = false
        } catch (error) {
          failed = true
          if (!stopped && !queued) onError(error)
        }
      } while (!stopped && queued)
      if (!stopped && ((failed && pollOnError) || shouldPoll(joined))) {
        timer = setTimeout(() => refresh(true), failed ? retryInterval : interval)
      }
    }).finally(() => { running = null; onBusy(false) })
    return running
  }

  function connect() {
    const generation = ++connection
    joined = false
    const firstJoin = initiallyLoaded
    initiallyLoaded = false
    if (subscribeFirst && !firstJoin) armFallback()
    socket.emit('join', { room }, async reply => {
      if (stopped || generation !== connection) return
      joined = reply?.status === 'joined'
      if (!stopped && reply?.guard_proof && proveSocket) {
        try {
          const { guard_ticket: ticket, proof_ids } = await proveSocket(reply.guard_proof)
          if (!stopped && generation === connection) socket.emit('join', { room, guard: { ticket, proof_ids } }, ack => {
            if (stopped || generation !== connection) return
            joined = ack?.status === 'joined'
            if (ack?.error) onError(new Error('Guard не подтвердил подключение'))
            refresh(firstJoin)
          })
          return
        } catch (error) { if (!stopped) onError(error) }
      }
      if (stopped || generation !== connection) return
      if (reply?.error) onError(new Error('Не удалось подписаться на обновления'))
      refresh(firstJoin)
    })
    // Also work with a lost acknowledgement; the reply triggers another fetch.
    if (!pollWhileJoining && !subscribeFirst) refresh()
  }
  // Start the snapshot after subscribing so changes cannot fall between
  // the read and join. Slow/unavailable sockets must not block first paint.
  function armFallback() {
    if (joinFallback != null) return
    joinFallback = setTimeout(() => { joinFallback = null; refresh() }, 180)
  }
  function visible() { if (!page?.hidden) refresh() }
  function disconnected() {
    connection++
    joined = false
    if (!stopped && shouldPoll(false)) refresh(true)
  }

  return {
    refresh,
    start({ hasSnapshot = false } = {}) {
      if (!stopped) return
      stopped = false
      initiallyLoaded = hasSnapshot
      pollWhileJoining = hasSnapshot && shouldPoll(false)
      socket.on('connect', connect)
      socket.on('disconnect', disconnected)
      socket.on('answer_checked', answerChecked)
      socket.on('execution_created', refresh)
      for (const event of events) socket.on(event, refresh)
      page?.addEventListener('visibilitychange', visible)
      network?.addEventListener('online', refresh)
      if (subscribeFirst && !hasSnapshot) armFallback()
      if (socket.connected) connect()
      else socket.connect()
      if (!hasSnapshot) return subscribeFirst ? undefined : refresh()
      if (!running && shouldPoll(joined)) timer = setTimeout(() => refresh(true), interval)
    },
    stop() {
      stopped = true
      clearTimeout(joinFallback); joinFallback = null
      queued = false
      clearTimeout(timer)
      socket.off('connect', connect)
      socket.off('disconnect', disconnected)
      socket.off('answer_checked', answerChecked)
      socket.off('execution_created', refresh)
      for (const event of events) socket.off(event, refresh)
      socket.disconnect()
      page?.removeEventListener('visibilitychange', visible)
      network?.removeEventListener('online', refresh)
    },
  }
}
