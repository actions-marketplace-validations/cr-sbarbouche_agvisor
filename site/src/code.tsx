import { useState, type ReactNode } from 'react';
import { Check, Copy } from 'lucide-react';

// ponytail: no syntax highlighter. "$ " lines are commands, "#" and "//" lines are notes. Add shiki if that stops being enough.
export function Code({ code, file, tabs }: { code: string; file?: string; tabs?: ReactNode }) {
  const [copied, setCopied] = useState(false);
  let cont = false;
  const lines = code.split('\n').map((text) => {
    const prompt = text.startsWith('$ ');
    const cmd = prompt || cont;
    cont = cmd && text.trimEnd().endsWith('\\');
    return { text, prompt, cmd, note: !cmd && /^\s*(#|\/\/|<!--)/.test(text) };
  });
  const copy = () =>
    navigator.clipboard?.writeText(code.replace(/^\$ /gm, '')).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  return (
    <div className="code">
      <div className="code-top">
        {tabs ?? (file && <span>{file}</span>)}
        <button type="button" className="copy" onClick={copy} aria-label="Copy code">
          {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre>
        {lines.map((l, i) => (
          <span key={i}>
            {l.prompt && <span className="c-prompt">$ </span>}
            <span className={l.cmd ? 'c-cmd' : l.note ? 'c-note' : undefined}>{l.prompt ? l.text.slice(2) : l.text}</span>
          </span>
        ))}
      </pre>
    </div>
  );
}
