import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Influencer } from "../types";
import { Modal } from "./Modal";

interface Props {
  onClose: () => void;
  onCreated: (influencer: Influencer) => void;
}

export function NewInfluencerModal({ onClose, onCreated }: Props) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      onCreated(await api.createInfluencer(name.trim(), description.trim()));
    } catch (err) {
      setError((err as Error).message);
      setSaving(false);
    }
  };

  return (
    <Modal
      title="New influencer"
      onClose={onClose}
      footer={
        <>
          <button className="button ghost" onClick={onClose}>Cancel</button>
          <button className="button primary" onClick={() => submit()} disabled={!name.trim() || saving}>
            {saving ? "Creating…" : "Create"}
          </button>
        </>
      }
    >
      <form className="form" onSubmit={submit}>
        <label>
          Working name
          <input autoFocus value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder="e.g. Mira" />
        </label>
        <label>
          Brief <span className="muted">(optional)</span>
          <textarea
            rows={4}
            value={description}
            maxLength={2000}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Niche, vibe, audience… The orchestrator gets this as context when you design the persona."
          />
        </label>
        <p className="hint">
          The persona itself (character, personality, backstory) is designed in a chat. The Character Design agent
          picks the influencer's final name.
        </p>
        {error && <p className="error-text">{error}</p>}
      </form>
    </Modal>
  );
}
