import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createLiveRefresh } from '../src/utils/liveRefresh.js'

class Socket extends EventEmitter {
  connected = false
  connect() { this.connected = true; this.emit('connect') }
  disconnect() { this.connected = false }
}
const settled = async () => { for (let i = 0; i < 12; i++) await Promise.resolve() }
function deferred() {
  let resolve
  const promise = new Promise(yes => { resolve = yes })
  return { promise, resolve }
}

test('join acknowledgement and reconnect recover missed completion events', async () => {
  const socket = new Socket(), snapshots = []
  let version = 0, joinReply
  socket.on('join', (_, reply) => { joinReply = reply })
  const live = createLiveRefresh({ socket, room: 'attempt_1', fetchSnapshot: async () => version,
    applySnapshot: value => snapshots.push(value), shouldPoll: () => false })
  try {
    await live.start()
    version = 1 // Completion occurred before joining the room: no event arrives.
    joinReply({ status: 'joined' })
    await settled()
    assert.equal(snapshots.at(-1), 1)
    socket.disconnect()
    version = 2 // Another result was missed during disconnect.
    socket.connect()
    await settled()
    assert.equal(snapshots.at(-1), 2)
  } finally { live.stop() }
})

test('an event during an HTTP request discards its stale snapshot and fetches again', async () => {
  const socket = new Socket(), old = deferred(), snapshots = []
  let requests = 0
  const live = createLiveRefresh({ socket, room: 'attempt_1', shouldPoll: () => false,
    fetchSnapshot: () => ++requests === 1 ? old.promise : Promise.resolve('checked'),
    applySnapshot: value => snapshots.push(value) })
  try {
    const loading = live.start()
    await settled()
    socket.emit('attempt_checked')
    old.resolve('checking')
    await loading
    assert.deepEqual(snapshots, ['checked'])
    assert.equal(requests, 2)
  } finally { live.stop() }
})

test('polling recovers missing socket events and stops once complete', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const socket = new Socket()
  let complete = false, requests = 0, snapshot
  const live = createLiveRefresh({ socket, room: 'attempt_1', interval: 5000,
    fetchSnapshot: async () => { requests++; return complete },
    applySnapshot: value => { snapshot = value }, shouldPoll: () => !snapshot })
  try {
    await live.start()
    complete = true
    t.mock.timers.tick(5000)
    await settled()
    assert.equal(snapshot, true)
    const done = requests
    t.mock.timers.tick(15000)
    await settled()
    assert.equal(requests, done)
  } finally { live.stop() }
})

test('intermediate payload is delivered before fetching the ungraded HTTP snapshot', async () => {
  const socket = new Socket(), updates = []
  const payload = { question_id: 1, check_state: 'intermediate', points: 5, checked_value: { text: '42' } }
  const live = createLiveRefresh({ socket, room: 'attempt_1', shouldPoll: () => false,
    fetchSnapshot: async () => 'pending', applySnapshot: state => updates.push(['snapshot', state]),
    applyAnswerUpdate: result => updates.push(['result', result]) })
  try {
    await live.start()
    updates.length = 0
    socket.emit('answer_checked', payload)
    await settled()
    assert.deepEqual(updates, [['result', payload], ['snapshot', 'pending']])
    live.stop()
    socket.emit('answer_checked', payload)
    assert.equal(updates.length, 2)
    assert.equal(socket.listenerCount('answer_checked'), 0)
  } finally { live.stop() }
})

test('unmount ignores a late response and removes socket/window listeners', async () => {
  const socket = new Socket(), response = deferred(), snapshots = []
  const network = new EventTarget(), page = new EventTarget()
  const live = createLiveRefresh({ socket, room: 'attempt_1', network, page,
    fetchSnapshot: () => response.promise, applySnapshot: value => snapshots.push(value) })
  const loading = live.start()
  await settled()
  live.stop()
  response.resolve('late')
  await loading
  socket.emit('answer_checked')
  network.dispatchEvent(new Event('online'))
  page.dispatchEvent(new Event('visibilitychange'))
  assert.deepEqual(snapshots, [])
  assert.equal(socket.listenerCount('connect'), 0)
  assert.equal(socket.listenerCount('attempt_checked'), 0)
})

// Native execution status is event driven, including recovery from errors.
test('execution creation refreshes without a polling timer after a failed snapshot', async t => {
  t.mock.timers.enable({apis:['setTimeout']})
  const socket=new Socket(),snapshots=[]
  let requests=0,failed=true
  const live=createLiveRefresh({socket,room:'attempt_1',shouldPoll:()=>false,pollOnError:false,
    fetchSnapshot:async()=>{requests++;if(failed)throw new Error('offline');return 'new execution'},
    applySnapshot:data=>snapshots.push(data)})
  try {
    await live.start();const before=requests
    t.mock.timers.tick(60000);await settled();assert.equal(requests,before)
    failed=false;socket.emit('execution_created');await settled()
    assert.deepEqual(snapshots,['new execution'])
    live.stop();assert.equal(socket.listenerCount('execution_created'),0)
  } finally {live.stop()}
})


test('subscription before the initial snapshot merges events, recovers a disconnect and ignores obsolete acknowledgements', async () => {
  const socket = new Socket(), replies = [], results = []
  socket.on('join', (_, reply) => replies.push(reply))
  let calls = 0
  const live = createLiveRefresh({ socket, room: 'test_3', subscribeFirst: true, shouldPoll: () => false,
    fetchSnapshot: async () => ++calls, applySnapshot: value => results.push(value) })
  try {
    live.start()
    await settled()
    assert.equal(calls, 0)
    replies[0]({ status: 'joined' })
    await settled()
    assert.deepEqual(results, [1])
    for (let i = 0; i < 30; i++) socket.emit('attempt_checked')
    await settled()
    assert.deepEqual(results, [1, 2])
    socket.emit('disconnect')
    socket.connect()
    replies[0]({ status: 'joined' })
    replies[1]({ status: 'joined' })
    await settled()
    assert.deepEqual(results, [1, 2, 3])
  } finally { live.stop() }
})

test('slow acknowledgement allows HTTP first paint and reconciles events missed before the join', async () => {
  let ack, version = 1
  const socket = new Socket(), results = []
  socket.on('join', (_, reply) => { ack = reply })
  const live = createLiveRefresh({ socket, room: 'user_5', subscribeFirst: true, shouldPoll: () => false,
    fetchSnapshot: async () => version, applySnapshot: value => results.push(value) })
  try {
    live.start()
    await new Promise(resolve => setTimeout(resolve, 220))
    assert.deepEqual(results, [1])
    version++
    ack({ status: 'joined' })
    await settled()
    assert.deepEqual(results, [1, 2])
  } finally { live.stop() }
})

test('Guard join waits for the proof acknowledgement and reuses an existing snapshot', async () => {
  const socket = new Socket(), calls = []
  let accept
  socket.on('join', ({ guard }, reply) => {
    if (!guard) reply({ guard_proof: {} })
    else accept = reply
  })
  const live = createLiveRefresh({ socket, room: 'attempt_1', shouldPoll: () => true,
    proveSocket: async () => ({ guard_ticket: 'ticket', proof_ids: ['id'] }),
    fetchSnapshot: async conditional => calls.push(conditional), applySnapshot: () => {} })
  try {
    live.start({ hasSnapshot: true })
    await settled()
    assert.deepEqual(calls, [])
    accept({ status: 'joined' })
    await settled()
    assert.deepEqual(calls, [true])
  } finally { live.stop() }
})
