import { useEffect, useRef } from 'react'
import { Compartment, EditorState } from '@codemirror/state'
import { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter } from '@codemirror/view'
import { HighlightStyle, bracketMatching, syntaxHighlighting } from '@codemirror/language'
import { MySQL, SQLite, sql } from '@codemirror/lang-sql'
import { defaultKeymap, history, historyKeymap } from '@codemirror/commands'
import { tags } from '@lezer/highlight'

const editorTheme = EditorView.theme({
  '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, & .cm-selectionBackground': {
    backgroundColor: 'var(--text-selection)',
  },
  '.cm-activeLine, .cm-activeLineGutter': { backgroundColor: 'var(--hover)' },
  '.cm-matchingBracket': { backgroundColor: 'var(--accent-surface)', outline: '1px solid var(--focus)' },
  '.cm-nonmatchingBracket': { backgroundColor: 'var(--danger-surface)', outline: '1px solid var(--danger-text)' },
  '& .cm-cursor, & .cm-dropCursor': { borderLeftColor: 'var(--ink)' },
  '& .cm-content ::selection, & .cm-content::selection': { backgroundColor: 'var(--text-selection)' },
})

const colors = HighlightStyle.define([
  { tag: tags.keyword, color: 'var(--syntax-keyword)', fontWeight: '650' },
  { tag: [tags.string, tags.special(tags.string)], color: 'var(--syntax-string)' },
  { tag: [tags.integer, tags.float, tags.number, tags.bool, tags.null], color: 'var(--syntax-number)' },
  { tag: tags.comment, color: 'var(--ink-soft)', fontStyle: 'italic' },
  { tag: tags.operator, color: 'var(--syntax-keyword)' },
  { tag: [tags.name, tags.propertyName], color: 'var(--ink)' },
])

export default function SqlEditorCore({ value, label, onChange, onRun, disabled = false, dialect = "sqlite" }: {
  value: string; label: string; onChange?: (next: string) => void; onRun?: () => void; disabled?: boolean; dialect?: "sqlite" | "mariadb" | "mysql"
}) {
  const host = useRef<HTMLDivElement>(null)
  const editor = useRef<EditorView | null>(null)
  const write = useRef(new Compartment())
  const callbacks = useRef({ onChange, onRun, disabled })
  useEffect(() => { callbacks.current = { onChange, onRun, disabled } }, [onChange, onRun, disabled])

  useEffect(() => {
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: value,
        extensions: [
          sql({ dialect: dialect === "sqlite" ? SQLite : MySQL }), lineNumbers(), editorTheme, syntaxHighlighting(colors),
          EditorView.contentAttributes.of({ 'aria-label': label, spellcheck: 'false' }),
          write.current.of([EditorState.readOnly.of(!onChange || disabled), EditorView.editable.of(!!onChange && !disabled)]),
          ...(onChange ? [
            history(), bracketMatching(), highlightActiveLine(), highlightActiveLineGutter(),
            keymap.of([{ key: 'Mod-Enter', run: () => {
              if (!callbacks.current.disabled) callbacks.current.onRun?.()
              return true
            } }, ...defaultKeymap, ...historyKeymap]),
            EditorState.changeFilter.of(transaction => transaction.newDoc.length <= 16000),
            EditorView.updateListener.of(update => {
              if (update.docChanged && update.transactions.some(transaction => transaction.isUserEvent('input') ||
                transaction.isUserEvent('delete') || transaction.isUserEvent('undo') || transaction.isUserEvent('redo'))) {
                callbacks.current.onChange?.(update.state.doc.toString())
              }
            }),
          ] : []),
        ],
      }),
    })
    editor.current = view
    return () => { editor.current = null; view.destroy() }
    // Preserve the editor and its selection across result/status renders.
  }, [label, dialect])

  useEffect(() => {
    const view = editor.current
    if (view && view.state.doc.toString() !== value) {
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } })
    }
  }, [value])

  useEffect(() => {
    editor.current?.dispatch({ effects: write.current.reconfigure([
      EditorState.readOnly.of(!onChange || disabled), EditorView.editable.of(!!onChange && !disabled),
    ]) })
  }, [Boolean(onChange), disabled])

  return <div ref={host} className={onChange ? 'sql-editor sql-editor-input' : 'sql-editor'} />
}
