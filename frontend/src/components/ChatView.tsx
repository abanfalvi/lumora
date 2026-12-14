import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { AlertTriangle, Loader2, Wrench } from "lucide-react";
import { api, streamMessage } from "../api";
import { greeting } from "../format";
import type { Chat, ChatItem, Influencer, PersonaReview } from "../types";
import { Composer } from "./Composer";
import { HeroMark } from "./Logo";
import { ReviewCard } from "./ReviewCard";

interface Props {
  chat: Chat;
  influencer: Influencer;
  /** A first message to send straight away (a chat started from the front page). */
  initialMessage?: string;
  onInitialMessageSent?: () => void;
  /** Called when a turn changes something shown elsewhere (chat title, persona link). */
  onActivity: () => void;
}

function formatArgs(args: Record<string, unknown>): string {
  return Object.entries(args)
    .map(([key, value]) => `${key}=${JSON.stringify(value)}`)
    .join(", ");
}

function TranscriptItem({ item }: { item: ChatItem }) {
  switch (item.type) {
    case "message":
      return item.role === "user" ? (
        <div className="message user">
          <div className="bubble">{item.content}</div>
        </div>
      ) : (
        <div className="message assistant markdown">
          <Markdown remarkPlugins={[remarkGfm]}>{item.content}</Markdown>
        </div>
      );
    case "tool_call":
      return (
        <details className="activity">
          <summary>
            <Wrench size={13} /> {item.name}
          </summary>
          <code>{formatArgs(item.args) || "(no arguments)"}</code>
        </details>
      );
    case "step":
      return (
        <div className="activity">
          <Wrench size={13} /> {item.name.replaceAll("_", " ")} is working…
        </div>
      );
    case "error":
      return (
        <div className="activity error">
          <AlertTriangle size={13} /> {item.message}
        </div>
      );
  }
}

export function ChatView({ chat, influencer, initialMessage, onInitialMessageSent, onActivity }: Props) {
  const [items, setItems] = useState<ChatItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState<PersonaReview | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  // Refs survive StrictMode's mount-unmount-mount, so the first message is sent once.
  const initialSentRef = useRef(false);

  useEffect(() => {
    if (initialMessage) {
      setLoading(false);
      if (!initialSentRef.current) {
        initialSentRef.current = true;
        onInitialMessageSent?.();
        void send(initialMessage);
      }
      return;
    }
    let cancelled = false;
    setLoading(true);
    api
      .getMessages(chat.id)
      .then((history) => !cancelled && setItems(history))
      .catch((err: Error) => !cancelled && setItems([{ type: "error", message: `Couldn't load this chat: ${err.message}` }]))
      .finally(() => !cancelled && setLoading(false));
    void loadReview();
    return () => {
      cancelled = true;
    };
  }, [chat.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [items, busy, review?.id]);

  const append = (item: ChatItem) => setItems((previous) => [...previous, item]);

  /** Whether the persona workflow is paused, waiting for the user's verdict. */
  const loadReview = async () => {
    try {
      setReview((await api.getReview(chat.id)).review);
    } catch (err) {
      append({ type: "error", message: `Couldn't check for a pending review: ${(err as Error).message}` });
    }
  };

  const send = async (text: string) => {
    append({ type: "message", role: "user", content: text });
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      for await (const event of streamMessage(chat.id, text, controller.signal)) {
        if (event.type === "done") break;
        if (event.type === "influencer_linked") onActivity();
        else append(event);
      }
    } catch (err) {
      append({
        type: "error",
        message: controller.signal.aborted ? "Stopped before the orchestrator finished this turn." : (err as Error).message,
      });
    } finally {
      abortRef.current = null;
      // Read before the turn ends on screen, so an answered review does not flash back up.
      await loadReview();
      setBusy(false);
      onActivity();
    }
  };

  const placeholder = influencer.slug
    ? `Ask the orchestrator to plan, produce or check on ${influencer.name}…`
    : `Describe who ${influencer.name} should be…`;

  if (loading) {
    return (
      <div className="center-fill muted">
        <Loader2 className="spin" size={20} />
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div className="chat-empty">
        <div className="hero">
          <HeroMark />
          <h1>
            {greeting()} {influencer.slug ? `What's next for ${influencer.name}?` : `Let's bring ${influencer.name} to life.`}
          </h1>
          <Composer busy={busy} placeholder={placeholder} onSend={send} onStop={() => abortRef.current?.abort()} />
        </div>
      </div>
    );
  }

  return (
    <div className="chat">
      <div className="transcript">
        <div className="transcript-inner">
          {items.map((item, index) => (
            <TranscriptItem key={index} item={item} />
          ))}
          {review && <ReviewCard key={review.id} review={review} hidden={busy} onSubmit={(text) => void send(text)} />}
          {busy && (
            <div className="activity thinking">
              <Loader2 className="spin" size={13} /> Thinking…
            </div>
          )}
          <div ref={bottomRef} />
        </div>
      </div>
      <div className="chat-footer">
        <Composer busy={busy} placeholder={placeholder} onSend={send} onStop={() => abortRef.current?.abort()} />
        <p className="footnote">The orchestrator routes your request to the right department.</p>
      </div>
    </div>
  );
}
