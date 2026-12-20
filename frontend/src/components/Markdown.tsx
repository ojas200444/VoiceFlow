import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { cx } from './ui'

export default function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div
      className={cx(
        'prose prose-stone max-w-none prose-headings:tracking-tight prose-h1:text-xl prose-h2:text-base',
        'prose-h2:mt-7 prose-h2:mb-2 prose-h3:text-sm prose-p:leading-relaxed prose-li:my-0.5',
        'prose-th:font-semibold prose-td:py-1.5 prose-a:text-accent-600',
        className,
      )}
    >
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
    </div>
  )
}
