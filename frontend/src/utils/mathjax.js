import mathjaxPackage from 'mathjax/package.json'
import { isMathJaxImage } from './mathMarkdown'

const assetRoot = `${import.meta.env.BASE_URL}assets/mathjax-${mathjaxPackage.version}`
let loading

function loadMathJax() {
  if (loading) return loading
  loading = new Promise((resolve, reject) => {
    window.MathJax = {
      loader: { paths: { mathjax: assetRoot }, load: ['ui/safe'] },
      startup: { typeset: false },
      output: { font: 'mathjax-newcm', fontPath: `${assetRoot}/fonts/mathjax-newcm` },
      svg: { fontCache: 'local' },
    }
    const script = document.createElement('script')
    script.src = `${assetRoot}/tex-svg.js`
    script.async = true
    script.onload = () => window.MathJax.startup.promise.then(() => {
      const mathjax = window.MathJax
      const mathDocument = mathjax.startup.document
      document.head.append(mathDocument.outputJax.styleSheet(mathDocument))
      resolve(mathjax)
    }).catch(reject)
    script.onerror = () => { script.remove(); reject(new Error('Не удалось загрузить MathJax')) }
    document.head.append(script)
  }).catch(error => { loading = null; throw error })
  return loading
}

const pending = new WeakSet()

async function renderMath(element) {
  for (const image of element.querySelectorAll('img[src^="data:image/svg+xml;base64,"]:not(.ge-math-image)')) {
    if (isMathJaxImage(image.src)) image.classList.add('ge-math-image')
  }
  const formulas = [...element.querySelectorAll('.ge-math:not([data-math-rendered])')]
  await Promise.all(formulas.map(async target => {
    if (pending.has(target)) return
    pending.add(target)
    const source = target.textContent
    const delimiterLength = source.startsWith('$') ? (source.startsWith('$$') ? 2 : 1) : 2
    try {
      const mathjax = await loadMathJax()
      if (!target.isConnected) return
      const node = await mathjax.tex2svgPromise(source.slice(delimiterLength, -delimiterLength), {
        display: target.dataset.mathDisplay === 'true',
      })
      // A navigation or a live preview edit can replace the formula while it loads.
      if (!target.isConnected || target.textContent !== source) return
      target.replaceChildren(node)
      target.dataset.mathRendered = 'true'
    } catch (error) {
      console.warn('MathJax:', error)
    } finally {
      pending.delete(target)
    }
  }))
}

export const vMathjax = { mounted: renderMath, updated: renderMath }
