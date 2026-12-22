import { useCallback, useEffect, useState } from "react";
import * as Menu from "@radix-ui/react-dropdown-menu";
import { Clock, MoreHorizontal, Pause, Pencil, Play, Plus, Search, Trash2 } from "lucide-react";
import { api } from "../api";
import type { Influencer, Routine } from "../types";
import { TaskModal, WEEKDAYS } from "./TaskModal";

const TABS = [
  { label: "Scheduled", active: 1 },
  { label: "Paused", active: 0 },
] as const;

function describeSchedule(task: Routine): string {
  if (task.frequency === "daily") return `Daily at ${task.time}`;
  if (task.frequency === "weekly") return `Every ${WEEKDAYS[task.day]} at ${task.time}`;
  return `Monthly on day ${task.day} at ${task.time}`;
}

interface Props {
  influencers: Influencer[];
  /** Running or deleting a task changes the influencer's chat list, which the sidebar has to reload. */
  onChatsChanged: (influencerId: number) => void;
}

export function ScheduledView({ influencers, onChatsChanged }: Props) {
  const [tasks, setTasks] = useState<Routine[] | null>(null);
  const [active, setActive] = useState<0 | 1>(1);
  const [query, setQuery] = useState("");
  // The task in the form: "new", one being edited, or none when the form is closed.
  const [form, setForm] = useState<Routine | "new" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setTasks(await api.listRoutines());
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (action: () => Promise<unknown>, done?: string) => {
    setError(null);
    setNotice(null);
    try {
      await action();
      setNotice(done ?? null);
      await load();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const words = query.trim().toLowerCase();
  const shown = tasks?.filter((t) => t.active === active && t.instruction.toLowerCase().includes(words));

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Scheduled tasks</h1>
          <p className="muted">Run instructions on a recurring basis</p>
        </div>
        <button className="button primary" onClick={() => setForm("new")}>
          <Plus size={16} /> New task
        </button>
      </header>

      <div className="segmented" role="tablist">
        {TABS.map((tab) => (
          <button key={tab.label} role="tab" aria-selected={active === tab.active} onClick={() => setActive(tab.active)}>
            {tab.label}
          </button>
        ))}
      </div>

      <div className="toolbar">
        <div className="search-field">
          <Search size={16} className="muted" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search scheduled tasks" />
        </div>
      </div>

      {error && <p className="error-text">{error}</p>}
      {notice && <p className="hint">{notice}</p>}
      {shown?.length === 0 && (
        <p className="hint">{words ? "No task matches." : active ? "No scheduled tasks yet." : "No paused tasks."}</p>
      )}

      <ul className="row-list">
        {shown?.map((task) => (
          <li key={task.id} className="row task-row">
            <button
              className="row-main"
              onClick={() => setForm(task)}
              title={`Next run: ${task.active ? new Date(task.next_run_at).toLocaleString() : "paused"}`}
            >
              <Clock size={18} className="muted" />
              <span className="row-title truncate">{task.instruction}</span>
              <span className="row-meta">{describeSchedule(task)}</span>
              <span className="muted task-owner truncate">{influencers.find((i) => i.id === task.influencer_id)?.name}</span>
            </button>
            <button
              className="icon-button"
              aria-label="Run now"
              title="Run now"
              onClick={() =>
                void act(async () => {
                  await api.runRoutine(task.id);
                  onChatsChanged(task.influencer_id);
                }, "Run queued. It has a new chat of its own.")
              }
            >
              <Play size={16} />
            </button>
            <Menu.Root>
              <Menu.Trigger className="icon-button" aria-label="More actions">
                <MoreHorizontal size={16} />
              </Menu.Trigger>
              <Menu.Portal>
                <Menu.Content className="dropdown-menu" align="end" sideOffset={6}>
                  <Menu.Item className="dropdown-item action" onSelect={() => setForm(task)}>
                    <Pencil size={15} /> Edit
                  </Menu.Item>
                  <Menu.Item
                    className="dropdown-item action"
                    onSelect={() => void act(() => api.setRoutineActive(task.id, !task.active))}
                  >
                    {task.active ? <Pause size={15} /> : <Play size={15} />} {task.active ? "Pause" : "Resume"}
                  </Menu.Item>
                  <Menu.Item
                    className="dropdown-item danger"
                    onSelect={() => {
                      if (window.confirm("Delete this scheduled task? Its past runs are kept as ordinary chats.")) {
                        void act(async () => {
                          await api.deleteRoutine(task.id);
                          onChatsChanged(task.influencer_id);
                        });
                      }
                    }}
                  >
                    <Trash2 size={15} /> Delete
                  </Menu.Item>
                </Menu.Content>
              </Menu.Portal>
            </Menu.Root>
          </li>
        ))}
      </ul>

      {form && (
        <TaskModal
          influencers={influencers}
          task={form === "new" ? undefined : form}
          onClose={() => setForm(null)}
          onSaved={() => {
            setForm(null);
            if (form === "new") setActive(1);
            void load();
          }}
        />
      )}
    </div>
  );
}
