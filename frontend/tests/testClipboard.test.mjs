import test from 'node:test'
import assert from 'node:assert/strict'
import {copyTestInput} from '../src/utils/testClipboard.js'

test('copy preserves all input whitespace, Unicode, trailing newlines and empty input',async()=>{
  for(const text of ['  2\n3\t4\r\nПример\n','']){
    let copied
    await copyTestInput({type:'inline',text},{clipboard:{writeText:async value=>{copied=value}}})
    assert.equal(copied,text)
  }
})

test('large input is copied completely from its authenticated artifact, never from an excerpt',async()=>{
  const text='  строка\n'.repeat(20000),events=[]
  class Item{constructor(values){this.values=values}}
  const clipboard={write:async items=>{events.push('write');const blob=await items[0].values['text/plain'];assert.equal(await blob.text(),text)}}
  await copyTestInput({type:'blob',download_url:'/api/executions/run/artifacts/id'},
    {clipboard,ClipboardItem:Item,origin:'https://exam.test',load:async path=>{events.push('load');assert.equal(path,'/api/executions/run/artifacts/id');return new Blob([text])}})
  assert.deepEqual(events,['write','load'])
})

test('browsers without ClipboardItem use the complete downloaded text',async()=>{
  let copied
  await copyTestInput({type:'blob',download_url:'/api/file'},
    {clipboard:{writeText:async text=>{copied=text}},ClipboardItem:null,origin:'https://exam.test',load:async()=>new Blob(['1\n2\n'])})
  assert.equal(copied,'1\n2\n')
})

test('missing private fields and foreign download addresses cannot initiate a copy',async()=>{
  let called=false
  const options={clipboard:{writeText:async()=>{called=true}},origin:'https://exam.test',load:()=>{called=true}}
  await assert.rejects(copyTestInput(null,options))
  await assert.rejects(copyTestInput({type:'blob',download_url:'https://elsewhere.test/api/file'},options))
  assert.equal(called,false)
})
