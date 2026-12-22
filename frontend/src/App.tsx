import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { PanelLeft } from "lucide-react";
import { api } from "./api";
import { navigate, useRoute } from "./route";
import type { Chat, Influencer } from "./types";
import { ChatView } from "./components/ChatView";
import { ConnectorDetailView } from "./components/ConnectorDetailView";
import { ConnectorsView } from "./components/ConnectorsView";
import { ModelsView } from "./components/ModelsView";
import { NewChatHome } from "./components/NewChatHome";
import { NewInfluencerModal } from "./components/NewInfluencerModal";
import { ScheduledView } from "./components/ScheduledView";
import { Sidebar } from "./components/Sidebar";
import { SkillsView } from "./components/SkillsView";

// FullCalendar is the heaviest dependency and only this page needs it, so it loads on first visit.
const CalendarView = lazy(() => import("./components/CalendarView").then((m) => ({ default: m.CalendarView })));

/** The first message of a chat started from the front page, handed to its ChatView. */
interface PendingMessage {
  chatId: number;
  text: string;
}

const SELECTED_INFLUENCER_KEY = "lumora.selectedInfluencerId";
const EXPANDED_INFLUENCERS_KEY = "lumora.expandedInfluencerIds";

function loadSelectedId(): number | null {
  const value = Number(localStorage.getItem(SELECTED_INFLUENCER_KEY));
  return Number.isInteger(value) && value > 0 ? value : null;
}

function loadExpandedIds(): Set<number> {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(EXPANDED_INFLUENCERS_KEY) ?? "[]");
    return new Set(Array.isArray(ids) ? ids.filter(Number.isInteger) : []);
  } catch {
    return new Set();
  }
}

