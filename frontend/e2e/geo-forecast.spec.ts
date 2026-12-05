import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'

test('при переходе с desktop на 390 px карта Яны сохраняет узлы и подписи в кадре', async ({ page }) => {
  const directory = process.env.ZAVOZ_TEST_DIR
  if (!directory) throw new Error('ZAVOZ_TEST_DIR is required for local test credentials')
  const credentials = JSON.parse(await readFile(join(directory, 'roles.json'), 'utf8')) as Record<string, [string, string, string]>
  const token = Object.entries(credentials).find(([, [org, , role]]) => org === 'lorp' && role === 'dispatcher')?.[0]
  if (!token) throw new Error('LORP dispatcher test credential is missing')

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await page.getByLabel('Локальный токен', { exact: true }).fill(token)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  const map = page.getByRole('region', { name: 'Карта коридора', exact: true })
  const markers = map.locator('button.local-map-marker')
  await expect(markers).toHaveCount(3, { timeout: 20_000 })
  await expect(markers.last()).toBeVisible()
  await expect(markers).toHaveText(['Нижнеянск', 'Северный', 'Усть-Куйга'])
  await page.setViewportSize({ width: 390, height: 844 })

  const resized = () => map.getByTestId('corridor-map').evaluate(element => {
    const frame = element.getBoundingClientRect()
    const boxes = Array.from(element.querySelectorAll('button.local-map-marker'), marker => marker.getBoundingClientRect())
    const visible = boxes.length === 3 && boxes.every(box => box.width > 0 && box.height > 0
      && box.left >= frame.left && box.top >= frame.top
      && box.right <= frame.right && box.bottom <= frame.bottom)
    return {visible, frame: frame.toJSON(), markers: boxes.map(box => box.toJSON())}
  })
  await expect.poll(async () => (await resized()).visible, { timeout: 10_000 }).toBe(true).catch(async error => {
    console.log(JSON.stringify(await resized()))
    throw error
  })
  expect(await page.locator('body').evaluate(body => body.scrollWidth)).toBe(390)
})
