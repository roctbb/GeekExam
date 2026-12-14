import { proveInClassroom, waitForGuardPolicy } from './autoDeviceBinding.js'

export class JoinChanged extends Error {
  constructor(data) {
    super('Условия входа изменились. Введите код заново.')
    this.attemptId = data.attempt_id
  }
}

// The LAN agent confirms the authorized device. Consuming the proof in Exam
// also installs a three-minute Guard restriction, so defer that until capture.
export function createRecordingJoin(initial, join, { now = Date.now, prove = proveInClassroom } = {}) {
  let challenge = initial, issued = now(), proof, checked, recording

  async function checkNetwork() {
    proof = null
    if (!challenge || now() - issued >= 20000) {
      issued = now()
      const { data } = await join()
      if (!data.record_screen_required || !data.guard_proof) throw new JoinChanged(data)
      challenge = data.guard_proof
    }
    const current = challenge
    challenge = null
    checked = now()
    proof = await prove(current, { requireReceipt: true })
  }

  async function prepare(checkCapture = () => {}) {
    // A slow picker can outlive the 45 s ticket or the 20 s LAN observation.
    // Retry an upload with its existing token, never reserve the device twice.
    if (recording) return recording
    if (!proof || now() - checked >= 8000 || now() - issued >= 30000) await checkNetwork()
    const { data } = await waitForGuardPolicy(() => {
      checkCapture()
      return join(proof)
    })
    if (!data.screen_recording) throw new JoinChanged(data)
    recording = data.screen_recording
    return recording
  }
  return { checkNetwork, prepare, needsNetwork: () => !proof }
}
