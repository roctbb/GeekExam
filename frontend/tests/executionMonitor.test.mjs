import test from 'node:test'
import assert from 'node:assert/strict'
import {createExecutionMonitor,executionProgressLabel} from '../src/utils/executionMonitor.js'

const settled=async()=>{for(let i=0;i<20;i++)await Promise.resolve()}
function fixture(fetchSnapshot) {
  const snapshots=[],updates=[],failures=[],terminals=[]
  let handlers,stops=0
  const monitor=createExecutionMonitor({fetchSnapshot,interval:3000,
    subscribe:(...values)=>{handlers=values;return()=>stops++},
    snapshot:value=>snapshots.push(value),progress:value=>updates.push(value),
    error:value=>failures.push(value),terminal:value=>terminals.push(value)})
  return {monitor,snapshots,updates,failures,terminals,get handlers(){return handlers},get stops(){return stops}}
}
const snapshot=(phase,sequence=0,extra={})=>({execution_id:'run',sequence,
  state:phase==='completed'?'completed':'running',progress:{phase,completed:0,total:5},
  subscription:{execution_id:'run'},...extra})

test('HTTP recovers progress and final skipped report with no WebSocket events',async t=>{
  t.mock.timers.enable({apis:['setTimeout']})
  let value=snapshot('queued')
  const f=fixture(async()=>value)
  try{
    await f.monitor.start()
    assert.equal(f.updates.at(-1).phase,'queued')
    value=snapshot('testing',3,{progress:{phase:'testing',current_test:4,completed:1,total:5}})
    t.mock.timers.tick(3000);await settled()
    assert.equal(f.updates.at(-1).current_test,4)
    value=snapshot('completed',4,{report:{tests:[{number:4,verdict:'wrong_answer'},{number:1,verdict:'skipped'}]}})
    t.mock.timers.tick(3000);await settled()
    assert.equal(f.terminals.length,1)
    assert.equal(f.snapshots.at(-1).report.tests[1].verdict,'skipped')
    const count=f.snapshots.length
    t.mock.timers.tick(9000);await settled()
    assert.equal(f.snapshots.length,count)
    assert.equal(f.stops,1)
  }finally{f.monitor.stop()}
})

test('socket test number is not rewound by an older HTTP callback snapshot',async()=>{
  const f=fixture(async()=>snapshot('queued',1))
  try{
    await f.monitor.start()
    f.handlers[1]({execution_id:'run',sequence:8,phase:'testing',current_test:2,completed:0,total:5})
    await f.handlers[3]() // Disconnect requests an authoritative fallback snapshot.
    await settled()
    assert.equal(f.updates.at(-1).current_test,2)
    assert.equal(f.updates.at(-1).sequence,8)
  }finally{f.monitor.stop()}
})

test('grading loads the saved IO report before AI finishes and later accepts terminal HTTP state',async()=>{
  let value=snapshot('testing',1)
  const f=fixture(async()=>value)
  try{
    await f.monitor.start()
    value=snapshot('grading',2,{report:{passed:0,total:5,tests:[{verdict:'skipped'}]}})
    f.handlers[1]({execution_id:'run',sequence:2,phase:'grading'})
    await settled()
    assert.equal(f.snapshots.at(-1).report.total,5)
    assert.equal(f.terminals.length,0)
    // Completion may be newer than the last coalesced progress callback sequence.
    value=snapshot('completed',1)
    f.handlers[2]()
    await settled()
    assert.equal(f.updates.at(-1).phase,'completed')
    assert.equal(f.terminals.length,1)
  }finally{f.monitor.stop()}
})

test('unmount ignores an in-flight response and retries recover a transient HTTP failure',async t=>{
  t.mock.timers.enable({apis:['setTimeout']})
  let resolve
  const f=fixture(()=>new Promise(yes=>{resolve=yes}))
  const loading=f.monitor.start();await settled();f.monitor.stop()
  resolve(snapshot('completed'));await loading
  assert.equal(f.snapshots.length,0);assert.equal(f.terminals.length,0)
  let requests=0
  const retry=fixture(async()=>{if(++requests===1)throw Error('offline');return snapshot('queued')})
  try{
    await retry.monitor.start()
    assert.equal(retry.failures.length,1)
    t.mock.timers.tick(3000);await settled()
    assert.equal(retry.snapshots.length,1)
  }finally{retry.monitor.stop()}
})

test('status labels distinguish compilation, actual test number and completed count',()=>{
  assert.equal(executionProgressLabel({phase:'queued'}),'В очереди на проверку')
  assert.match(executionProgressLabel({phase:'compiling',total:5,completed:0}),/^Компиляция/)
  assert.equal(executionProgressLabel({phase:'testing',current_test:4,completed:1,total:5}),
    'Выполняется тест №4 · завершено 1 из 5')
  assert.equal(executionProgressLabel({phase:'grading'}),'Оценка ИИ')
})
