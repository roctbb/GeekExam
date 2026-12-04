export function executionIsActive(progress) {
  return !!progress && !['completed', 'error'].includes(progress.phase)
}

// The toolbar owns the current status. An open report takes over that display;
// the pipeline only navigates runs and never adds another animated indicator.
export function executionPresentation({run, progress, result, checkState, requestPending, dialogOpen}) {
  const state = result?.check_state || checkState
  const current = requestPending ? {phase: 'queued'}
    : run ? progress || run.progress || {phase: run.state}
      : state === 'checking' ? {phase: 'queued'} : null
  const active = executionIsActive(current)
  return {
    progress: !dialogOpen && active ? current : null,
    showResult: !dialogOpen && !requestPending && !active && ['intermediate', 'checked', 'error'].includes(state),
  }
}
