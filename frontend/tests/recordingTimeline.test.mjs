import test from 'node:test'
import assert from 'node:assert/strict'
import { recordingTimeline, frameAt, isRecordingGap } from '../src/utils/recordingTimeline.js'

const at = seconds => new Date(Date.UTC(2026, 11, 4)+seconds*1000).toISOString()
const recording = (extra = {}) => ({ started_at:at(0), ended_at:at(15), interval_ms:3000,
  frames:[0,4,12,15].map(t=>({at:at(t),url:`/frame-${t}`})), interruptions:[], ...extra })

test('a short explicit interruption is visible even while the preceding frame is recent', () => {
  const data = recording({interruptions:[{start:at(5),end:at(12),reason:'capture_stopped'}]})
  const timeline = recordingTimeline(data)
  assert.equal(isRecordingGap(timeline,4),false)
  assert.equal(isRecordingGap(timeline,5),true)
  assert.equal(isRecordingGap(timeline,8),true)
  assert.equal(frameAt(data.frames,Date.parse(at(8))).url,'/frame-4')
  assert.equal(isRecordingGap(timeline,12),false)
})

test('LAN incidents and teacher pauses have separate lanes and do not imply missing frames', () => {
  const timeline = recordingTimeline(recording({frames:[0,3,6,9,12,15].map(t=>({at:at(t)})),
    interruptions:[{start:at(2),end:at(7),reason:'local_network_unconfirmed'}],
    pause_intervals:[{start:at(4),end:null}]}))
  assert.deepEqual(timeline.gaps,[])
  assert.deepEqual(timeline.segments,[{start:4,end:15,kind:'pause'},{start:2,end:7,kind:'network'}])
})

test('unrecorded beginning, missing frame batches and trailing gaps retain elapsed time', () => {
  const data = recording({ended_at:at(30),frames:[2,5,20].map(t=>({at:at(t)}))})
  const timeline = recordingTimeline(data)
  assert.equal(timeline.duration,30)
  assert.deepEqual(timeline.gaps,[{start:0,end:2,kind:'gap'},{start:8,end:20,kind:'gap'},{start:23,end:30,kind:'gap'}])
  assert.equal(frameAt(data.frames,Date.parse(at(1))),null)
  assert.equal(frameAt(data.frames,Date.parse(at(20))).at,at(20))
})

test('mixed playback uses clip durations and retains missing time', () => {
  const data = recording({frames:[
    {at:at(0)}, {at:at(0),video_ms:5000}, {at:at(5),video_ms:5000}, {at:at(13),video_ms:1500},
  ]})
  assert.deepEqual(recordingTimeline(data).gaps,[{start:10,end:13,kind:'gap'}])
  assert.equal(frameAt(data.frames, Date.parse(at(0))), data.frames[1])
  assert.equal(frameAt(data.frames, Date.parse(at(9.5))), data.frames[2])
  assert.equal(frameAt(data.frames, Date.parse(at(14))), data.frames[3])
})
