import { useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ArrowUp, Square } from "lucide-react";

interface ComposerProps {
  placeholder: string;
  onSend: (text: string) => void;
  /** A turn is running: the send button becomes a stop button. */
  busy?: boolean;
  onStop?: () => void;
  /** False blocks sending, e.g. until an influencer is chosen. */
  canSend?: boolean;
  /** Controls shown next to the send button, such as the influencer picker. */
  accessory?: ReactNode;
  /** The orchestrator's current model, shown as a subtle line inside the box. */
  modelName?: string;
}

/** The message box: Enter sends, Shift+Enter adds a line, and it grows with its text. */
export function Composer({ placeholder, onSend, busy = false, onStop, canSend = true, accessory, modelName }: ComposerProps) {
  const [text, setText] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 240)}px`;
  }, [text]);

  useLayoutEffect(() => {
    if (!busy) textareaRef.current?.focus();
  }, [busy]);

  const submit = () => {
    const trimmed = text.trim();
    if (!trimmed || busy || !canSend) return;
    onSend(trimmed);
    setText("");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <div className="composer">
      <div className="composer-row">
        <textarea
          ref={textareaRef}
          rows={1}
          value={text}
          placeholder={placeholder}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          aria-label="Message"
        />
        {accessory}
        {busy ? (
          <button className="send-button stop" onClick={onStop} disabled={!onStop} aria-label="Stop">
            <Square size={14} fill="currentColor" />
          </button>
        ) : (
          <button className="send-button" onClick={submit} disabled={!text.trim() || !canSend} aria-label="Send">
            <ArrowUp size={18} />
          </button>
        )}
      </div>
      {modelName && (
        <div className="composer-model" title="The model the orchestrator currently uses">
          {modelName}
        </div>
      )}
    </div>
  );
}
