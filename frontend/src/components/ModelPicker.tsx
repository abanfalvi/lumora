import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Search } from "lucide-react";
import type { ModelGroup, ModelOption } from "../types";

/** Enough to scroll through; search narrows the rest. */
const SHOWN = 100;

export function priceLine({ price }: ModelOption): string {
  return `Input ${price?.input ?? "not listed"} · Output ${price?.output ?? "not listed"}`;
}

interface Props {
  group: ModelGroup;
  disabled: boolean;
  onSelect: (model: string) => void;
}

/** A searchable dropdown of the models that can do this group's job. */
export function ModelPicker({ group, disabled, onSelect }: Props) {
  const [query, setQuery] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const open = query !== null;

  useEffect(() => {
    if (!open) return;
    // The rows near the bottom of the page would open their menu out of sight.
    menuRef.current?.scrollIntoView({ block: "nearest" });
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setQuery(null);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setQuery(null);
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const words = (query ?? "").toLowerCase().split(/\s+/).filter(Boolean);
  const matches = group.options.filter((o) => {
    const text = `${o.id} ${o.name}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });

  const choose = (model: string) => {
    setQuery(null);
    if (model !== group.model) onSelect(model);
  };

  return (
    <div className="picker model-picker" ref={rootRef}>
      <button
        type="button"
        className="button model-picker-button"
        onClick={() => setQuery(open ? null : "")}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${group.label} model`}
      >
        <span className="truncate">{group.model}</span>
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="picker-menu model-menu" ref={menuRef}>
          <div className="search-field">
            <Search size={14} className="muted" />
            <input
              autoFocus
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && matches[0] && choose(matches[0].id)}
              placeholder="Search models"
              aria-label="Search models"
            />
          </div>
          <div role="listbox" aria-label={`${group.label} models`}>
            {matches.slice(0, SHOWN).map((option) => (
              <button
                key={option.id}
                type="button"
                role="option"
                aria-selected={option.id === group.model}
                className="picker-option"
                onClick={() => choose(option.id)}
              >
                <span className="picker-option-text">
                  <span className="truncate">{option.name}</span>
                  <span className="muted small truncate">{option.id}</span>
                  <span className="small model-price">{priceLine(option)}</span>
                </span>
                {option.id === group.model && <Check size={16} />}
              </button>
            ))}
          </div>
          {group.options.length === 0 && <p className="hint">Press "Refresh list" to load the models.</p>}
          {group.options.length > 0 && matches.length === 0 && <p className="hint">No model matches.</p>}
          {matches.length > SHOWN && <p className="hint">{matches.length - SHOWN} more. Search to narrow them down.</p>}
        </div>
      )}
    </div>
  );
}
