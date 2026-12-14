// Local calls carry only an opaque single-use token; never login cookies or IP claims.
export async function sendLocalProof(item, { fetchLocal = fetch, signal, requireReceipt = false } = {}) {
  const url = new URL(item.url)
  if (url.protocol !== 'https:' || url.username || url.password || url.pathname !== '/v1/browser-proof' || url.search || url.hash) {
    throw Error('invalid_endpoint')
  }
  let confirmed = false
  try {
    const options = {
      method: 'POST', mode: 'cors', credentials: 'omit', cache: 'no-store', redirect: 'error',
      referrerPolicy: 'no-referrer', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: item.token, ...(item.challenge ? { challenge: item.challenge } : {}) }), signal,
    }
    let response = await fetchLocal(url.href, options)
    for (let retry = 0; response.status === 429 && retry < 3 && !signal?.aborted; retry++) {
      await new Promise(resolve => setTimeout(resolve, (retry + 1) * (250 + Math.random() * 350)))
      response = await fetchLocal(url.href, options)
    }
    if (response.ok && requireReceipt) {
      const receipt = await response.json()
      confirmed = receipt.state === 'proved' && receipt.id === item.id
    } else confirmed = response.ok
  } catch { /* A lost response does not mean the agent failed to prove the request. */ }
  return { id: item.id, confirmed }
}

export function createAutoDeviceBinding({ start, finish, fetchLocal = fetch, onChange = () => {},
  schedule = setTimeout, cancel = clearTimeout, abortController = () => new AbortController(), now = Date.now }) {
  let stopped = false, busy = false, retry, controllers = new Set(), credentials, bound = false
  let round, roundExpires = 0, failures = 0
  async function prove(item) {
    const control = abortController(); controllers.add(control)
    const timeout = schedule(() => control.abort(),12000)
    try {
      const result = await sendLocalProof(item, { fetchLocal, signal: control.signal })
      if (stopped) throw Error('stopped')
      return result
    } finally { cancel(timeout); controllers.delete(control) }
  }
  async function run() {
    if (busy || stopped || bound || !credentials) return
    busy = true; onChange({state:'checking'})
    try {
      const result = round && now() < roundExpires ? round : await start(credentials)
      if (stopped) return
      if (result.state === 'bound') { bound = true; onChange({state:'bound'}); return }
      if (['disabled','not_configured'].includes(result.state)) { bound = true; onChange({state:'disabled'}); return }
      if (result.state !== 'ready' || !Array.isArray(result.items) || !result.items.length || result.items.length > 4) {
        onChange({state:'unavailable',reason:result.reason});return
      }
      if (round !== result) { round = result; roundExpires = now()+30000 }
      const results = await Promise.allSettled(result.items.map(prove))
      if (stopped) return
      const candidates = results.filter(row => row.status==='fulfilled').map(row => row.value).sort((a,b) => Number(b.confirmed)-Number(a.confirmed))
      let conflict = false
      for (const candidate of candidates) {
        if (stopped) return
        try {
          const result = await finish({...credentials,proof_id:candidate.id})
          if (result.state === 'bound') { bound = true; onChange({state:'bound'}); return }
        } catch (error) {
          if (error?.response?.data?.state === 'different_device') { conflict = true; break }
        }
      }
      onChange({state:conflict ? 'different_device' : 'unavailable'})
      if (conflict) bound = true // Never replace the original device silently.
    } catch { if (!stopped) onChange({state:'unavailable'}) }
    finally { busy = false; if (!stopped && !bound) retry = schedule(run,++failures <= 3 && round ? 5000 : 60000) }
  }
  return {
    begin(value, renew = false) {
      if (stopped) return
      if (renew && bound) {
        bound = false; round = null; failures = 0
      } else if (credentials) return
      credentials = {...value}
      run()
    },
    retry() { if (!stopped && !bound) { cancel(retry); run() } },
    stop() { stopped = true; cancel(retry); for (const control of controllers) control.abort() },
  }
}

export async function proveInClassroom({ ticket, items }, { requireReceipt = false, fetchLocal = fetch } = {}) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 12000)
  try {
    const pending = items.map(item => sendLocalProof(item, { signal: controller.signal, requireReceipt, fetchLocal }))
    const candidates = await Promise.race([
      Promise.any(pending.map(value => value.then(result => result.confirmed ? result : Promise.reject(Error('unconfirmed'))))).then(result => [result]).catch(() => Promise.allSettled(pending).then(rows => rows.filter(row => row.status === 'fulfilled').map(row => row.value))),
      Promise.allSettled(pending).then(rows => rows.filter(row => row.status === 'fulfilled').map(row => row.value)),
    ])
    candidates.sort((a, b) => Number(b.confirmed) - Number(a.confirmed))
    if (requireReceipt) {
      if (!candidates[0]?.confirmed) throw Error('Guard не подтвердил устройство. Проверьте Wi-Fi кабинета, вход в Guard и разрешение доступа к локальной сети.')
      return { guard_ticket: ticket, proof_ids: [candidates[0].id] }
    }
    return { guard_ticket: ticket, proof_ids: candidates.map(candidate => candidate.id) }
  } finally {
    controller.abort()
    clearTimeout(timeout)
  }
}

// The agent reports ACL application asynchronously. Only retry a request the server
// explicitly rejected before consuming its proof or executing the operation.
export async function waitForGuardPolicy(send) {
  const deadline = Date.now() + 30000
  while (true) {
    try { return await send() } catch (error) {
      if (error.response?.data?.error_code !== 'guard_restriction_pending' || Date.now() >= deadline) throw error
      await new Promise(resolve => setTimeout(resolve, 1500))
    }
  }
}
