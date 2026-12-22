import { useState } from "react";
import { CalendarDays, ChevronDown, ChevronRight, Clock, Cpu, FlaskConical, PanelLeft, Plug, Plus, Search, Sparkles, SquarePen, X } from "lucide-react";
import { href, type Route } from "../route";
import type { Chat, Influencer } from "../types";
import { InfluencerList } from "./InfluencerList";
import { LogoMark } from "./Logo";

interface SidebarProps {
  route: Route;
  influencers: Influencer[];
  expandedIds: ReadonlySet<number>;
  chatsByInfluencer: Readonly<Record<number, Chat[]>>;
  onToggleInfluencer: (influencerId: number) => void;
  /** Open the front page, with this influencer selected if one is given. */
  onNewChat: (influencerId?: number) => void;
  onNewInfluencer: () => void;
  onDeleteChat: (chat: Chat) => void;
  onDeleteInfluencer: (influencer: Influencer) => void;
  onCollapse: () => void;
}
const CONTEXT_OPEN_KEY = "lumora.sidebar.contextOpen";

export function Sidebar({
  route,
  influencers,
  expandedIds,
  chatsByInfluencer,
  onToggleInfluencer,
  onNewChat,
  onNewInfluencer,
  onDeleteChat,
  onDeleteInfluencer,
  onCollapse,
}: SidebarProps) {
  const [query, setQuery] = useState<string | null>(null);
  const [contextOpen, setContextOpen] = useState(
    () =>
      route.view === "skills" ||
      route.view === "connectors" ||
      route.view === "connector" ||
      localStorage.getItem(CONTEXT_OPEN_KEY) === "true",
  );
  const toggleContext = () => {
    localStorage.setItem(CONTEXT_OPEN_KEY, String(!contextOpen));
    setContextOpen(!contextOpen);
  };
  const visible =
    query === null ? influencers : influencers.filter((i) => i.name.toLowerCase().includes(query.toLowerCase()));

  return (
    <aside className="sidebar">
      <div className="sidebar-top">
        <a className="brand" href={href({ view: "home" })}>
          <LogoMark />
          <span>Lumora</span>
          <ChevronDown size={14} className="muted" />
        </a>
        <div className="sidebar-top-actions">
          <button
            className="icon-button"
            onClick={() => setQuery(query === null ? "" : null)}
            aria-label="Search influencers"
          >
            <Search size={18} />
          </button>
          <button className="icon-button" onClick={onCollapse} aria-label="Collapse sidebar">
            <PanelLeft size={18} />
          </button>
        </div>
      </div>

      {query !== null && (
        <div className="sidebar-search">
          <Search size={14} className="muted" />
          <input autoFocus value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find an influencer" />
          <button className="icon-button small" onClick={() => setQuery(null)} aria-label="Close search">
            <X size={14} />
          </button>
        </div>
      )}

      <nav className="sidebar-nav">
        <button className="nav-item new-chat" onClick={() => onNewChat()}>
          <SquarePen size={18} /> New Chat
        </button>
        <button className="nav-item" onClick={toggleContext} aria-expanded={contextOpen}>
          <Sparkles size={18} /> Context
          <ChevronRight size={16} className={`chevron muted ${contextOpen ? "open" : ""}`} />
        </button>
        {contextOpen && (
          <ul className="nav-sublist">
            <li>
              <a className={`sub-item with-icon ${route.view === "skills" ? "active" : ""}`} href={href({ view: "skills" })}>
                <FlaskConical size={16} /> Skills
              </a>
            </li>
            <li>
              <a
                className={`sub-item with-icon ${route.view === "connectors" || route.view === "connector" ? "active" : ""}`}
                href={href({ view: "connectors" })}
              >
                <Plug size={16} /> Connectors
              </a>
            </li>
          </ul>
        )}
        <a className={`nav-item ${route.view === "models" ? "active" : ""}`} href={href({ view: "models" })}>
          <Cpu size={18} /> Models
        </a>
        <a className={`nav-item ${route.view === "calendar" ? "active" : ""}`} href={href({ view: "calendar" })}>
          <CalendarDays size={18} /> Calendar
        </a>
        <a className={`nav-item ${route.view === "scheduled" ? "active" : ""}`} href={href({ view: "scheduled" })}>
          <Clock size={18} /> Scheduled
        </a>
      </nav>

      <div className="sidebar-section">
        <div className="section-header">
          <span>Influencers</span>
          <button className="icon-button small" onClick={onNewInfluencer} aria-label="New influencer">
            <Plus size={16} />
          </button>
        </div>

        {influencers.length === 0 && (
          <button className="empty-cta" onClick={onNewInfluencer}>
            <Plus size={16} /> Create your first influencer
          </button>
        )}

        <InfluencerList
          influencers={visible}
          expandedIds={expandedIds}
          chatsByInfluencer={chatsByInfluencer}
          activeChatId={route.view === "chat" ? route.id : null}
          onToggle={onToggleInfluencer}
          onNewChat={onNewChat}
          onDeleteChat={onDeleteChat}
          onDeleteInfluencer={onDeleteInfluencer}
        />
      </div>
    </aside>
  );
}
