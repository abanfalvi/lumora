import { useCallback, useEffect, useState } from "react";
import { Link2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "../api";
import { href } from "../route";
import type { ChannelInfo, ChannelMapping, ConnectionInfo, Influencer, ProviderDetail, ToolInfo } from "../types";
import { ConnectorIcon } from "./ConnectorIcon";
import { Dropdown } from "./Dropdown";

export function ConnectorDetailView({ name }: { name: string }) {
  const [provider, setProvider] = useState<ProviderDetail | null>(null);
  const [tools, setTools] = useState<ToolInfo[] | null>(null);
  const [toolsError, setToolsError] = useState<string | null>(null);
  const [influencers, setInfluencers] = useState<Influencer[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connectOpen, setConnectOpen] = useState(false);

  const load = useCallback(async () => {
    try {
      const [detail, influencerList] = await Promise.all([api.getProvider(name), api.listInfluencers()]);
      setProvider(detail);
      setInfluencers(influencerList);
      setError(null);
      try {
        setTools(await api.listProviderTools(name));
        setToolsError(null);
      } catch (err) {
        setTools(null);
        setToolsError((err as Error).message);
        // Listing tools is what finds out a sign-in died, so read the status again.
        setProvider(await api.getProvider(name));
      }
    } catch (err) {
      setError((err as Error).message);
    }
  }, [name]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!provider) {
    return (
      <div className="page">
        {error ? (
          <>
            <p className="error-text">{error}</p>
            <p className="small">
              <a href={href({ view: "connectors" })}>Back to connectors</a>
            </p>
          </>
        ) : (
          <p className="muted small">Loading...</p>
        )}
      </div>
    );
  }

  return (
    <div className="page">
      <nav className="breadcrumb" aria-label="Breadcrumb">
        <a href={href({ view: "connectors" })}>Connectors</a>
        <span>/</span>
        <span className="current">{provider.display_name}</span>
      </nav>

      <div className="connector-detail-header">
        <ConnectorIcon provider={provider} className="connector-detail-icon" />
        <div className="connector-detail-title">
          <h1>{provider.display_name}</h1>
          <p className="muted">{provider.description || "No description provided"}</p>
        </div>
        <button className="button primary" onClick={() => setConnectOpen(!connectOpen)} aria-expanded={connectOpen}>
          <Plus size={16} /> {provider.connected ? "Add connection" : "Connect"}
        </button>
      </div>

      {connectOpen && (
        <div className="provider-card">
          <ConnectForm
            provider={provider}
            onConnected={async () => {
              setConnectOpen(false);
              await load();
            }}
          />
        </div>
      )}

      {error && <p className="error-text">{error}</p>}

      <section className="connectors-section">
        <h3>
          Connections <span className="muted">{provider.connection_count}</span>
        </h3>
        {provider.connections.length === 0 ? (
          <p className="muted small">Connect to start using this connector.</p>
        ) : (
          <ul className="row-list">
            {provider.connections.map((connection) => (
              <ConnectionRow key={connection.id} connection={connection} onChanged={load} onError={setError} />
            ))}
          </ul>
        )}
      </section>

      <section className="connectors-section">
        <h3>Tools</h3>
        {!provider.connected ? (
          <div className="tools-empty">
            <h4>Connect to use tools</h4>
            <p className="muted small">Connect this connector to view and manage the tools you can use.</p>
          </div>
        ) : toolsError ? (
          <p className="error-text">{toolsError}</p>
        ) : tools === null ? (
          <p className="muted small">Loading tools...</p>
        ) : tools.length === 0 ? (
          <p className="muted small">This connection exposes no tools.</p>
        ) : (
          <ul className="tools-list">
            {tools.map((tool) => (
              <li key={tool.name}>
                <span className="tool-name">{tool.name}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="connectors-section">
        <h3>Influencer channels</h3>
        {influencers.length === 0 ? (
          <p className="muted small">No influencers yet.</p>
        ) : (
          <ul className="row-list">
            {influencers.map((influencer) => (
              <InfluencerChannelRow
                key={influencer.id}
                influencer={influencer}
                connections={provider.connections}
                onChanged={load}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ConnectForm({ provider, onConnected }: { provider: ProviderDetail; onConnected: () => Promise<void> }) {
  const [label, setLabel] = useState("");
  const [credentials, setCredentials] = useState<Record<string, string>>({});
  const [testResult, setTestResult] = useState<{ ok: boolean; error: string | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setField = (key: string, value: string) => {
    setCredentials((previous) => ({ ...previous, [key]: value }));
    setTestResult(null);
  };

  const incomplete = provider.auth.fields.some((field) => !credentials[field.key]?.trim());

  const startOauth = async () => {
    setBusy(true);
    setError(null);
    try {
      const { url } = await api.oauthStart(provider.name, label);
      window.location.assign(url);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setError(null);
    try {
      setTestResult(await api.testConnection(provider.name, credentials));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.createConnection(provider.name, label, credentials);
      setLabel("");
      setCredentials({});
      setTestResult(null);
      await onConnected();
    } catch (err) {
      // The backend returns 422 with a detail message when the credential test fails.
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="form">
      <label>
        Label
        <input
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          placeholder="e.g. Main publishing account"
        />
      </label>
      {provider.auth.kind === "oauth" ? (
        <div className="form-actions">
          <button className="button primary" onClick={() => void startOauth()} disabled={busy}>
            Connect with {provider.display_name}
          </button>
        </div>
      ) : (
        <>
          {provider.auth.fields.map((field) => (
            <label key={field.key}>
              {field.label}
              <input
                type="password"
                value={credentials[field.key] ?? ""}
                onChange={(e) => setField(field.key, e.target.value)}
              />
            </label>
          ))}
          <div className="form-actions">
            <button className="button" onClick={() => void test()} disabled={busy || incomplete}>
              Test
            </button>
            <button className="button primary" onClick={() => void save()} disabled={busy || incomplete}>
              Save
            </button>
          </div>
          {testResult && (
            <p className={testResult.ok ? "hint" : "error-text"}>
              {testResult.ok ? "The credential test passed." : (testResult.error ?? "The credential test failed.")}
            </p>
          )}
        </>
      )}
      {error && <p className="error-text">{error}</p>}
    </div>
  );
}

function ConnectionRow({
  connection,
  onChanged,
  onError,
}: {
  connection: ConnectionInfo;
  onChanged: () => Promise<void>;
  onError: (message: string) => void;
}) {
  const [channels, setChannels] = useState<ChannelInfo[] | null>(null);
  const [channelsError, setChannelsError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const toggleChannels = async () => {
    if (channels !== null || channelsError !== null) {
      setChannels(null);
      setChannelsError(null);
      return;
    }
    setBusy(true);
    try {
      setChannels(await api.listChannels(connection.id));
      setChannelsError(null);
    } catch (err) {
      // 422 with a detail message when the provider exposes no channel listing.
      setChannelsError((err as Error).message);
      await onChanged(); // the sign-in may just have been found dead
    } finally {
      setBusy(false);
    }
  };

  const reconnect = async () => {
    setBusy(true);
    try {
      const { url } = await api.oauthStart(connection.provider, connection.label, connection.id);
      window.location.assign(url);
    } catch (err) {
      onError((err as Error).message);
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Delete the connection "${connection.label || connection.provider}"?`)) return;
    setBusy(true);
    try {
      await api.deleteConnection(connection.id);
      await onChanged();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="row model-row">
      <div className="model-row-text">
        <span className="row-title">
          {connection.label || connection.provider}
          {connection.needs_reconnect && <span className="badge warn">Reconnect needed</span>}
        </span>
        <span className="row-meta">
          {connection.provider} · {connection.auth_type} · added {new Date(connection.created_at).toLocaleString()}
        </span>
        {channelsError && <p className="error-text">{channelsError}</p>}
        {channels && (
          <ul className="channel-list">
            {channels.length === 0 ? (
              <li className="muted small">This connection lists no channels.</li>
            ) : (
              channels.map((channel) => (
                <li key={channel.id} className="small">
                  {channel.name} <span className="muted">· {channel.service} · id {channel.id}</span>
                </li>
              ))
            )}
          </ul>
        )}
      </div>
      <div className="form-actions">
        {connection.needs_reconnect && (
          <button className="button primary" onClick={() => void reconnect()} disabled={busy}>
            <RefreshCw size={16} /> Reconnect
          </button>
        )}
        <button
          className="button ghost"
          onClick={() => void toggleChannels()}
          disabled={busy}
          aria-expanded={channels !== null}
        >
          <Link2 size={16} /> Channels
        </button>
        <button className="button ghost danger" onClick={() => void remove()} disabled={busy}>
          <Trash2 size={16} /> Delete
        </button>
      </div>
    </li>
  );
}

function InfluencerChannelRow({
  influencer,
  connections,
  onChanged,
}: {
  influencer: Influencer;
  connections: ConnectionInfo[];
  onChanged: () => Promise<void>;
}) {
  const [mapping, setMapping] = useState<ChannelMapping | null>(null);
  const [connectionId, setConnectionId] = useState("");
  const [channels, setChannels] = useState<ChannelInfo[]>([]);
  const [channelId, setChannelId] = useState("");
  const [manualId, setManualId] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The form shows what is saved, so a save stays visible and survives a reload.
  const loadMapping = useCallback(async () => {
    try {
      const { mapping: current } = await api.getChannelMapping(influencer.id);
      setMapping(current);
      setConnectionId(current ? String(current.connection_id) : "");
      setChannelId(current?.channel_id ?? "");
      setManualId("");
    } catch (err) {
      setError((err as Error).message);
    }
  }, [influencer.id]);

  useEffect(() => {
    void loadMapping();
  }, [loadMapping]);

  const pickConnection = (value: string) => {
    setConnectionId(value);
    setChannels([]);
    setChannelId(value === String(mapping?.connection_id) ? (mapping?.channel_id ?? "") : "");
    setManualId("");
    setSaved(false);
    setError(null);
  };

  const loadChannels = async () => {
    if (!connectionId) return;
    setBusy(true);
    setError(null);
    try {
      setChannels(await api.listChannels(Number(connectionId)));
    } catch (err) {
      setError((err as Error).message);
      await onChanged(); // the sign-in may just have been found dead
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    const id = channelId || manualId.trim();
    if (!connectionId || !id) return;
    const channel = channels.find((c) => c.id === id);
    setBusy(true);
    setError(null);
    try {
      await api.setChannelMapping(influencer.id, Number(connectionId), id, channel?.name ?? id);
      await loadMapping();
      setSaved(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const clear = async () => {
    setBusy(true);
    setSaved(false);
    setError(null);
    try {
      await api.deleteChannelMapping(influencer.id);
      await loadMapping();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const chosenId = channelId || manualId.trim();
  const unchanged = connectionId === String(mapping?.connection_id) && chosenId === mapping?.channel_id;
  const options = channels.map((c) => ({ value: c.id, label: `${c.name} (${c.service})` }));
  // The saved channel is offered even before the channels are loaded.
  if (mapping && connectionId === String(mapping.connection_id) && !channels.some((c) => c.id === mapping.channel_id)) {
    options.unshift({ value: mapping.channel_id, label: mapping.channel_name });
  }
  const dead = connections.some((c) => c.id === mapping?.connection_id && c.needs_reconnect);

  return (
    <li className="row model-row">
      <div className="model-row-text">
        <span className="row-title">
          {influencer.name}
          {dead && <span className="badge warn">Reconnect needed</span>}
        </span>
        <span className="row-meta">
          {mapping ? `${mapping.channel_name} · ${mapping.label || mapping.provider}` : "no channel of its own: publishes through the default BUFFER_API_KEY account, if one is set"}
        </span>
        <div className="influencer-channel-form">
          <Dropdown
            value={String(connectionId)}
            onChange={pickConnection}
            aria-label={`Connection for ${influencer.name}`}
            placeholder="Choose a connection"
            options={connections.map((c) => ({ value: String(c.id), label: `${c.label || c.provider} (${c.provider})` }))}
          />
          <button className="button ghost" onClick={() => void loadChannels()} disabled={busy || !connectionId}>
            <RefreshCw size={16} /> Load channels
          </button>
          <Dropdown
            value={channelId}
            onChange={(value) => {
              setChannelId(value);
              setManualId("");
              setSaved(false);
            }}
            aria-label={`Channel for ${influencer.name}`}
            placeholder="Choose a channel"
            options={options}
          />
          <input
            value={manualId}
            onChange={(e) => {
              setManualId(e.target.value);
              setChannelId("");
              setSaved(false);
            }}
            placeholder="or paste a channel id"
            aria-label={`Manual channel id for ${influencer.name}`}
          />
          <button className="button primary" onClick={() => void save()} disabled={busy || !connectionId || !chosenId || unchanged}>
            Save
          </button>
          <button className="button ghost danger" onClick={() => void clear()} disabled={busy || !mapping}>
            Clear
          </button>
        </div>
        {saved && <p className="hint" role="status">Saved.</p>}
        {error && <p className="error-text">{error}</p>}
      </div>
    </li>
  );
}
