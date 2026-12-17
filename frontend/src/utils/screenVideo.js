// Each recorder instance produces one independently seekable VP9 fragment.
// A timeslice of a long MediaRecorder stream would depend on its first header.
export const VIDEO_TYPE = 'video/webm;codecs=vp9'
export const CLIP_MS = 5000
export const CLIP_BYTES = 100 * 1024

export function videoSize(width, height, slow = false) {
  const scale = Math.min(1, (slow ? 1280 : 1600)/width, (slow ? 720 : 900)/height)
  return [width, height].map(size => Math.floor(size * scale / 2) * 2)
}

export function videoRate() {
  let slow = false, good = 0
  return {
    get fps() { return slow ? 1 : 2 },
    observe(bytes, elapsed) {
      if (elapsed >= 2500 || bytes > CLIP_BYTES * .9) { slow = true; good = 0 }
      else if (elapsed < 1500 && bytes < CLIP_BYTES * .7) {
        if (++good >= 3) slow = false
      } else good = 0
    },
  }
}

export function recordVideo({ video, check, deliver, fallback, failed, makeCanvas, schedule, cancel, now,
  Recorder = globalThis.MediaRecorder }) {
  if (!Recorder?.isTypeSupported?.(VIDEO_TYPE)) return null
  const canvas = makeCanvas()
  if (!canvas.captureStream) return null
  const rate = videoRate()
  let current, timer, closed = false, sending = null

  function dispose() {
    closed = true
    cancel(timer)
    if (current) {
      const { recorder, track } = current
      recorder.onstop = recorder.onerror = recorder.ondataavailable = null
      if (recorder.state !== 'inactive') recorder.stop()
      track.stop()
      current = null
    }
  }

  function unsupported() {
    if (closed) return
    dispose()
    fallback()
  }

  async function send(blob) {
    const start = now()
    try {
      // If the encoder overshot the budget, send just one bounded still.
      await deliver(blob.size <= CLIP_BYTES ? blob : null)
      rate.observe(blob.size, now() - start)
    } catch (error) {
      if (closed) return
      rate.observe(0, CLIP_MS)
      if ([413, 415, 422].includes(error.response?.status)) unsupported()
      else failed(error)
    }
  }

  function begin() {
    if (closed) return
    try {
      check()
      const fps = rate.fps
      const [width, height] = videoSize(video.videoWidth, video.videoHeight, fps === 1)
      if (width < 100 || height < 100) return unsupported()
      canvas.width = width
      canvas.height = height
      const ctx = canvas.getContext('2d', { alpha: false })
      const stream = canvas.captureStream(0)
      const track = stream.getVideoTracks()[0]
      if (!track?.requestFrame) { track?.stop(); return unsupported() }
      track.contentHint = 'text'
      let recorder
      try {
        recorder = new Recorder(stream, { mimeType: VIDEO_TYPE, videoBitsPerSecond: fps === 2 ? 160000 : 96000 })
      } catch (error) {
        track.stop()
        throw error
      }
      const started = now()
      const pieces = []
      const clip = current = { recorder, track, started }
      recorder.ondataavailable = event => { if (event.data.size) pieces.push(event.data) }
      recorder.onerror = unsupported
      recorder.onstop = () => {
        if (closed || current !== clip) return
        track.stop()
        current = null
        if (!pieces.length) return unsupported()
        // Never accumulate a backlog of student media, even on a stalled upload.
        if (sending) rate.observe(0, CLIP_MS)
        else sending = send(new Blob(pieces, { type: 'video/webm' })).finally(() => { sending = null })
        clip.flushed?.(sending)
        begin()
      }
      recorder.start()
      let count = 0
      function draw() {
        if (closed || current !== clip) return
        try {
          check()
          const elapsed = now() - started
          if (elapsed >= CLIP_MS - 10) { recorder.stop(); return }
          ctx.drawImage(video, 0, 0, width, height)
          track.requestFrame()
          count = Math.max(count + 1, Math.floor(elapsed * fps / 1000) + 1)
          timer = schedule(draw, Math.max(10, Math.min(CLIP_MS, count * 1000 / fps) - elapsed))
        } catch { unsupported() }
      }
      draw()
    } catch { unsupported() }
  }
  begin()
  return {
    dispose,
    async flush() {
      if (!current || sending || current.recorder.state !== 'recording' || now()-current.started < 1000) return sending
      cancel(timer)
      const done = new Promise(resolve => { current.flushed = resolve })
      current.recorder.stop()
      return done
    },
  }
}
