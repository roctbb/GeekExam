export async function mockPlatform(page, role = 'student') {
  const question = { id: 1, order: 0, title: 'Ответ на вопрос', body: 'Введите ответ.', type: 'text_input',
    max_points: 5, check_type: 'exact', check_config: { answer: '42', custom_setting: 'keep' },
    ui_config: {}, allow_intermediate_check: true }
  const state = {
    user: { id: 1, name: 'Пользователь', role },
    configReads: 0, fail: {}, saves: [], checks: 0, finishes: 0, reads: 0, testUpdates: [], onSave: null,
    questionReview: [], reviewQuestions: {}, wrongAnswers: {}, roomReads: 0,
    presence: { guard_configured: true, config: { enabled: true, require_guard: false, room_id: null, version: 0 } },
    test: { id: 1, editor_revision: 'v1', title: 'Проверочный тест', description: '', code: 'ABC', is_active: false, time_limit: null,
      attempt_count: 0, variants: [{ id: 1, title: 'Вариант 1', questions: [question] }] },
    attempt: { id: 1, test_id: 1, test_title: 'Проверочный тест', user_name: 'Ученик', variant_title: 'Вариант 1',
      started_at: '2026-10-10T12:00:00Z', finished_at: null, time_left: null, time_deadline_at: null,
      is_checked: false, total_points: null, max_points: 5, questions: [question], topic_summary: [],
      answers: [{ id: 1, question_id: 1, value: null, points: null, check_state: 'pending', check_comment: null }] },
  }
  // Exercise HTTP fallback without a real Socket.IO server.
  await page.route('**/socket.io/**', route => route.abort())
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method()
    const failure = state.fail[`${method} ${path}`]
    if (failure) { await route.fulfill({ status: failure.status || 503, json: failure }); return }
    const body = method === 'GET' ? null : request.postDataJSON()
    if (path === '/api/me') return route.fulfill({ json: state.user })
    if (path === '/api/join') return route.fulfill({ status: 201, json: { attempt_id: state.attempt.id } })
    if (path === '/api/answers/1' && method === 'PUT') {
      if (state.onSave && await state.onSave(route, body)) return
      state.saves.push(body.value)
      state.attempt.answers[0] = { ...state.attempt.answers[0], value: body.value, check_state: 'pending', points: null, check_comment: null }
      return route.fulfill({ json: { status: 'saved' } })
    }
    if (path === '/api/answers/1/check') {
      state.checks++
      Object.assign(state.attempt.answers[0], { check_state: 'intermediate', points: 5, check_comment: 'Верно' })
      return route.fulfill({ json: { status: 'checking' } })
    }
    if (path === '/api/answers/1/grade') {
      Object.assign(state.attempt.answers[0], { points: body.points, check_comment: body.comment, check_state: 'checked' })
      state.attempt.total_points = body.points
      state.attempt.is_checked = true
      state.attempt.topic_summary = [{ topic: 'Тема 1', points: body.points, max_points: 5, percent: body.points * 20 }]
      return route.fulfill({ json: { status: 'graded' } })
    }
    if (path === '/api/attempts/1/finish') {
      state.finishes++
      state.attempt.finished_at = new Date().toISOString()
      return route.fulfill({ json: { status: 'finished' } })
    }
    if (path === '/api/attempts/1/control') {
      const { id, strict_mode, recording_required, paused, manual_paused, classroom_paused, finished_at, time_left, time_deadline_at } = state.attempt
      return route.fulfill({ json: { id, strict_mode, recording_required, paused, manual_paused, classroom_paused, finished_at,
        time_left, time_deadline_at, recording_ready: !recording_required, server_time: new Date().toISOString() } })
    }
    if (path === '/api/attempts/1' || path === '/api/my-attempts/1/results') {
      state.reads++
      return route.fulfill({ json: { ...state.attempt, server_time: new Date().toISOString() } })
    }
    if (path === '/api/my-attempts' || path === '/api/tests/1/attempts') return route.fulfill({ json: [state.attempt] })
    if (path === '/api/tests/1/question-review') {
      return route.fulfill({ json: { title: state.test.title, question_review: state.questionReview } })
    }
    if (path === '/api/tests/1/presence/settings') return route.fulfill({ json: state.presence })
    if (path === '/api/tests/1/presence') {
      if (method === 'PUT') {
        state.presence.config = { ...body, version: body.version + 1 }
      }
      return route.fulfill({ json: { ...state.presence, attempts: [], server_time: new Date().toISOString() } })
    }
    if (path === '/api/presence/rooms') {
      state.roomReads++
      return route.fulfill({ json: { items: [{ id: 'room-a', name: 'Кабинет 409' }] } })
    }
    const reviewOrder = path.match(/^\/api\/tests\/1\/question-review\/(\d+)$/)?.[1]
    if (reviewOrder !== undefined) {
      return route.fulfill({ json: { questions: state.reviewQuestions[reviewOrder] || [] } })
    }
    const wrongAnswerQuestion = path.match(/^\/api\/tests\/1\/questions\/(\d+)\/wrong-answers$/)?.[1]
    if (wrongAnswerQuestion !== undefined) {
      const answers = state.wrongAnswers[wrongAnswerQuestion] || []
      return route.fulfill({ json: { answers, distinct_count: answers.length } })
    }
    if (path === '/api/tests') return route.fulfill({ json: [state.test] })
    if (path === '/api/test-groups') return route.fulfill({ json: [] })
    if (path === '/api/tests/1/activate' || path === '/api/tests/1/deactivate') {
      state.test.is_active = path.endsWith('/activate')
      if (!state.test.is_active) state.attempt.finished_at = new Date().toISOString()
      return route.fulfill({ json: { status: 'ok' } })
    }
    if (path === '/api/tests/1/extend-time') {
      if (body.expected_time_limit !== state.test.time_limit) {
        return route.fulfill({ status: 409, json: { error: 'Лимит времени уже изменён' } })
      }
      state.test.time_limit += body.minutes
      return route.fulfill({ json: state.test })
    }
    if (path === '/api/tests/1/code') { state.test.code = body.code.toUpperCase(); return route.fulfill({ json: { code: state.test.code } }) }
    if (path === '/api/tests/1/params' || (path === '/api/tests/1' && method === 'PUT')) {
      state.testUpdates.push(body)
      Object.assign(state.test, body)
      return route.fulfill({ json: state.test })
    }
    if (path === '/api/tests/1/questions/1/config') {
      state.configReads++
      return route.fulfill({ json: { editor_revision: state.test.editor_revision, check_config: question.check_config } })
    }
    if (path === '/api/tests/1' && new URL(request.url()).searchParams.get('view') === 'editor') {
      const editor = structuredClone(state.test)
      for (const variant of editor.variants) for (const item of variant.questions) delete item.check_config
      return route.fulfill({ json: editor })
    }
    if (path === '/api/tests/1') return route.fulfill({ json: state.test })
    return route.fulfill({ status: 404, json: { error: 'Unknown mock endpoint' } })
  })
  return state
}

export const userMenuButton = page => page.getByRole('button', { name: /^Меню пользователя:/ })

export async function openUserMenu(page) {
  const trigger = userMenuButton(page)
  if (await trigger.getAttribute('aria-expanded') !== 'true') await trigger.click()
  return page.getByRole('menu', { name: 'Меню пользователя' })
}

export async function switchTheme(page) {
  const menu = await openUserMenu(page)
  const theme = menu.getByRole('menuitem', { name: /Включить .* тему/ })
  await theme.click()
  await theme.press('Escape')
}
