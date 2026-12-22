import { useCallback, useEffect, useState } from "react";
import { Check, Plus, Search } from "lucide-react";
import { api } from "../api";
import { navigate } from "../route";
import type { ProviderOption } from "../types";
import { ConnectorIcon } from "./ConnectorIcon";

export function ConnectorsView() {
  const [providers, setProviders] = useState<ProviderOption[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [tab, setTab] = useState<"mine" | "all">("mine");

  const load = useCallback(async () => {
    try {
      setProviders(await api.listProviders());
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const query = search.trim().toLowerCase();
  const visible = providers.filter(
    (p) =>
      !query ||
      p.display_name.toLowerCase().includes(query) ||
      p.name.toLowerCase().includes(query) ||
      p.description.toLowerCase().includes(query),
  );
  const connected = visible.filter((p) => p.connected);
  const notConnected = visible.filter((p) => !p.connected);
  const mineCount = providers.filter((p) => p.connected).length;

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Connectors</h1>
          <p className="muted">Publishing connections, and the channel each influencer posts to.</p>
        </div>
      </header>

      {error && <p className="error-text">{error}</p>}

      <div className="toolbar">
        <div className="search-field">
          <Search size={16} className="muted" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search connectors..."
            aria-label="Search connectors"
          />
        </div>
      </div>

      <div className="connector-tabs" role="tablist" aria-label="Connector lists">
        <button
          className="connector-tab"
          role="tab"
          aria-selected={tab === "mine"}
          onClick={() => setTab("mine")}
        >
          My connectors <span className="count">{mineCount}</span>
        </button>
        <button
          className="connector-tab"
          role="tab"
          aria-selected={tab === "all"}
          onClick={() => setTab("all")}
        >
          All <span className="count">{providers.length}</span>
        </button>
      </div>

      {tab === "mine" ? (
        connected.length === 0 ? (
          <p className="muted small">
            {query ? "No connected connectors match your search." : "No connected connectors yet — find one in the All tab."}
          </p>
        ) : (
          <div className="connector-grid">
            {connected.map((provider) => (
              <ConnectorCard key={provider.name} provider={provider} />
            ))}
          </div>
        )
      ) : visible.length === 0 ? (
        <p className="muted small">No connectors match your search.</p>
      ) : (
        <>
          <ConnectorGroup title="Connected" providers={connected} />
          <ConnectorGroup title="Not connected" providers={notConnected} />
        </>
      )}
    </div>
  );
}

function ConnectorGroup({ title, providers }: { title: string; providers: ProviderOption[] }) {
  if (providers.length === 0) return null;
  return (
    <section className="connector-group">
      <h3>
        {title} <span className="muted">{providers.length}</span>
      </h3>
      <div className="connector-grid">
        {providers.map((provider) => (
          <ConnectorCard key={provider.name} provider={provider} />
        ))}
      </div>
    </section>
  );
}

function ConnectorCard({ provider }: { provider: ProviderOption }) {
  return (
    <button
      className="connector-card"
      onClick={() => navigate({ view: "connector", name: provider.name })}
      aria-label={`${provider.display_name}${provider.connected ? " (connected)" : ""}${provider.reconnect_count ? ", reconnect needed" : ""}`}
    >
      <ConnectorIcon provider={provider} className="connector-card-icon" />
      <span className="connector-card-text">
        <span className="connector-card-name">
          {provider.display_name}
          {provider.reconnect_count > 0 && <span className="badge warn">Reconnect needed</span>}
        </span>
        <span className="connector-card-desc">{provider.description || "No description provided"}</span>
      </span>
      {provider.connected ? (
        <Check size={18} className="connector-check" />
      ) : (
        <Plus size={18} className="connector-plus" />
      )}
    </button>
  );
}
