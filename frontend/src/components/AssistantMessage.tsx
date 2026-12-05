import { Children, isValidElement, useState, type ReactNode } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Check, Copy } from 'lucide-react'
import { Button } from '@/components/ui/button'

function plainText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (isValidElement<{ children?: ReactNode }>(node)) return plainText(node.props.children)
  return Children.toArray(node).map(child => plainText(child)).join('')
}

function CodeBlock({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<'idle' | 'copied' | 'failed'>('idle')
  return <div className="message-code">
    <Button variant="ghost" size="icon" aria-label="코드 복사" title="코드 복사" onClick={async () => {
      try { await navigator.clipboard.writeText(plainText(children).trimEnd()); setStatus('copied') }
      catch { setStatus('failed') }
    }}>{status === 'copied' ? <Check /> : <Copy />}</Button>
    {status !== 'idle' && <span className="sr-only" role="status">{status === 'copied' ? '복사 완료' : '복사 실패'}</span>}
    <pre>{children}</pre>
  </div>
}

export function AssistantMessage({ text }: { text: string }) {
  return <div className="markdown">
    <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
      pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
      a: ({ children, href }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
      img: ({ alt }) => <span>{alt}</span>,
      table: ({ children }) => <div className="markdown-table"><table>{children}</table></div>,
    }}>{text}</Markdown>
  </div>
}
