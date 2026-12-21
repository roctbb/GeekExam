import { test, expect } from '@playwright/test'
import { mockPlatform } from './fixtures.mjs'

test('live view follows new frames and keeps the selected time in playback', async ({ page }) => {
  await mockPlatform(page, 'teacher')
  await page.clock.install()
  const at = seconds => new Date(Date.UTC(2026, 11, 4) + seconds * 1000).toISOString()
  const frame = seconds => ({ at: at(seconds), url: `/api/recording-frames/${seconds}` })
  const snapshot = {
    required: true, started_at: at(0), ended_at: at(8), finished_at: null,
    frames: [], interruptions: [], pauses: [], pause_intervals: [],
  }
  let recordingReads = 0
  const mediaReads = []
  await page.route('**/api/attempts/1/recording', route => {
    recordingReads++
    return route.fulfill({ json: snapshot })
  })
  await page.route('**/api/recording-frames/*', route => {
    mediaReads.push(new URL(route.request().url()).pathname)
    return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"/>' })
  })

  await page.goto('/admin/attempts/1/recording')
  const live = page.getByRole('button', { name: 'Прямой эфир' })
  const position = page.getByRole('slider', { name: 'Время записи' })
  const image = page.getByRole('img', { name: 'Сохранённый экран ученика' })
  await expect(live).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('Ждём первый кадр…')).toBeVisible()

  snapshot.frames.push(frame(3), frame(9))
  snapshot.ended_at = at(11)
  await page.clock.runFor(3100)
  await expect(image).toHaveAttribute('src', frame(9).url)
  await expect(position).toHaveValue('11')
  await expect.poll(() => mediaReads.slice()).toEqual([frame(9).url])

  snapshot.ended_at = at(14)
  await page.clock.runFor(3100)
  await expect(position).toHaveValue('14')
  expect(mediaReads).toEqual([frame(9).url])

  await position.fill('3')
  await expect(live).toHaveAttribute('aria-pressed', 'false')
  await expect(image).toHaveAttribute('src', frame(3).url)
  snapshot.frames.push(frame(15))
  snapshot.ended_at = at(16)
  await page.clock.runFor(3100)
  await expect(position).toHaveAttribute('max', '16')
  await expect(position).toHaveValue('3')
  await expect(image).toHaveAttribute('src', frame(3).url)

  await live.click()
  await expect(image).toHaveAttribute('src', frame(15).url)
  await expect(position).toHaveValue('16')
  snapshot.frames.push(frame(18))
  snapshot.finished_at = snapshot.ended_at = at(20)
  await page.clock.runFor(3100)
  await expect(live).toHaveCount(0)
  await expect(image).toHaveAttribute('src', frame(18).url)
  const finalReadCount = recordingReads
  await page.clock.runFor(10000)
  expect(recordingReads).toBe(finalReadCount)
})
