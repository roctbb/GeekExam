import axios from 'axios'
import { proveInClassroom, waitForGuardPolicy } from './utils/autoDeviceBinding'
import { screenCapture } from './utils/screenCapture'

const api = axios.create({ baseURL: '/api', withCredentials: true, timeout: 15000 })

// Cache payloads in this tab only; the server rechecks authorization on every GET.
const snapshots = new Map()
const snapshotKey = config => JSON.stringify([config.baseURL, config.url, config.params || {}])
api.interceptors.request.use(config => {
  if (screenCapture.state.token && !config.headers['X-Screen-Token']) config.headers['X-Screen-Token'] = screenCapture.state.token
  if (config.url?.includes('logout') || config.url?.includes('/auth/')) snapshots.clear()
  if (config.method === 'get') {
    const cached = snapshots.get(snapshotKey(config))
    if (cached) config.headers['If-None-Match'] = cached.etag
    config.validateStatus = status => (status >= 200 && status < 300) || status === 304
  }
  return config
})
api.interceptors.response.use(response => {
  const key = snapshotKey(response.config)
  if (response.status === 304) {
    const cached = snapshots.get(key)
    if (!cached) throw Error('Missing local snapshot')
    return { ...response, status: 200, data: structuredClone(cached.data) }
  }
  const etag = response.headers?.etag
  if (!response.config.skipSnapshot && response.config.method === 'get' && etag && response.data && typeof response.data === 'object' && !(response.data instanceof Blob)) {
    if (snapshots.size >= 24) snapshots.delete(snapshots.keys().next().value)
    snapshots.set(key, { etag, data: structuredClone(response.data) })
  }
  return response
}, error => { if (error.response?.status === 401 || error.response?.status === 403) snapshots.clear(); return Promise.reject(error) })

api.interceptors.response.use(
  r => r,
  async err => {
    const response = err.response
    // Downloads use responseType=blob, including when the server sends a JSON challenge.
    if (response?.data instanceof Blob && response.data.type.includes('application/json')) {
      response.data = JSON.parse(await response.data.text())
    }
    if (response?.status === 428 && response.data?.guard_proof && !err.config.headers['X-Guard-Ticket']) {
      const proof = await proveInClassroom(response.data.guard_proof)
      err.config.headers['X-Guard-Ticket'] = proof.guard_ticket
      err.config.headers['X-Guard-Proofs'] = proof.proof_ids.join(',')
      return waitForGuardPolicy(() => api.request(err.config))
    }
    if (err.response?.status === 401) {
      window.location.href = '/auth/login?next=' + encodeURIComponent(window.location.pathname)
    }
    if (response?.status === 403 && response.data?.error_code === 'guard_authorization_required') {
      window.dispatchEvent(new CustomEvent('geekexam:guard-denied', { detail: err }))
    }
    if (response?.status === 423) window.dispatchEvent(new CustomEvent('geekexam:attempt-blocked', { detail: err }))
    return Promise.reject(err)
  }
)

screenCapture.configure({
  upload: (id, token, blob) => api.post(`/screen-sessions/${id}/frames`, blob, {
    headers: { 'Content-Type': blob.type, 'X-Screen-Token': token }, timeout: 10000,
  }),
  report: (id, token, reason) => api.post(`/screen-sessions/${id}/stop`, { reason }, { headers: { 'X-Screen-Token': token } }),
})

