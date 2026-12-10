import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Plus } from "lucide-react";
import type { Influencer } from "../types";
import { Avatar } from "./Avatar";

interface Props {
  influencers: Influencer[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  onNewInfluencer: () => void;
}

/** The influencer dropdown inside the new-chat message box. */
export function InfluencerPicker({ influencers, selectedId, onSelect, onNewInfluencer }: Props) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const selected = influencers.find((i) => i.id === selectedId) ?? null;

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const choose = (action: () => void) => {
    setOpen(false);
    action();
  };

  return (
    <div className="picker" ref={rootRef}>
      <button
        type="button"
        className="picker-button"
        onClick={() => setOpen(!open)}
        aria-haspopup="listbox"
        aria-expanded={open}
      >
        {selected ? (
          <>
            <Avatar influencer={selected} size={20} />
            <span className="truncate">{selected.name}</span>
          </>
        ) : (
          <span>Choose influencer</span>
        )}
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="picker-menu" role="listbox" aria-label="Influencer">
          {influencers.map((influencer) => (
            <button
              key={influencer.id}
              type="button"
              role="option"
              aria-selected={influencer.id === selectedId}
              className="picker-option"
              onClick={() => choose(() => onSelect(influencer.id))}
            >
              <Avatar influencer={influencer} size={24} />
              <span className="picker-option-text">
                <span className="truncate">{influencer.name}</span>
                <span className="muted small truncate">
                  {influencer.slug ? influencer.blurb || influencer.slug : "No persona yet"}
                </span>
              </span>
              {influencer.id === selectedId && <Check size={16} />}
            </button>
          ))}
          <button type="button" className="picker-option new" onClick={() => choose(onNewInfluencer)}>
            <Plus size={18} /> New influencer
          </button>
        </div>
      )}
    </div>
  );
}
