export function allowedSubmissionModes(question) {
  const config = question.submission_config || question.check_config || {}
  return [...new Set(config.submission_modes || [question.type === 'code_input' ? 'code' : 'text'])]
}

export function submissionMode(question, value = {}, readonly = false) {
  const modes = allowedSubmissionModes(question)
  if (!readonly && modes.length === 1) return modes[0]
  return value.mode || (typeof value.code === 'string' ? 'code' : modes[0])
}

// Checking an untouched editor must submit exactly the code it displays. Merely
// opening the question still leaves its answer blank until the student acts.
export function codeDraftForCheck(question, value) {
  const current = value || {}
  const native = !!question.submission_config
  if (native ? submissionMode(question, current) !== 'code' : question.type !== 'code_input') return null
  const config = question.submission_config || question.check_config || {}
  const draft = {...current,
    code: current.code ?? question.ui_config?.starter_code ?? '',
    lang: current.lang || config.lang || question.ui_config?.lang || (question.type === 'code_input' ? 'python' : 'text')}
  if (native) draft.mode = 'code'
  return draft
}
