import { SquarePen, Trash2 } from "lucide-react";
import { timeAgo } from "../format";
import { href } from "../route";
import type { Chat, Influencer } from "../types";
import { Avatar } from "./Avatar";

interface Props {
  influencers: Influencer[];
  expandedIds: ReadonlySet<number>;
  chatsByInfluencer: Readonly<Record<number, Chat[]>>;
  activeChatId: number | null;
  onToggle: (influencerId: number) => void;
  onNewChat: (influencerId: number) => void;
  onDeleteChat: (chat: Chat) => void;
  onDeleteInfluencer: (influencer: Influencer) => void;
}

/** Influencers in the sidebar: clicking one shows or hides its chats in place. */
export function InfluencerList({
  influencers,
  expandedIds,
  chatsByInfluencer,
  activeChatId,
  onToggle,
  onNewChat,
  onDeleteChat,
  onDeleteInfluencer,
}: Props) {
  return (
    <ul className="influencer-list">
      {influencers.map((influencer) => {
        const expanded = expandedIds.has(influencer.id);
        const chats = chatsByInfluencer[influencer.id];
        return (
          <li key={influencer.id}>
            <div className="hover-row">
              <button
                className="nav-item"
                onClick={() => onToggle(influencer.id)}
                aria-expanded={expanded}
                title={influencer.blurb || influencer.description || influencer.name}
              >
                <Avatar influencer={influencer} open={expanded} />
                <span className="truncate">{influencer.name}</span>
                {!influencer.slug && <span className="badge">draft</span>}
              </button>
              <div className="hover-actions">
                <button
                  className="icon-button small"
                  onClick={() => onNewChat(influencer.id)}
                  aria-label={`New chat with ${influencer.name}`}
                  title="New chat"
                >
                  <SquarePen size={14} />
                </button>
                <button
                  className="icon-button small danger"
                  onClick={() => onDeleteInfluencer(influencer)}
                  aria-label={`Remove ${influencer.name}`}
                  title="Remove"
                >
                  <Trash2 size={14} />
                </button>
              </div>
            </div>

            {expanded && chats && (
              <ul className="chat-sublist">
                {chats.length === 0 && (
                  <li>
                    <button className="sub-item muted" onClick={() => onNewChat(influencer.id)}>
                      No chats yet. Start one
                    </button>
                  </li>
                )}
                {chats.map((chat) => (
                  <li key={chat.id} className="hover-row">
                    <a
                      className={`sub-item truncate ${chat.id === activeChatId ? "active" : ""}`}
                      href={href({ view: "chat", id: chat.id })}
                      title={`${chat.title} · ${timeAgo(chat.updated_at)}`}
                    >
                      {chat.title}
                    </a>
                    <div className="hover-actions">
                      <button
                        className="icon-button small danger"
                        onClick={() => onDeleteChat(chat)}
                        aria-label={`Delete chat ${chat.title}`}
                        title="Delete chat"
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ul>
  );
}
