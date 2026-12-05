import { useRef, useState } from "react";
import type { KeyboardEvent } from "react";

export interface ChatInputProps {
  onSend: (text: string) => void;
  disabled: boolean;
  placeholder?: string;
}

/**
 * Message composer: Enter sends, Shift+Enter inserts a newline, and the
 * textarea auto-grows (up to a cap) while disabled during streaming.
 */
export function ChatInput({ onSend, disabled, placeholder }: ChatInputProps) {
  const [value, setValue] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const submit = () => {
    const text = value.trim();
    if (text.length === 0 || disabled) return;
    onSend(text);
    setValue("");
    // Collapse the composer back to its single-line height.
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  const autoGrow = (element: HTMLTextAreaElement) => {
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 180)}px`;
  };

  return (
    <form
      className="chat-input"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <label className="visually-hidden" htmlFor="chat-input-field">
        Ask a question about your documents
      </label>
      <textarea
        id="chat-input-field"
        ref={textareaRef}
        className="chat-input__field"
        rows={1}
        value={value}
        placeholder={placeholder ?? "Ask a question across your documents…"}
        disabled={disabled}
        onChange={(event) => {
          setValue(event.target.value);
          autoGrow(event.target);
        }}
        onKeyDown={handleKeyDown}
        aria-describedby="chat-input-hint"
      />
      <button
        type="submit"
        className="btn btn--primary chat-input__send"
        disabled={disabled || value.trim().length === 0}
        aria-label="Send message"
      >
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M2 8h11M9 4l4 4-4 4"
            stroke="currentColor"
            strokeWidth="1.7"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
        <span>Send</span>
      </button>
      <span className="chat-input__hint" id="chat-input-hint">
        Enter to send · Shift+Enter for a new line
      </span>
    </form>
  );
}
