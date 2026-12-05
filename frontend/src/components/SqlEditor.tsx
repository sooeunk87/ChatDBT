import { lazy, Suspense, type ComponentProps } from 'react'

const SqlEditorCore = lazy(() => import('./SqlEditorCore'))

export function SqlEditor(props: ComponentProps<typeof SqlEditorCore>) {
  return <Suspense fallback={<pre className="sql-editor editor-loading" aria-label={props.label}>{props.value || 'SQL 편집기 로딩 중…'}</pre>}>
    <SqlEditorCore {...props} />
  </Suspense>
}
