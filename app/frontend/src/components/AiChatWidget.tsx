import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { ApiError, api, errorMessage } from '../api';
import type { AiChatMessage } from '../types';
import { Icon } from './ui';

interface AiChatWidgetProps {
  connected: boolean;
  model: string;
  onRefreshStatus: () => void;
}

const SUGGESTIONS = [
  'How do I fix misplaced inline tags?',
  'Explain the terminology QA rules.',
  'How does retrieval choose TM examples?',
];

const MAX_CONTEXT_MESSAGES = 20;

export function AiChatWidget({ connected, model, onRefreshStatus }: AiChatWidgetProps) {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<AiChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, sending, open]);

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  async function send(text?: string) {
    const content = (text ?? input).trim();
    if (!content || sending) return;
    setError(null);
    const next: AiChatMessage[] = [...messages, { role: 'user', content }];
    setMessages(next);
    setInput('');
    setSending(true);
    try {
      const context = next.slice(-MAX_CONTEXT_MESSAGES);
      const response = await api.chatAi(context);
      setMessages((current) => [...current, { role: 'assistant', content: response.message.content }]);
    } catch (err) {
      setError({ message: errorMessage(err), code: err instanceof ApiError ? err.code : undefined });
      onRefreshStatus();
    } finally {
      setSending(false);
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey) {
      if (event.nativeEvent.isComposing) return;
      event.preventDefault();
      void send();
    }
  }

  function clearChat() {
    if (sending) return;
    setMessages([]);
    setError(null);
  }

  return (
    <>
      {!open ? (
        <button
          type="button"
          className="ai-fab"
          onClick={() => setOpen(true)}
          aria-label="Open local AI chat"
          title="Talk to the local AI model"
        >
          <Icon name="chat" size={18} />
          <span>Ask AI</span>
        </button>
      ) : null}

      {open ? (
        <section
          className="ai-chat-panel"
          aria-label="Local AI chat"
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.stopPropagation();
              setOpen(false);
            }
          }}
        >
          <header className="ai-chat-head">
            <div className="ai-chat-title">
              <strong>Ask the local AI</strong>
              <span className={`ai-chat-status ${connected ? 'ai-chat-status-on' : 'ai-chat-status-off'}`}>
                <span className={`ai-led ${connected ? 'ai-led-on' : 'ai-led-off'}`} aria-hidden="true" />
                {connected ? (model ? `Connected · ${model}` : 'Connected') : 'Disconnected'}
              </span>
            </div>
            <div className="ai-chat-head-actions">
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={clearChat}
                disabled={sending || messages.length === 0}
                title="Clear conversation"
              >
                Clear
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-small btn-icon"
                onClick={onRefreshStatus}
                title="Recheck connection"
                aria-label="Recheck local model connection"
              >
                <Icon name="refresh" size={15} />
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-small btn-icon"
                onClick={() => setOpen(false)}
                title="Close chat (Esc)"
                aria-label="Close chat"
              >
                <Icon name="close" size={15} />
              </button>
            </div>
          </header>

          {!connected ? (
            <p className="ai-chat-warning">
              The local model is not reachable. Start LM Studio (or your loopback OpenAI-compatible server) and check{' '}
              <strong>AI &amp; retrieval</strong> settings.
            </p>
          ) : null}

          <div className="ai-chat-messages" ref={listRef} aria-live="polite">
            {messages.length === 0 ? (
              <div className="ai-chat-empty">
                <p>Ask about terminology, tag placement, QA rules, retrieval or how to use T.R.A.G.S.</p>
                <div className="ai-chat-suggestions">
                  {SUGGESTIONS.map((suggestion) => (
                    <button
                      key={suggestion}
                      type="button"
                      className="ai-chat-suggestion"
                      onClick={() => void send(suggestion)}
                      disabled={sending}
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
            {messages.map((message, index) => (
              <div key={`${index}-${message.role}`} className={`ai-chat-msg ai-chat-msg-${message.role}`}>
                <span className="ai-chat-role">{message.role === 'user' ? 'You' : 'AI'}</span>
                <div className="ai-chat-bubble" dir="auto">
                  {message.content}
                </div>
              </div>
            ))}
            {sending ? (
              <div className="ai-chat-msg ai-chat-msg-assistant">
                <span className="ai-chat-role">AI</span>
                <div className="ai-chat-bubble ai-chat-thinking" role="status">
                  Thinking…
                </div>
              </div>
            ) : null}
          </div>

          {error ? (
            <div className="ai-chat-error" role="alert">
              <strong>{error.message}</strong>
              {error.code ? <code>{error.code}</code> : null}
            </div>
          ) : null}

          <form
            className="ai-chat-form"
            onSubmit={(event) => {
              event.preventDefault();
              void send();
            }}
          >
            <textarea
              ref={inputRef}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ask the local model… (Enter to send, Shift+Enter for a new line)"
              dir="auto"
              rows={2}
              maxLength={8000}
              disabled={sending}
              aria-label="Message to local AI"
            />
            <div className="ai-chat-form-foot">
              <span className="muted small">Local model only · cannot edit segments or files</span>
              <button type="submit" className="btn btn-primary btn-small" disabled={sending || !input.trim()}>
                {sending ? 'Sending…' : 'Send'}
              </button>
            </div>
          </form>
        </section>
      ) : null}
    </>
  );
}
