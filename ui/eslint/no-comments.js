const STYLE_COMMENT = /\/\*[\s\S]*?\*\//g

function lineOf(text, index) {
  return text.slice(0, index).split('\n').length
}

export default {
  meta: {
    type: 'suggestion',
    docs: { description: 'Disallow every comment: //, /* */ and <!-- --> in scripts, templates, style blocks and CSS files.' },
    messages: { comment: 'Comments are not allowed. Put the explanation in docs/ or the commit message.' },
    schema: [],
  },
  create(context) {
    const source = context.sourceCode
    const report = loc => context.report({ loc, messageId: 'comment' })
    return {
      StyleSheet() {
        for (const c of source.comments ?? []) report(c.loc)
      },
      Program() {
        for (const c of source.getAllComments()) report(c.loc)
        const fragment = source.parserServices?.getDocumentFragment?.()
        if (!fragment) return
        for (const c of fragment.comments ?? []) report(c.loc)
        const text = source.getText()
        for (const block of fragment.children ?? []) {
          if (block.type !== 'VElement' || block.name !== 'style') continue
          const start = block.startTag.range[1]
          const end = block.endTag ? block.endTag.range[0] : block.range[1]
          for (const m of text.slice(start, end).matchAll(STYLE_COMMENT)) {
            const line = lineOf(text, start + m.index)
            report({ start: { line, column: 0 }, end: { line, column: 1 } })
          }
        }
      },
    }
  },
}
