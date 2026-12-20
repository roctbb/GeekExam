import test from 'node:test'
import assert from 'node:assert/strict'
import { Marked } from 'marked'
import { isMathJaxImage, mathExtensions } from '../src/utils/mathMarkdown.js'

const markdown = new Marked({ extensions: mathExtensions })

test('only embedded MathJax images using currentColor need dark theme correction', () => {
  const svg = content => 'data:image/svg+xml;base64,' + btoa(`<svg>${content}</svg>`)
  const matrix = '<g fill="currentColor"><g data-mml-node="math"><g data-mml-node="mtable"/></g></g>'
  assert.ok(isMathJaxImage(svg(matrix)))
  assert.ok(!isMathJaxImage(svg('<rect fill="currentColor"/>')))
  assert.ok(!isMathJaxImage(svg(matrix.replace('currentColor', 'red'))))
  assert.ok(!isMathJaxImage('data:image/svg+xml;base64,???'))
  assert.ok(!isMathJaxImage('/diagram.svg'))
})

test('all four formula delimiters preserve TeX before Markdown processes it', () => {
  for (const [open, close] of [['$', '$'], ['\\(', '\\)'], ['$$', '$$'], ['\\[', '\\]']]) {
    const tex = String.raw`\frac{a_1}{b_2} + x_{i_j} + \{1, 2\}`
    const html = markdown.parse(`${open}${tex}${close}`)
    assert.ok(html.includes(`${open}${tex}${close}`), html)
    assert.match(html, /class="ge-math"/)
    assert.doesNotMatch(html, /<em>/)
    assert.ok(html.includes(`data-math-display="${open === '$$' || open === '\\['}"`))
  }
})

test('multiline aligned formulas retain row breaks and escape HTML', () => {
  const html = markdown.parse(String.raw`Before

\[
\begin{aligned}
a_1 &= 2 < 3 \\
b_2 &= 4 > 1
\end{aligned}
\]

**After**`)
  assert.match(html, /ge-math-block/)
  assert.ok(html.includes(String.raw`a_1 &amp;= 2 &lt; 3 \\`))
  assert.match(html, /<strong>After<\/strong>/)
  assert.doesNotMatch(markdown.parse('$<img src=x onerror=alert(1)>$'), /<img/)
})

test('inline and fenced code keep literal formula examples', () => {
  const html = markdown.parse('`$x_1$` and `\\(x_2\\)`\n\n```python\nprice = "$x$"\n```')
  assert.doesNotMatch(html, /ge-math/)
  assert.match(html, /<code>\$x_1\$<\/code>/)
  assert.match(html, /price = &quot;\$x\$&quot;/)
})

test('escaped dollar signs stay literal, and escaped closing delimiters stay inside a formula', () => {
  assert.doesNotMatch(markdown.parse(String.raw`Цена: \$5 и \$10.`), /ge-math/)
  const html = markdown.parse(String.raw`$x + \$5$`)
  assert.ok(html.includes(String.raw`$x + \$5$`))
  assert.equal((html.match(/class="ge-math"/g) || []).length, 1)
  assert.doesNotMatch(markdown.parse('Цена: $5.'), /ge-math/)
})

test('formulas work inside list items, tables and inline answer labels', () => {
  assert.match(markdown.parse('- Длина $a_b$\n- Площадь $S$'), /<li>Длина <span class="ge-math"/)
  assert.match(markdown.parse('| Формула |\n| --- |\n| $x_i$ |'), /<td><span class="ge-math"/)
  assert.match(markdown.parseInline(String.raw`Найдите \(x_1\)`), /class="ge-math"/)
})
