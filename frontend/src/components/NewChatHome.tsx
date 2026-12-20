import { useState } from "react";
import { greeting } from "../format";
import { useOrchestratorModel } from "../useOrchestratorModel";
import type { Influencer } from "../types";
import { Composer } from "./Composer";
import { InfluencerPicker } from "./InfluencerPicker";
import { HeroMark } from "./Logo";

interface Props {
  influencers: Influencer[];
  /** The influencer chosen in the dropdown; falls back to the first one. */
  selectedId: number | null;
  onSelect: (influencerId: number) => void;
  onStart: (influencerId: number, text: string) => Promise<void>;
  onNewInfluencer: () => void;
}

/** The front page: pick an influencer in the message box and the first message starts a new chat. */
export function NewChatHome({ influencers, selectedId: requestedId, onSelect, onStart, onNewInfluencer }: Props) {
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const modelName = useOrchestratorModel();

  const selected = influencers.find((i) => i.id === requestedId) ?? influencers[0];
  const selectedId = selected?.id ?? null;

  const start = async (text: string) => {
    if (selectedId === null) return;
    setStarting(true);
    setError(null);
    try {
      await onStart(selectedId, text);
    } catch (err) {
      setError(`Couldn't start the chat: ${(err as Error).message}`);
      setStarting(false);
    }
  };

  const placeholder = !selected
    ? "Create an influencer to start a chat"
    : selected.slug
      ? `Ask the orchestrator to plan, produce or check on ${selected.name}…`
      : `Describe who ${selected.name} should be…`;

  return (
    <div className="chat-empty">
      <div className="hero">
        <HeroMark />
        <h1>{greeting()} Ready when you are.</h1>
        <Composer
          placeholder={placeholder}
          onSend={start}
          busy={starting}
          canSend={selectedId !== null}
          modelName={modelName ?? undefined}
          accessory={
            <InfluencerPicker
              influencers={influencers}
              selectedId={selectedId}
              onSelect={onSelect}
              onNewInfluencer={onNewInfluencer}
            />
          }
        />
        {error && <p className="error-text">{error}</p>}
      </div>
    </div>
  );
}
