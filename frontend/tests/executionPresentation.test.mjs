import test from 'node:test'
import assert from 'node:assert/strict'
import {executionPresentation, executionIsActive} from '../src/utils/executionPresentation.js'

const completed = {state:'completed',progress:{phase:'completed'}}

test('a submitted request immediately owns one queued status, even with an older completed run',()=>{
  const display=executionPresentation({run:completed,result:{check_state:'intermediate',points:4},requestPending:true})
  assert.deepEqual(display.progress,{phase:'queued'})
  assert.equal(display.showResult,false)
})

test('worker progress replaces generic answer checking and supports the actual test number',()=>{
  const progress={phase:'testing',current_test:3,completed:2,total:5}
  const display=executionPresentation({run:{state:'running'},progress,result:{check_state:'checking'}})
  assert.deepEqual(display.progress,progress)
  assert.equal(display.showResult,false)
})

test('opening a report moves progress and results out of the background toolbar',()=>{
  assert.deepEqual(executionPresentation({run:{state:'running'},progress:{phase:'compiling'},dialogOpen:true}),
    {progress:null,showResult:false})
  assert.deepEqual(executionPresentation({run:completed,result:{check_state:'intermediate',points:4},dialogOpen:true}),
    {progress:null,showResult:false})
})

test('a completed result has one summary without a generic completed progress label',()=>{
  const display=executionPresentation({run:completed,result:{check_state:'intermediate',points:2.5}})
  assert.deepEqual(display,{progress:null,showResult:true})
  assert.equal(executionIsActive(completed.progress),false)
  assert.equal(executionIsActive({phase:'error'}),false)
})

test('editing the answer hides the old summary while preserving its historical run',()=>{
  assert.deepEqual(executionPresentation({run:completed,result:{check_state:'pending',points:null}}),
    {progress:null,showResult:false})
})

test('the first queued submission and errors remain visible without an execution id',()=>{
  assert.deepEqual(executionPresentation({checkState:'checking'}),{progress:{phase:'queued'},showResult:false})
  assert.deepEqual(executionPresentation({checkState:'error'}),{progress:null,showResult:true})
  assert.deepEqual(executionPresentation({checkState:'pending'}),{progress:null,showResult:false})
})
