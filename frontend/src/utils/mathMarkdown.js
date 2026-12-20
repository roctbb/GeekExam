const delimiters = [['$$', '$$'], ['\\[', '\\]'], ['\\(', '\\)'], ['$', '$']]

// Older exams embed MathJax output as images. Their currentColor resolves to
// black inside the SVG document, independently of the page theme.
export function isMathJaxImage(src) {
  const prefix = 'data:image/svg+xml;base64,'
  if (!src.startsWith(prefix)) return false
  try {
    // The MathJax root precedes the (potentially large) glyph paths.
    const header = atob(src.slice(prefix.length, prefix.length + 2048))
    return /data-mml-node=["']math["']/.test(header) && /fill=["']currentColor["']/.test(header)
  } catch {
    return false
  }
}

function mathToken(source, block) {
  // Keep an escaped currency sign out of MathJax.
  if (!block && source.startsWith('\\$')) return { type: 'inlineMath', raw: '\\$', text: '$', escaped: true }
  for (const [open, close] of delimiters) {
    if (!source.startsWith(open) || (block && open !== '$$' && open !== '\\[')) continue
    let offset = open.length
    let end
    while ((end = source.indexOf(close, offset)) !== -1) {
      let backslashes = 0
      for (let i = end - 1; i >= 0 && source[i] === '\\'; i--) backslashes++
      if (backslashes % 2 === 0) {
        const raw = source.slice(0, end + close.length)
        return { type: block ? 'displayMath' : 'inlineMath', raw,
          text: source.slice(open.length, end), display: open === '$$' || open === '\\[' }
      }
      offset = end + close.length
    }
    return
  }
}

function escapeMath(text) {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function renderMath(token) {
  if (token.escaped) return '$'
  return `<span class="ge-math" data-math-display="${token.display}">${escapeMath(token.raw)}</span>`
}

// TeX must be consumed before Markdown handles backslashes and underscores.
export const mathExtensions = [
  { name: 'displayMath', level: 'block',
    start: source => source.match(/\n(?=\$\$|\\\[)/)?.index,
    tokenizer: source => mathToken(source, true),
    renderer: token => `<div class="ge-math-block">${renderMath(token)}</div>\n` },
  { name: 'inlineMath', level: 'inline',
    start: source => source.match(/\$|\\[([$]/)?.index,
    tokenizer: source => mathToken(source, false), renderer: renderMath },
]