export default function App() {
  const route = useRoute();
  const [influencers, setInfluencers] = useState<Influencer[]>([]);
  const [chat, setChat] = useState<Chat | null>(null);
  const [chatsByInfluencer, setChatsByInfluencer] = useState<Record<number, Chat[]>>({});
  const [expandedIds, setExpandedIds] = useState<Set<number>>(loadExpandedIds);
  // The influencer picked in the front page's dropdown; follows the chat you're in.
  const [selectedId, setSelectedId] = useState<number | null>(loadSelectedId);
  const [pendingMessage, setPendingMessage] = useState<PendingMessage | null>(null);
  const [showNewInfluencer, setShowNewInfluencer] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const refreshInfluencers = useCallback(async () => {
    try {
      setInfluencers(await api.listInfluencers());
      setLoadError(null);
    } catch (err) {
      setLoadError(`Can't reach the backend: ${(err as Error).message}`);
    }
  }, []);

  const loadChats = useCallback(async (influencerId: number) => {
    let chats: Chat[] = [];
    try {
      chats = await api.listChats(influencerId);
    } catch (err) {
      setLoadError(`Couldn't load chats: ${(err as Error).message}`);
    }
    setChatsByInfluencer((previous) => ({ ...previous, [influencerId]: chats }));
  }, []);

  const setExpanded = useCallback((influencerId: number, expanded: boolean) => {
    setExpandedIds((previous) => {
      if (previous.has(influencerId) === expanded) return previous;
      const next = new Set(previous);
      if (expanded) next.add(influencerId);
      else next.delete(influencerId);
      return next;
    });
  }, []);

  useEffect(() => {
    void refreshInfluencers();
  }, [refreshInfluencers]);

  // Remember what's expanded, and fetch the chats of anything expanded that hasn't loaded yet.
  useEffect(() => {
    localStorage.setItem(EXPANDED_INFLUENCERS_KEY, JSON.stringify([...expandedIds]));
    expandedIds.forEach((id) => {
      if (!(id in chatsByInfluencer)) void loadChats(id);
    });
  }, [expandedIds, chatsByInfluencer, loadChats]);

  useEffect(() => {
    if (selectedId !== null) localStorage.setItem(SELECTED_INFLUENCER_KEY, String(selectedId));
  }, [selectedId]);

  // The worker adds a chat for every scheduled run, unprompted, so the open lists are re-read.
  useEffect(() => {
    const timer = setInterval(() => {
      expandedIds.forEach((id) => {
        api.listChats(id).then(
          (chats) => setChatsByInfluencer((previous) => ({ ...previous, [id]: chats })),
          () => {}, // the list on screen stays; the next tick tries again
        );
      });
    }, 30_000);
    return () => clearInterval(timer);
  }, [expandedIds]);

  // The chat the route points at. Opening one expands its influencer in the sidebar.
  const chatId = route.view === "chat" ? route.id : null;
  useEffect(() => {
    if (chatId === null) {
      setChat(null);
      return;
    }
    let cancelled = false;
    api
      .getChat(chatId)
      .then((loaded) => {
        if (cancelled) return;
        setChat(loaded);
        setSelectedId(loaded.influencer_id);
        setExpanded(loaded.influencer_id, true);
      })
      .catch(() => !cancelled && navigate({ view: "home" }));
    return () => {
      cancelled = true;
    };
  }, [chatId, setExpanded]);

  const chatInfluencer = influencers.find((i) => i.id === chat?.influencer_id) ?? null;

  const startChat = async (influencerId: number, firstMessage: string) => {
    const created = await api.createChat(influencerId);
    setPendingMessage({ chatId: created.id, text: firstMessage });
    await loadChats(influencerId);
    navigate({ view: "chat", id: created.id });
  };

  const openNewChat = (influencerId?: number) => {
    if (influencerId !== undefined) setSelectedId(influencerId);
    navigate({ view: "home" });
  };

  const toggleInfluencer = (influencerId: number) => setExpanded(influencerId, !expandedIds.has(influencerId));

  const deleteChat = async (target: Chat) => {
    if (!window.confirm(`Delete "${target.title}"?`)) return;
    await api.deleteChat(target.id);
    await loadChats(target.influencer_id);
    if (chatId === target.id) navigate({ view: "home" });
  };

  const deleteInfluencer = async (target: Influencer) => {
    const files = target.slug ? ` The persona files in src/influencers/${target.slug} are kept.` : "";
    if (!window.confirm(`Remove ${target.name}, its chats and its scheduled tasks from Lumora?${files}`)) return;
    await api.deleteInfluencer(target.id);
    setExpanded(target.id, false);
    await refreshInfluencers();
    if (chat?.influencer_id === target.id) navigate({ view: "home" });
  };

  const renderMain = () => {
    switch (route.view) {
      case "skills":
        return <SkillsView />;
      case "models":
        return <ModelsView />;
      case "calendar":
        return (
          <Suspense fallback={null}>
            <CalendarView />
          </Suspense>
        );
      case "scheduled":
        return (
          <ScheduledView
            influencers={influencers}
            onChatsChanged={(influencerId) => void loadChats(influencerId)}
          />
        );
      case "connectors":
        return <ConnectorsView />;
      case "connector":
        return <ConnectorDetailView key={route.name} name={route.name} />;
      case "chat":
        return chat && chatInfluencer && chat.id === route.id ? (
          <ChatView
            key={chat.id}
            chat={chat}
            influencer={chatInfluencer}
            initialMessage={pendingMessage?.chatId === chat.id ? pendingMessage.text : undefined}
            onInitialMessageSent={() => setPendingMessage(null)}
            onActivity={() => {
              void loadChats(chat.influencer_id);
              void refreshInfluencers();
            }}
          />
        ) : null;
      default:
        return (
          <NewChatHome
            influencers={influencers}
            selectedId={selectedId}
            onSelect={setSelectedId}
            onStart={startChat}
            onNewInfluencer={() => setShowNewInfluencer(true)}
          />
        );
    }
  };

  return (
    <div className="app">
      {sidebarOpen && (
        <Sidebar
          route={route}
          influencers={influencers}
          expandedIds={expandedIds}
          chatsByInfluencer={chatsByInfluencer}
          onToggleInfluencer={toggleInfluencer}
          onNewChat={openNewChat}
          onNewInfluencer={() => setShowNewInfluencer(true)}
          onDeleteChat={(c) => void deleteChat(c)}
          onDeleteInfluencer={(i) => void deleteInfluencer(i)}
          onCollapse={() => setSidebarOpen(false)}
        />
      )}
      <main className="main">
        {!sidebarOpen && (
          <button className="icon-button floating" onClick={() => setSidebarOpen(true)} aria-label="Open sidebar">
            <PanelLeft size={18} />
          </button>
        )}
        {loadError && <div className="banner-error">{loadError}</div>}
        {renderMain()}
      </main>

      {showNewInfluencer && (
        <NewInfluencerModal
          onClose={() => setShowNewInfluencer(false)}
          onCreated={(created) => {
            setShowNewInfluencer(false);
            void refreshInfluencers();
            setExpanded(created.id, true);
            openNewChat(created.id);
          }}
        />
      )}
    </div>
  );
}
