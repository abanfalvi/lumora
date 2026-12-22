import { useEffect, useMemo, useState } from "react";
import FullCalendar from "@fullcalendar/react";
import dayGridPlugin from "@fullcalendar/daygrid";
import type { EventInput } from "@fullcalendar/core";
import { api } from "../api";
import type { CalendarPost, CalendarResponse } from "../types";
import { Dropdown } from "./Dropdown";
import { Modal } from "./Modal";

// Entries only carry dates, so week and day are day grids too: an hourly grid would sit empty.
const VIEWS = ["dayGridMonth", "dayGridWeek", "dayGridDay"];
const VIEW_KEY = "lumora.calendar.mode";
const savedView = () => {
  const saved = localStorage.getItem(VIEW_KEY);
  return saved && VIEWS.includes(saved) ? saved : "dayGridMonth";
};

const isPosted = (post: CalendarPost) => post.status.toUpperCase() === "POSTED";
const isImage = (link: string) => /\.(png|jpe?g|gif|webp|avif)(\?|#|$)/i.test(link);

export function CalendarView() {
  const [data, setData] = useState<CalendarResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [influencerId, setInfluencerId] = useState<number | null>(null);
  const [open, setOpen] = useState<CalendarPost | null>(null);
  const [initialView] = useState(savedView);

  useEffect(() => {
    api.getCalendar().then(setData, (err: Error) => setError(err.message));
  }, []);

  const influencers = useMemo(() => {
    const names = new Map<number, string>();
    for (const post of data?.posts ?? []) names.set(post.influencer_id, post.influencer_name);
    return [...names].sort((a, b) => a[1].localeCompare(b[1]));
  }, [data]);

  const events = useMemo<EventInput[]>(
    () =>
      (data?.posts ?? [])
        .filter((post) => influencerId === null || post.influencer_id === influencerId)
        .map((post) => ({
          id: `${post.influencer_id}-${post.id}`,
          title: post.theme,
          start: post.date,
          allDay: true,
          classNames: isPosted(post) ? ["posted"] : [],
          extendedProps: { post },
        })),
    [data, influencerId],
  );

  return (
    <div className="page calendar-page">
      <header className="page-header">
        <div>
          <h1>Calendar</h1>
          <p className="muted">Every influencer's planned posts. Posted ones are green.</p>
        </div>
      </header>

      <div className="toolbar">
        <Dropdown
          value={influencerId === null ? "all" : String(influencerId)}
          onChange={(value) => setInfluencerId(value === "all" ? null : Number(value))}
          aria-label="Influencer"
          options={[
            { value: "all", label: "All influencers" },
            ...influencers.map(([id, name]) => ({ value: String(id), label: name })),
          ]}
        />
      </div>

      {error && <p className="error-text">Couldn't load the calendar: {error}</p>}
      {data && data.warnings.length > 0 && (
        <div className="banner-error calendar-warnings">
          {data.warnings.map((warning) => (
            <div key={warning}>{warning}</div>
          ))}
        </div>
      )}
      {data && data.posts.length === 0 && (
        <p className="hint">No planned posts yet. A content calendar shows up here once an influencer has one.</p>
      )}

      <FullCalendar
        plugins={[dayGridPlugin]}
        initialView={initialView}
        headerToolbar={{ left: "prev,next today", center: "title", right: "dayGridMonth,dayGridWeek,dayGridDay" }}
        buttonText={{ today: "Today", month: "Month", week: "Week", day: "Day" }}
        firstDay={1}
        height="auto"
        views={{ dayGridMonth: { dayMaxEvents: 4 } }}
        events={events}
        eventInteractive
        datesSet={({ view }) => localStorage.setItem(VIEW_KEY, view.type)}
        eventClick={({ event }) => setOpen(event.extendedProps.post)}
        eventContent={({ event }) => {
          const post: CalendarPost = event.extendedProps.post;
          return (
            <div className="calendar-chip" title={`${post.influencer_name}: ${post.theme}`}>
              {/* Only the first name, so the theme keeps the room in a narrow cell. */}
              {influencerId === null && <span className="calendar-chip-who">{post.influencer_name.split(" ")[0]} </span>}
              {post.theme}
            </div>
          );
        }}
      />

      {open && <PostDetails post={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function PostDetails({ post, onClose }: { post: CalendarPost; onClose: () => void }) {
  // new Date("YYYY-MM-DD") parses as UTC midnight; build the local day instead.
  const [y, m, d] = post.date.split("-").map(Number);
  const date = new Date(y, m - 1, d).toLocaleDateString(undefined, {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  return (
    <Modal title={`${post.influencer_name} · ${date}`} onClose={onClose} wide>
      <p className="calendar-theme">{post.theme}</p>
      <dl className="calendar-fields">
        <dt>Status</dt>
        <dd>
          <span className={`badge calendar-status ${isPosted(post) ? "posted" : ""}`}>{post.status}</span>
        </dd>
        <dt>Influencer</dt>
        <dd>{post.influencer_name}</dd>
        <dt>Date</dt>
        <dd>{post.date}</dd>
        <dt>Content type</dt>
        <dd>{post.content_type || "—"}</dd>
        <dt>Platforms</dt>
        <dd>{post.platforms.join(", ") || "—"}</dd>
        <dt>ID</dt>
        <dd>
          <code>{post.id}</code>
        </dd>
        <dt>Caption</dt>
        <dd className="calendar-prose">{post.caption || <span className="muted">No caption yet</span>}</dd>
        <dt>Notes</dt>
        <dd className="calendar-prose">{post.notes || <span className="muted">—</span>}</dd>
        <dt>Assets</dt>
        <dd>
          {post.asset_links.length === 0 && <span className="muted">None yet</span>}
          {post.asset_links.map((link) => (
            <a key={link} className="calendar-asset" href={link} target="_blank" rel="noreferrer">
              {isImage(link) && <img src={link} alt="" />}
              <span>{link}</span>
            </a>
          ))}
        </dd>
      </dl>
    </Modal>
  );
}
