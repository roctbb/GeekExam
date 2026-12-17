import test from 'node:test'
import assert from 'node:assert/strict'
import { joinDraft, sameFields, sameVariants, splitDraft } from '../src/utils/editorDraft.js'

test('editor drafts preserve lazy settings and store large settings separately from metadata', () => {
  const draft = { title: 'Test', editorRevision: 'v1', variants: [{ id: 1, title: 'A',
    questions: [{ id: 1, title: 'Code', check_config_text: 'x'.repeat(1_000_000) },
      { id: 2, title: 'Text', check_config_text: undefined }] }] }
  const rows = splitDraft(draft)
  assert.ok(JSON.stringify(rows.get('meta')).length < 200)
  const restored = joinDraft(structuredClone(rows))
  assert.deepEqual(restored, draft)
  restored.variants[0].questions[1].title = 'New'
  const changed = splitDraft(restored)
  assert.equal(sameFields(rows.get('0/0'), changed.get('0/0')), true)
  assert.equal(sameFields(rows.get('0/1'), changed.get('0/1')), false)
  assert.equal(sameVariants(restored.variants, draft.variants), false)
})

test('editor detects moved and removed questions and ignores identical reloaded drafts', () => {
  const variants = [{ title: 'A', questions: [{id:1}, {id:2}] }]
  const copy = structuredClone(variants)
  assert.equal(sameVariants(copy, variants), true)
  copy[0].questions.reverse()
  assert.equal(sameVariants(copy, variants), false)
  copy[0].questions.shift()
  assert.equal(sameVariants(copy, variants), false)
  assert.equal(joinDraft(new Map()), null)
})
