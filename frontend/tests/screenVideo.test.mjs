import test from 'node:test'
import assert from 'node:assert/strict'
import { CLIP_BYTES, recordVideo, videoRate, videoSize } from '../src/utils/screenVideo.js'

test('video fits within the profile, preserving proportions without upscaling', () => {
  assert.deepEqual(videoSize(3840,2160), [1600,900])
  assert.deepEqual(videoSize(1920,1080,true), [1280,720])
  assert.deepEqual(videoSize(900,1600), [506,900])
  assert.deepEqual(videoSize(801,601), [800,600])
})

test('slow or large clips lower the rate until three consecutive fast, small uploads', () => {
  const rate = videoRate()
  assert.equal(rate.fps, 2)
  rate.observe(1000, 3000)
  assert.equal(rate.fps, 1)
  rate.observe(1000, 500)
  rate.observe(1000, 2000)
  for (let i=0; i<2; i++) rate.observe(1000, 500)
  assert.equal(rate.fps, 1)
  rate.observe(1000, 500)
  assert.equal(rate.fps, 2)
  rate.observe(CLIP_BYTES, 100)
  assert.equal(rate.fps, 1)
})

function fixture(deliver, bytes=50) {
  let time=0, next, fallback=0, live=0
  const samples = []
  class Recorder {
    static isTypeSupported(type) { return type === 'video/webm;codecs=vp9' }
    start() { this.state='recording' }
    stop() {
      this.state='inactive'
      this.ondataavailable?.({data:new Blob([new Uint8Array(bytes)])})
      this.onstop?.()
    }
  }
  const canvas = {
    getContext: () => ({drawImage(){}}),
    captureStream: () => {
      live++
      return {getVideoTracks: () => [{requestFrame: () => samples.push(time), stop: () => live--}]}
    },
  }
  const recording = recordVideo({
    video:{videoWidth:1920,videoHeight:1080}, makeCanvas:()=>canvas, check(){},
    schedule(fn,delay) { next = {fn,at:time+delay} }, cancel(){ next=null }, now:()=>time,
    Recorder, deliver, failed:assert.fail, fallback:()=>fallback++,
  })
  return {recording, samples, live:()=>live, fallback:()=>fallback,
    advance(until) {
      while (next && next.at <= until) {
        const {fn,at}=next
        next=null
        time=at
        fn()
      }
      time=until
    }}
}

test('one stalled request cannot queue additional fragments, disposal stops all tracks', async () => {
  let release
  const requests=[]
  const f=fixture(blob=>{ requests.push(blob); return new Promise(resolve=>{ release=resolve }) })
  f.advance(10000)
  assert.equal(requests.length,1)
  assert.equal(requests[0].type,'video/webm')
  assert.equal(f.samples.filter(t=>t<5000).length,10)
  release()
  await new Promise(resolve=>setImmediate(resolve))
  f.advance(15000)
  assert.equal(f.samples.filter(t=>t>=10000 && t<15000).length,5)
  assert.equal(requests.length,2)
  assert.equal(f.live(),1)
  f.recording.dispose()
  release()
  f.advance(30000)
  assert.equal(f.live(),0)
  assert.equal(requests.length,2)
})

test('closing a short clip respects the byte cap and rejected video switches to stills', async () => {
  const requests=[]
  const f=fixture(async blob=>requests.push(blob), CLIP_BYTES+1)
  f.advance(1550)
  await f.recording.flush()
  assert.deepEqual(requests,[null])
  f.recording.dispose()
  const g=fixture(async ()=>{throw {response:{status:422}}})
  g.advance(5000)
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(g.fallback(),1)
  assert.equal(g.live(),0)
})
