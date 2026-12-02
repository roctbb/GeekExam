// Socket progress is immediate; HTTP recovers missed events and loads the saved IO
// report while AI grading is still running. Neither transport may rewind progress.
export function createExecutionMonitor({fetchSnapshot, subscribe, snapshot, progress,
  error, terminal, interval = 3000}) {
  let closed = false, finished = false, timer = null, pending = null, again = false
  let executionId = null, sequence = -1, stopSocket = () => {}

  function update(value) {
    if (closed || finished || value.execution_id !== executionId || !Number.isInteger(value.sequence)
        || value.sequence < sequence) return
    sequence = value.sequence
    progress(value)
    if (['grading', 'publishing', 'completed', 'error'].includes(value.phase)) refresh()
  }

  function apply(value) {
    if (value.execution === null) {
      finished = true
      stopSocket()
      snapshot(null)
      return
    }
    const changed = executionId !== value.execution_id
    if (changed) { stopSocket(); executionId = value.execution_id; sequence = -1 }
    snapshot(value)
    error(null)
    const done = ['completed', 'error'].includes(value.state)
    if (done || value.sequence >= sequence) {
      sequence = value.sequence
      progress(value.progress || {phase: value.state})
    }
    if (done) {
      finished = true
      stopSocket()
      terminal(value)
    } else if (changed) {
      stopSocket = subscribe(value.subscription, update, refresh,
        () => { if (!closed && !finished) { error(new Error('socket')); refresh() } },
        async () => (await fetchSnapshot()).subscription)
    }
  }

  function refresh() {
    if (closed || finished) return Promise.resolve()
    clearTimeout(timer)
    if (pending) { again = true; return pending }
    pending = Promise.resolve().then(async () => {
      do {
        again = false
        try {
          const value = await fetchSnapshot()
          if (!closed && !finished) apply(value)
        } catch (failure) { if (!closed && !finished) error(failure) }
      } while (again && !closed && !finished)
    }).finally(() => {
      pending = null
      if (!closed && !finished) timer = setTimeout(refresh, interval)
    })
    return pending
  }

  return {
    start: refresh,
    stop() { closed = true; clearTimeout(timer); stopSocket() },
  }
}

export function executionProgressLabel(value = {}, includeCounts = true) {
  const phases = {queued:'В очереди на проверку',preparing:'Подготовка',compiling:'Компиляция',
    testing:'Проверка тестов',grading:'Оценка ИИ',publishing:'Сохранение результата',
    completed:'Проверка завершена',error:'Ошибка проверки'}
  const label = value.phase === 'testing' && Number.isInteger(value.current_test)
    ? `Выполняется тест №${value.current_test}` : phases[value.phase] || 'Проверяется'
  return label + (includeCounts && value.total > 0 && ['preparing','compiling','testing'].includes(value.phase)
    ? ` · завершено ${value.completed || 0} из ${value.total}` : '')
}
