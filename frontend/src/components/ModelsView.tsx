import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api } from "../api";
import type { ModelSettings } from "../types";
import { ModelPicker, priceLine } from "./ModelPicker";

export function ModelsView() {
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [busy, setBusy] = useState<"refresh" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (kind: "refresh" | "save" | null, request: () => Promise<ModelSettings>) => {
    setBusy(kind);
    setError(null);
    try {
      setSettings(await request());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  useEffect(() => {
    void run(null, api.getModels);
  }, []);

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Models</h1>
          <p className="muted">
            One model per job. A change applies from the next model call.
            {settings &&
              (settings.fetched_at
                ? ` List fetched ${new Date(settings.fetched_at).toLocaleString()}.`
                : " Refresh the list to choose from OpenRouter's models.")}
          </p>
        </div>
        <div className="page-header-actions">
          <button className="button" onClick={() => void run("refresh", api.refreshModels)} disabled={busy !== null}>
            <RefreshCw size={16} className={busy === "refresh" ? "spin" : undefined} /> Refresh list
          </button>
        </div>
      </header>

      {error && <p className="error-text">{error}</p>}

      <ul className="row-list">
        {settings?.groups.map((group) => {
          const selected = group.options.find((option) => option.id === group.model);
          return (
            <li key={group.id} className="row model-row">
              <div className="model-row-text">
                <span className="row-title">{group.label}</span>
                <span className="row-meta">{group.used_by}</span>
                {selected && <span className="small model-price">{priceLine(selected)}</span>}
                {!group.listed && <span className="error-text">OpenRouter no longer lists this model.</span>}
              </div>
              <ModelPicker
                group={group}
                disabled={busy !== null}
                onSelect={(model) => void run("save", () => api.selectModel(group.id, model))}
              />
            </li>
          );
        })}
      </ul>
      <p className="hint model-fixed">Lip-sync, the safety check and comment moderation use fixed models.</p>
    </div>
  );
}
