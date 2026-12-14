import test from 'node:test'
import assert from 'node:assert/strict'
import { captureSupportError, createScreenCapture, encodeFrame, FRAME_MAX_BYTES } from '../src/utils/screenCapture.js'
import { createAttemptTimer } from '../src/utils/attemptTimer.js'

function captureFixture(surface) {
  if (!arguments.length) surface = 'monitor'
  const events = {}, scheduled = [], uploaded = [], reports = []
  let stopped = 0
  const track = { readyState:'live', muted:false, getSettings:() => ({displaySurface:surface}),
    addEventListener:(name, fn) => { events[name] = fn }, stop:() => { stopped++ } }
  const canvas = { getContext:() => ({drawImage(){}}), toBlob: callback => callback(new Blob(['webp'],{type:'image/webp'})) }
  const capture = createScreenCapture({ media:() => ({getDisplayMedia:async () => ({getTracks:() => [track],getVideoTracks:() => [track]})}),
    makeVideo:() => ({videoWidth:1600,videoHeight:900,play:async () => {}}), makeCanvas:() => canvas,
    schedule:(fn, delay) => { scheduled.push({fn,delay}); return scheduled.length }, cancel() {}, random:() => .5 })
  capture.configure({upload:async (...args) => uploaded.push(args), report:async (...args) => reports.push(args)})
  return {capture, events, scheduled, uploaded, reports, stopped:() => stopped}
}

test('window and tab capture are rejected before any media upload', async () => {
  for (const surface of ['window','browser']) {
    const f = captureFixture(surface)
    await assert.rejects(f.capture.start({id:'s',token:'t'}), /Весь экран/)
    assert.equal(f.uploaded.length,0)
    assert.equal(f.stopped(),1)
  }
})

test('unsupported browsers get an actionable warning before LAN and unknown sources never count as a monitor', async () => {
  const devices = { getDisplayMedia() {}, getSupportedConstraints: () => ({}) }
  assert.match(captureSupportError(devices), /Chrome или Edge/)
  assert.equal(captureSupportError({ ...devices, getSupportedConstraints: () => ({displaySurface:true}) }), '')
  for (const surface of [undefined, 'unknown', 'application']) {
    const f = captureFixture(surface)
    await assert.rejects(f.capture.start({id:'s',token:'t'}), /Браузер не может подтвердить/)
    assert.equal(f.uploaded.length,0)
    assert.equal(f.stopped(),1)
  }
})

test('only a working full-screen source can reserve Guard or upload a frame', async () => {
  let reservations = 0
  const prepare = async () => { reservations++; return {id:'prepared',token:'private'} }
  for (const surface of ['window', 'browser', undefined]) {
    const f = captureFixture(surface)
    await assert.rejects(f.capture.start({prepare}))
    assert.equal(reservations,0)
    assert.equal(f.uploaded.length,0)
  }
  const f = captureFixture()
  await f.capture.start({prepare})
  assert.equal(reservations,1)
  assert.deepEqual(f.uploaded[0].slice(0,2),['prepared','private'])
  assert.equal(f.capture.ready(),true)
  await f.scheduled[0].fn()
  assert.equal(reservations,1)
})

test('losing the screen while Guard applies the policy cannot start the timer or upload a frame', async () => {
  const f = captureFixture()
  await assert.rejects(f.capture.start({prepare: async () => {
    f.events.ended()
    return {id:'prepared',token:'private'}
  }}), /остановлена/)
  assert.equal(f.capture.ready(),false)
  assert.equal(f.uploaded.length,0)
  assert.equal(f.scheduled.length,0)
})

test('a late acknowledgement from a previous stream cannot confirm or overlap the replacement', async () => {
  const f = captureFixture()
  let release
  const uploads = []
  f.capture.configure({ upload: async id => {
    uploads.push(id)
    if (id === 'old') await new Promise(resolve => { release = resolve })
  }})
  const first = f.capture.start({id:'old',token:'old'})
  await new Promise(resolve => setImmediate(resolve))
  const second = f.capture.start({id:'new',token:'new'})
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(uploads,['old'])
  assert.equal(f.capture.ready(),false)
  release()
  await assert.rejects(first,/остановлена/)
  await second
  assert.deepEqual(uploads,['old','new'])
  assert.equal(f.capture.state.id,'new')
  assert.equal(f.capture.ready(),true)
  assert.equal(f.scheduled.length,1)
})

test('first frame is acknowledged before readiness and capture stop immediately blocks work', async () => {
  const f = captureFixture()
  await f.capture.start({id:'s',token:'t'})
  assert.equal(f.capture.ready(),true)
  assert.equal(f.uploaded.length,1)
  assert.ok(f.uploaded[0][2] instanceof Blob)
  assert.ok(f.scheduled[0].delay >= 3000)
  f.events.ended()
  assert.equal(f.capture.ready(),false)
  assert.equal(f.reports[0][2],'capture_stopped')
})

test('slow uploads never create a queued frame or parallel request', async () => {
  const f = captureFixture()
  await f.capture.start({id:'s',token:'t'})
  let release, calls = 0
  f.capture.configure({upload:() => { calls++; return new Promise(resolve => { release = resolve }) }, report:async () => {}})
  const current = f.scheduled[0].fn()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(calls,1)
  assert.equal(f.scheduled.length,1)
  release(); await current
  assert.equal(f.scheduled.length,2)
  f.capture.dispose()
})

test('encoding adapts to a strict byte budget and refuses an unbounded frame', async () => {
  const widths = []
  const canvas = {getContext:() => ({drawImage(){}}),toBlob(callback) {
    widths.push(this.width)
    callback(new Blob(['x'.repeat(widths.length < 3 ? FRAME_MAX_BYTES+1 : 100)],{type:'image/webp'}))
  }}
  const result = await encodeFrame({videoWidth:1920,videoHeight:1080},canvas)
  assert.ok(result.size <= FRAME_MAX_BYTES)
  assert.deepEqual(widths,[1600,1280,1024])
  canvas.toBlob = callback => callback(new Blob(['x'.repeat(FRAME_MAX_BYTES+1)],{type:'image/webp'}))
  await assert.rejects(encodeFrame({videoWidth:1920,videoHeight:1080},canvas), /лимита/)
})

test('teacher pause freezes a monotonic timer; network or recording loss does not', () => {
  let clock = 0
  const timer = createAttemptTimer(() => clock)
  timer.sync({time_left:120,paused:true})
  clock += 90000
  assert.equal(timer.remaining(),120)
  timer.sync({time_left:120,paused:false})
  clock += 30000
  assert.equal(timer.remaining(),90)
})
