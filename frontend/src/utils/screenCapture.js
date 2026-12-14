// Exactly one frame in flight, no offline media queue and no base64 expansion.
export const FRAME_INTERVAL = 3000
export const FRAME_MAX_BYTES = 64 * 1024
const UNKNOWN_SURFACE = 'Браузер не может подтвердить, что выбран весь экран. Откройте тест в Chrome или Edge на этом компьютере.'

export function captureSupportError(devices = navigator.mediaDevices) {
  if (!devices?.getDisplayMedia) return 'Этот браузер не поддерживает запись экрана. Откройте тест на компьютере в актуальном Chrome или Edge.'
  if (devices.getSupportedConstraints && !devices.getSupportedConstraints().displaySurface) return UNKNOWN_SURFACE
  return ''
}

function requireMonitor(track) {
  const surface = track?.getSettings?.()?.displaySurface
  if (surface === 'window' || surface === 'browser') throw Error('Выберите «Весь экран». Окно и вкладка не подходят.')
  if (surface !== 'monitor') throw Error(UNKNOWN_SURFACE)
}

export async function encodeFrame(video, canvas, maxBytes = FRAME_MAX_BYTES) {
  let width = Math.min(1600, video.videoWidth)
  for (let pass = 0; pass < 5; pass++) {
    canvas.width = Math.round(width)
    canvas.height = Math.round(video.videoHeight * width / video.videoWidth)
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height)
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/webp', Math.max(.3, .72-pass*.12)))
    if (blob?.type === 'image/webp' && blob.size <= maxBytes) return blob
    width *= .8
  }
  throw Error('Не удалось подготовить кадр в пределах лимита. Уменьшите разрешение экрана.')
}

export function createScreenCapture({ media = () => navigator.mediaDevices, makeVideo = () => document.createElement('video'),
  makeCanvas = () => document.createElement('canvas'), schedule = setTimeout, cancel = clearTimeout,
  now = () => performance.now(), random = Math.random } = {}) {
  let transport, stream, video, canvas, timer, uploading, generation = 0, lastAck = 0
  const state = { phase: 'idle', id: '', token: '', error: '' }
  function changed() { globalThis.window?.dispatchEvent(new CustomEvent('geekexam:screen-state')) }
  function clear() {
    generation++
    cancel(timer)
    stream?.getTracks().forEach(track => track.stop())
    if (video) video.srcObject = null
    stream = video = canvas = null
  }
  async function stop(reason = 'capture_stopped', notify = true) {
    const { id, token } = state
    clear()
    state.phase = 'stopped'; state.error = 'Разрешите демонстрацию полного экрана, чтобы продолжить.'; changed()
    if (notify && id && token) await transport.report(id, token, reason).catch(() => {})
  }
  function checkTrack(epoch) {
    const track = stream?.getVideoTracks()[0]
    if (epoch !== generation || track?.readyState !== 'live' || track.muted) throw Error('Демонстрация полного экрана остановлена.')
    requireMonitor(track)
  }
  async function send(epoch, prepare) {
    checkTrack(epoch)
    const blob = await encodeFrame(video, canvas)
    checkTrack(epoch)
    // Reserve the Guard restriction only after a usable full-screen frame exists.
    if (prepare) {
      const session = await prepare(() => checkTrack(epoch))
      checkTrack(epoch)
      state.id = session.id; state.token = session.token
    }
    if (uploading) {
      await uploading.catch(() => {})
      checkTrack(epoch)
    }
    uploading = transport.upload(state.id, state.token, blob)
    try { await uploading } finally { uploading = null }
    checkTrack(epoch)
    lastAck = now(); state.phase = 'recording'; state.error = ''; changed()
  }
  async function loop(epoch) {
    if (epoch !== generation) return
    try { await send(epoch) } catch (error) {
      if (epoch !== generation) return
      state.error = error.response?.data?.error || 'Кадры не принимаются сервером. Проверьте подключение.'
      if (now()-lastAck >= 20000) state.phase = 'retrying'
      changed()
    }
    // Measure from completion: slow connections cannot accumulate uploads.
    if (epoch === generation) timer = schedule(() => loop(epoch), FRAME_INTERVAL + random()*400)
  }
  return {
    state,
    configure(value) { transport = value },
    ready() { return state.phase === 'recording' && now()-lastAck < 20000 },
    async start({ id = '', token = '', prepare }) {
      clear()
      Object.assign(state, { id, token, phase: 'requesting', error: '' }); changed()
      const epoch = generation
      try {
        const devices = media()
        const unsupported = captureSupportError(devices)
        if (unsupported) throw Error(unsupported)
        // Called directly from the permission button, before any network await.
        const selected = await devices.getDisplayMedia({ video: { displaySurface: 'monitor', frameRate: 1 },
          audio: false, surfaceSwitching: 'exclude', monitorTypeSurfaces: 'include' })
        if (epoch !== generation) { selected.getTracks().forEach(track => track.stop()); throw Error('Запрос записи отменён.') }
        stream = selected
        const track = stream.getVideoTracks()[0]
        requireMonitor(track)
        const interrupted = () => { if (epoch === generation) stop() }
        track.addEventListener('ended', interrupted)
        track.addEventListener('mute', interrupted)
        video = makeVideo(); video.muted = true; video.playsInline = true; video.srcObject = stream
        await video.play()
        checkTrack(epoch)
        canvas = makeCanvas()
        await send(epoch, prepare)
        timer = schedule(() => loop(epoch), FRAME_INTERVAL + random()*400)
      } catch (error) {
        if (epoch !== generation) throw error
        clear(); state.phase = 'stopped'
        state.error = error.name === 'NotAllowedError' ? 'Разрешите запись экрана в настройках сайта и операционной системы, затем повторите.'
          : error.name === 'NotReadableError' ? 'Браузер не может читать экран. Проверьте системное разрешение записи экрана.'
            : error.response?.data?.error || error.message || 'Разрешите запись экрана в настройках браузера.'
        changed()
        throw error
      }
    },
    stop,
    dispose() { clear(); state.phase = 'idle'; state.id = state.token = ''; changed() },
  }
}

export const screenCapture = createScreenCapture()
