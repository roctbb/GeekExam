import test from 'node:test'
import assert from 'node:assert/strict'
import {codeDraftForCheck,submissionMode} from '../src/utils/submissionDraft.js'

const question={type:'code_input',check_type:'tests_then_ai',ui_config:{starter_code:'#include <iostream>\nint main() {}\n'},
  submission_config:{submission_modes:['code'],lang:'cpp',allowed_languages:['cpp']}}

test('checking an untouched C++17 editor saves its displayed source with the allowed code mode',()=>{
  const draft=codeDraftForCheck(question,null)
  assert.deepEqual(draft,{mode:'code',lang:'cpp',code:question.ui_config.starter_code})
  assert.ok(question.submission_config.submission_modes.includes(draft.mode))
})

test('existing and deliberately cleared code are preserved without replacing the starter',()=>{
  for(const code of ['int main(){return 0;}','']){
    const value={mode:'code',code,lang:'cpp',filename:'main.cpp'}
    const before=structuredClone(value)
    assert.deepEqual(codeDraftForCheck(question,value),value)
    assert.deepEqual(value,before)
  }
})

test('a sole code mode matches the visible editor without deleting other draft fields',()=>{
  const value={mode:'files',text:'Notes',files:[{upload_id:'saved-file'}]}
  const draft=codeDraftForCheck(question,value)
  assert.equal(submissionMode(question,value),'code')
  assert.equal(draft.mode,'code');assert.equal(draft.code,question.ui_config.starter_code)
  assert.deepEqual(draft.files,value.files);assert.equal(draft.text,value.text)
  assert.equal(value.mode,'files')
})

test('file, project, repository and text submissions are not converted into code',()=>{
  const q={...question,submission_config:{...question.submission_config,submission_modes:['files','code','project','repository','text']}}
  for(const mode of ['files','project','repository','text'])assert.equal(codeDraftForCheck(q,{mode}),null)
  assert.equal(codeDraftForCheck(q,null),null)
  assert.equal(codeDraftForCheck({type:'text_input'},null),null)
})

test('legacy code checkers keep the answer format they already accept',()=>{
  assert.deepEqual(codeDraftForCheck({type:'code_input',check_type:'checker',ui_config:{lang:'python',starter_code:'print(42)'}},null),
    {code:'print(42)',lang:'python'})
})
