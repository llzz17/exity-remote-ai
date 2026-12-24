import { isValidElement, memo, useCallback, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy } from 'lucide-react';
import { copyText } from '../lib/utils';
import { useExity } from '../state/ExityProvider';

function nodeText(node: ReactNode): string {
  if (node === null || node === undefined || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join('');
  if (isValidElement(node)) {
    const props = node.props as { children?: ReactNode };
    return nodeText(props.children);
  }
  return '';
}

function languageOf(node: ReactNode): string {
  const first = Array.isArray(node) ? node[0] : node;
  if (isValidElement(first)) {
    const className = (first.props as { className?: string }).className ?? '';
    const match = /language-([\w+#.-]+)/.exec(className);
    if (match) return match[1];
  }
  return '';
}

function CodeBlock({ code, lang, children }: { code: string; lang: string; children: ReactNode }) {
  const { pushToast } = useExity();
  const [copied, setCopied] = useState(false);

  const onCopy = useCallback(async () => {
    const ok = await copyText(code);
    if (ok) {
      setCopied(true);
      pushToast('Скопировано', 'success');
      window.setTimeout(() => setCopied(false), 1600);
    } else {
      pushToast('Не удалось скопировать. Выделите текст вручную.', 'error');
    }
  }, [code, pushToast]);

  return (
    <div className="md-codeblock">
      <div className="md-codeblock-head">
        <span className="md-lang">{lang || 'код'}</span>
        <button type="button" className="md-copy" onClick={onCopy} aria-label="Скопировать код">
          {copied ? <Check size={14} strokeWidth={2.4} /> : <Copy size={14} strokeWidth={2.2} />}
          <span>{copied ? 'Скопировано' : 'Копировать'}</span>
        </button>
      </div>
      <pre className="md-pre">{children}</pre>
    </div>
  );
}

/**
 * Markdown renderer for assistant messages. Raw HTML is never rendered
 * (react-markdown escapes it). Remote images are shown as links so the PWA
 * never issues third-party network requests at runtime.
 */
const components: Components = {
  pre({ children }) {
    const code = nodeText(children).replace(/\n$/, '');
    return (
      <CodeBlock code={code} lang={languageOf(children)}>
        {children}
      </CodeBlock>
    );
  },
  code({ className, children }) {
    const isBlock = typeof className === 'string' && /language-/.test(className);
    return <code className={isBlock ? `md-code ${className}` : 'md-inline'}>{children}</code>;
  },
  a({ href, children }) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  },
  table({ children }) {
    return (
      <div className="md-table-wrap">
        <table>{children}</table>
      </div>
    );
  },
  input({ type, checked }) {
    if (type === 'checkbox') {
      return <input type="checkbox" checked={checked === true} readOnly disabled className="md-checkbox" />;
    }
    return null;
  },
  img({ src, alt }) {
    const href = typeof src === 'string' ? src : undefined;
    return (
      <a href={href} target="_blank" rel="noopener noreferrer" className="md-img-link">
        {alt || 'изображение'}
      </a>
    );
  },
};

export const MarkdownView = memo(function MarkdownView({ content }: { content: string }) {
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {content}
      </ReactMarkdown>
    </div>
  );
});
