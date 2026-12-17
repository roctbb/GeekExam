import { parseApiDate } from './dates.js'

export const milliseconds = value => parseApiDate(value)?.getTime() ?? null

export function recordingTimeline(data) {
  if (!data) return {start:0, duration:0, gaps:[], segments:[]}
  const start = milliseconds(data.started_at) ?? 0
  const end = milliseconds(data.ended_at) ?? start
  const duration = Math.max(0, (end-start)/1000)
  const interval = (data.interval_ms || 3000)/1000
  const offset = value => ((milliseconds(value) ?? end)-start)/1000
  const segment = (from, to, kind) => ({start:Math.max(0, from),end:Math.min(duration, to),kind})
  const gaps = [], network = []
  for (const event of data.interruptions || []) {
    const lane = event.reason === 'local_network_unconfirmed' ? network : gaps
    lane.push(segment(offset(event.start), offset(event.end), lane === gaps ? 'gap' : 'network'))
  }
  const frames = data.frames || []
  if (frames.length) {
    if (offset(frames[0].at) > 0) gaps.push(segment(0,offset(frames[0].at),'gap'))
    for (let i=0; i<frames.length; i++) {
      const last = offset(frames[i].at), next = i+1 < frames.length ? offset(frames[i+1].at) : duration
      if (frames[i].video_ms) {
        const until = last + frames[i].video_ms/1000
        if (next-until > 1) gaps.push(segment(until,next,'gap'))
      } else if (next-last > interval*2) gaps.push(segment(last+interval,next,'gap'))
    }
  } else gaps.push(segment(0,duration,'gap'))
  const merged = []
  for (const gap of gaps.filter(g=>g.end>g.start).sort((a,b)=>a.start-b.start)) {
    const previous = merged.at(-1)
    if (previous && gap.start <= previous.end) previous.end = Math.max(previous.end,gap.end)
    else merged.push({...gap})
  }
  const pauses = (data.pause_intervals || []).map(p=>segment(offset(p.start),offset(p.end),'pause'))
  return {start,duration,gaps:merged,segments:[...pauses,...network,...merged].filter(s=>s.end>s.start)}
}

export function frameIndexAt(frames, at) {
  let low=0, high=frames.length-1, found=-1
  while (low<=high) {
    const mid=(low+high)>>1
    if (milliseconds(frames[mid].at)<=at) {found=mid;low=mid+1} else high=mid-1
  }
  return found
}

export function frameAt(frames, at) {
  return frames[frameIndexAt(frames, at)] || null
}

export function isRecordingGap(timeline, seconds) {
  return timeline.gaps.some(g=>seconds>=g.start && seconds<g.end)
}
