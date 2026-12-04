// Exactly one frame in flight, no offline media queue and no base64 expansion.
export const FRAME_INTERVAL = 3000
export const FRAME_MAX_BYTES = 64 * 1024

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
  let transport, stream, video, canvas, timer, generation = 0, busy = false, lastAck = 0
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
  async function send(epoch) {
    if (busy || epoch !== generation || !video) return
    busy = true
    try {
      const track = stream.getVideoTracks()[0]
      if (track.readyState !== 'live' || track.muted || track.getSettings().displaySurface !== 'monitor') {
        throw Error('Демонстрация полного экрана остановлена.')
      }
      const blob = await encodeFrame(video, canvas)
      if (epoch !== generation) return
      await transport.upload(state.id, state.token, blob)
      if (epoch !== generation) return
      lastAck = now(); state.phase = 'recording'; state.error = ''; changed()
    } finally { busy = false }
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
    async start(options) {
      clear()
      Object.assign(state, { id: options.id, token: options.token, phase: 'requesting', error: '' }); changed()
      const epoch = generation
      try {
        if (!media()?.getDisplayMedia) throw Error('Этот браузер не поддерживает запись экрана. Откройте тест на компьютере в актуальном Chrome или Edge.')
        // Called directly from the permission button, before any network await.
        stream = await media().getDisplayMedia({ video: { displaySurface: 'monitor', frameRate: 1 },
          audio: false, surfaceSwitching: 'exclude', monitorTypeSurfaces: 'include' })
        if (epoch !== generation) { stream.getTracks().forEach(track => track.stop()); return }
        const track = stream.getVideoTracks()[0]
        if (track.getSettings().displaySurface !== 'monitor') throw Error('Выберите «Весь экран». Окно и вкладка не подходят.')
        track.addEventListener('ended', () => stop())
        track.addEventListener('mute', () => stop())
        video = makeVideo(); video.muted = true; video.playsInline = true; video.srcObject = stream
        await video.play()
        canvas = makeCanvas()
        await send(epoch)
        timer = schedule(() => loop(epoch), FRAME_INTERVAL + random()*400)
      } catch (error) {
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
