export async function copyTestInput(field, {clipboard = globalThis.navigator?.clipboard,
  load, ClipboardItem = globalThis.ClipboardItem, origin = globalThis.location?.origin} = {}) {
  if (!field || !clipboard) throw new Error('Буфер обмена недоступен')
  if (field.type === 'inline') return clipboard.writeText(field.text)
  const url = new URL(field.download_url, origin)
  if (url.origin !== origin || !url.pathname.startsWith('/api/')) throw new Error('Недопустимый адрес ввода')
  const text = Promise.resolve().then(() => load(url.pathname + url.search)).then(blob => blob.text())
  // Start the clipboard write during the click, retaining user activation even
  // when the complete input must first be downloaded (including on Safari).
  if (ClipboardItem && clipboard.write) {
    const content = text.then(value => new Blob([value], {type:'text/plain'}))
    content.catch(() => {}) // A denied clipboard permission may reject before consuming the download.
    return clipboard.write([new ClipboardItem({'text/plain': content})])
  }
  return clipboard.writeText(await text)
}
