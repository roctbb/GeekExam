import test from 'node:test'
import assert from 'node:assert/strict'
import { createScreenCapture, encodeFrame, FRAME_MAX_BYTES } from '../src/utils/screenCapture.js'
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
  for (const surface of ['window','browser',undefined]) {
    const f = captureFixture(surface)
    await assert.rejects(f.capture.start({id:'s',token:'t'}), /Весь экран/)
    assert.equal(f.uploaded.length,0)
    assert.equal(f.stopped(),1)
  }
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