export default {
  me: () => api.get('/me'),
  logout: () => api.get('/auth/logout', { baseURL: '' }),
  // Tests (teacher)
  getTests: () => api.get('/tests'),
  getTestGroups: () => api.get('/test-groups'),
  createTestGroup: (name) => api.post('/test-groups', { name }),
  renameTestGroup: (id, name) => api.put(`/test-groups/${id}`, { name }),
  deleteTestGroup: (id) => api.delete(`/test-groups/${id}`),
  moveTestToGroup: (id, groupId) => api.put(`/tests/${id}/group`, { group_id: groupId }),
  createTest: (data) => api.post('/tests', data),
  getTest: (id) => api.get(`/tests/${id}`),
  editor: id => api.get(`/tests/${id}`, { params: { view: 'editor' } }),
  questionConfig: (id, qid) => api.get(`/tests/${id}/questions/${qid}/config`, { skipSnapshot: true }),
  getTestPreview: id => api.get(`/tests/${id}`, { params: { view: 'preview' } }),
  getTestOverview: (id) => api.get(`/tests/${id}`, { params: { view: 'overview' } }),
  updateTest: (id, data) => api.put(`/tests/${id}`, data),
  updateTestParams: (id, data) => api.put(`/tests/${id}/params`, data),
  deleteTest: (id) => api.delete(`/tests/${id}`),
  activateTest: (id) => api.post(`/tests/${id}/activate`),
  deactivateTest: (id) => api.post(`/tests/${id}/deactivate`),
  extendTestTime: (id, timeLimit, minutes = 15) => api.post(`/tests/${id}/extend-time`, { minutes, expected_time_limit: timeLimit }),
  setTestCode: (id, code) => api.put(`/tests/${id}/code`, { code }),
  getTestAttempts: (id) => api.get(`/tests/${id}/attempts`),
  pauseAttempt: (id, paused) => api.post(`/attempts/${id}/pause`, { paused }),
  pauseTest: (id, paused) => api.post(`/tests/${id}/pause`, { paused }),
  attemptControl: id => api.get(`/attempts/${id}/control`),
  startScreen: id => api.post(`/attempts/${id}/screen/start`),
  recording: (id, signal) => api.get(`/attempts/${id}/recording`, { signal }),
  getQuestionReviewSummary: (id) => api.get(`/tests/${id}/question-review`),
  getQuestionReview: (testId, order, signal) => api.get(`/tests/${testId}/question-review/${order}`, { signal }),
  getPresence: id => api.get(`/tests/${id}/presence`),
  getPresenceSettings: id => api.get(`/tests/${id}/presence/settings`),
  configurePresence: (id, data) => api.put(`/tests/${id}/presence`, data),
  getPresenceRooms: () => api.get('/presence/rooms'),
  getPresenceCandidates: id => api.get(`/attempts/${id}/presence/candidates`),
  bindPresence: (id, data) => api.post(`/attempts/${id}/presence/binding`, data),
  getPresenceEvents: id => api.get(`/attempts/${id}/presence/events`),
  reviewPresenceEvent: (id, note) => api.post(`/presence/events/${id}/review`, { note }),
  registerPresence: (id, data) => api.post(`/attempts/${id}/presence/clients`, data, { timeout: 8000 }),
  heartbeat: (id, data) => api.post(`/attempts/${id}/presence/heartbeat`, data, { timeout: 8000 }),
  startDeviceProof: (id,data) => api.post(`/attempts/${id}/presence/auto/start`,data,{timeout:10000}),
  finishDeviceProof: (id,data) => api.post(`/attempts/${id}/presence/auto/finish`,data,{timeout:10000}),
  getWrongAnswers: (testId, questionId, signal) => api.get(`/tests/${testId}/questions/${questionId}/wrong-answers`, {
    signal, params: { include_skipped: 0 },
  }),
  previewCheck: (id, value) => api.post(`/questions/${id}/preview-check`, { value }),
  previewFiles: () => api.get('/preview/files'),
  uploadPreviewFile: file => {const data=new FormData();data.append('file',file);return api.post('/preview/files',data,{timeout:120000})},
  // Attempts
  joinTest: (code, proof = {}) => api.post('/join', { code, ...proof }),
  getAttempt: (id, revision) => api.get(`/attempts/${id}`, {
    headers: revision ? { 'X-Attempt-Revision': revision } : {},
  }),
  deleteAttempt: (id) => api.delete(`/attempts/${id}`),
  finishAttempt: (id) => api.post(`/attempts/${id}/finish`),
  recheckAttempt: (id) => api.post(`/attempts/${id}/recheck`),
  myAttempts: () => api.get('/my-attempts'),
  myAttemptResults: (id) => api.get(`/my-attempts/${id}/results`),
  // Answers
  saveAnswer: (id, value, revision) => api.put(`/answers/${id}`, { value, value_revision: revision }),
  checkAnswer: (id) => api.post(`/answers/${id}/check`),
  recheckAnswer: (id) => api.post(`/answers/${id}/recheck`),
  gradeAnswer: (id, points, comment) => api.put(`/answers/${id}/grade`, { points, comment }),
  execution: id => api.get(`/answers/${id}/execution`),
  executionRun: id => api.get(`/executions/${id}`),
  executionHistory: (id, page = 1) => api.get(`/answers/${id}/executions`, { params: { page } }),
  publicTests: url => api.get(url, { baseURL: '' }),
  answerFiles: id => api.get(`/answers/${id}/files`),
  uploadAnswerFile: (id, file) => {const data=new FormData();data.append('file',file);return api.post(`/answers/${id}/files`,data,{timeout:120000})},
  download: url => api.get(url, { baseURL: '', responseType: 'blob' }),
  taskFiles: url => api.get(url, {baseURL:''}),
  questionFiles: id => api.get(`/questions/${id}/files`),
  uploadQuestionFile: (id,data) => api.post(`/questions/${id}/files`,data,{timeout:120000}),
  updateQuestionFile: (id,file,data) => api.patch(`/questions/${id}/files/${file}`,data),
  deleteQuestionFile: (id,file) => api.delete(`/questions/${id}/files/${file}`),
}
