import test from 'node:test'
import assert from 'node:assert/strict'
import { proveInClassroom } from '../src/utils/autoDeviceBinding.js'
import { createRecordingJoin } from '../src/utils/recordingJoin.js'

const challenge = {ticket:'initial',items:[{id:'one',url:'https://example.test/v1/browser-proof',token:'local'}]}

test('LAN step requires an explicit Guard receipt for the current challenge', async () => {
  for (const receipt of [null, {}, {state:'proved',id:'other'}, {state:'failed',id:'one'}]) {
    const fetchLocal = async () => ({ok:true,json:async () => receipt})
    await assert.rejects(proveInClassroom(challenge, {requireReceipt:true,fetchLocal}), /Guard не подтвердил/)
  }
  const fetchLocal = async () => ({ok:true,json:async () => ({id:'one',state:'proved'})})
  assert.deepEqual(await proveInClassroom(challenge,{requireReceipt:true,fetchLocal}),{guard_ticket:'initial',proof_ids:['one']})
})

test('reload before sharing does not consume any proof, slow pickers refresh LAN, failed uploads reuse the reservation', async () => {
  let clock = 0
  const consumed = [], verified = []
  async function join(proof) {
    if (!proof) return {data:{record_screen_required:true, guard_proof:{...challenge,ticket:'renewed'}}}
    consumed.push(proof.guard_ticket)
    return {data:{screen_recording:{id:'s',token:'secret'}}}
  }
  const options = {now:() => clock, prove:async ({ticket},{requireReceipt}) => {
    assert.ok(requireReceipt)
    verified.push(ticket)
    return {guard_ticket:ticket,proof_ids:['one']}
  }}
  await createRecordingJoin(challenge, join, options).checkNetwork()
  const next = createRecordingJoin({...challenge,ticket:'reloaded'}, join, options)
  await next.checkNetwork()
  assert.deepEqual(consumed,[])
  clock += 60000
  const session = await next.prepare()
  assert.equal(session.id,'s')
  assert.equal(session,await next.prepare())
  assert.deepEqual(verified,['initial','reloaded','renewed'])
  assert.deepEqual(consumed,['renewed'])
})

test('lost LAN receipt blocks preparation even if the screen is available', async () => {
  let clock = 0, calls = 0
  const flow = createRecordingJoin(challenge, async proof => {
    assert.equal(proof,undefined)
    return {data:{record_screen_required:true,guard_proof:challenge}}
  }, {now:()=>clock, prove:async () => {
    if (calls++) throw Error('LAN denied')
    return {guard_ticket:'initial',proof_ids:['one']}
  }})
  await flow.checkNetwork()
  clock += 10000
  await assert.rejects(flow.prepare(),/LAN denied/)
  assert.ok(flow.needsNetwork())
})

test('a capture cancelled during LAN renewal cannot request a restriction', async () => {
  let clock = 0, renewed = false
  const flow = createRecordingJoin(challenge, async proof => {
    assert.equal(proof,undefined)
    renewed = true
    return {data:{record_screen_required:true, guard_proof:challenge}}
  }, {now:()=>clock, prove:async () => ({guard_ticket:'fresh',proof_ids:['one']})})
  await flow.checkNetwork()
  clock += 60000
  await assert.rejects(flow.prepare(() => { throw Error('stopped') }),/stopped/)
  assert.ok(renewed)
})
