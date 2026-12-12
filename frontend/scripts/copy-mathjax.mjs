import { cp, mkdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'

const require = createRequire(import.meta.url)
const packagePath = require.resolve('mathjax/package.json')
const { version } = require(packagePath)
const target = new URL(`../public/assets/mathjax-${version}/`, import.meta.url)
await mkdir(target, { recursive: true })
await cp(dirname(packagePath), target, { recursive: true })
const fontPath = dirname(require.resolve('@mathjax/mathjax-newcm-font/package.json'))
const fontTarget = new URL('fonts/mathjax-newcm/', target)
await mkdir(fontTarget, { recursive: true })
for (const name of ['svg', 'svg.js', 'package.json']) {
  await cp(join(fontPath, name), new URL(name, fontTarget), { recursive: true })
}
