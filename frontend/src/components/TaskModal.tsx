import { useEffect, useState } from "react";
import { api } from "../api";
import { href } from "../route";
import type { Chat, Influencer, Routine, Schedule } from "../types";
import { Dropdown } from "./Dropdown";
import { Modal } from "./Modal";
import { TIME_PATTERN, TimeField } from "./TimeField";

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const FREQUENCIES = [
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "monthly", label: "Monthly" },
];

interface Props {
  influencers: Influencer[];
  /** The task being edited; a new one is created without it. */
  task?: Routine;
  onClose: () => void;
  onSaved: () => void;
}

export function TaskModal({ influencers, task, onClose, onSaved }: Props) {
  // A run without a persona is skipped, so only influencers that have one can be picked.
  const ready = influencers.filter((i) => i.slug);
  const [instruction, setInstruction] = useState(task?.instruction ?? "");
  const [influencerId, setInfluencerId] = useState<number | null>(task?.influencer_id ?? null);
  const [frequency, setFrequency] = useState<Schedule["frequency"]>(task?.frequency ?? "daily");
  const [time, setTime] = useState(task?.time ?? "09:00");
  const [weekday, setWeekday] = useState(task?.frequency === "weekly" ? task.day : 0);
  const [monthDay, setMonthDay] = useState(task?.frequency === "monthly" ? task.day : 1);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The chats of the task's past runs; null until they've loaded.
  const [runs, setRuns] = useState<Chat[] | null>(null);
  const taskId = task?.id;

  useEffect(() => {
    if (taskId === undefined) return;
    api.listRoutineRuns(taskId).then(setRuns, (err: Error) => setError(err.message));
  }, [taskId]);

  const chosenId = influencerId ?? ready[0]?.id ?? null;
  const canSave = !saving && chosenId !== null && instruction.trim() !== "" && TIME_PATTERN.test(time);

  const save = async () => {
    if (chosenId === null) return;
    const schedule: Schedule =
      frequency === "daily"
        ? { frequency, time, day: null }
        : { frequency, time, day: frequency === "weekly" ? weekday : monthDay };
    setSaving(true);
    setError(null);
    try {
      const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
      // A new time is meant where the user is now; otherwise the task keeps its zone.
      if (task) await api.updateRoutine(task.id, instruction, schedule, time === task.time ? task.timezone : here);
      else await api.createRoutine(chosenId, instruction, schedule, here);
      onSaved();
    } catch (err) {
      setError((err as Error).message);
      setSaving(false);
    }
  };

  return (
    <Modal
      title={task ? "Edit Task" : "New Task"}
      onClose={onClose}
      footer={
        <>
          <button className="button ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="button primary" onClick={() => void save()} disabled={!canSave}>
            {saving ? "Saving…" : task ? "Save changes" : "Create task"}
          </button>
        </>
      }
    >
      <div className="form">
        <div className="task-describe">
          <textarea
            autoFocus
            rows={4}
            maxLength={2000}
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="Describe your task…"
            aria-label="Task description"
          />
        </div>

        <div className="task-section">
          <h3>Influencer</h3>
          <Dropdown
            value={chosenId === null ? "" : String(chosenId)}
            onChange={(value) => setInfluencerId(Number(value))}
            aria-label="Influencer"
            placeholder="No influencer has a persona yet"
            disabled={task !== undefined || ready.length === 0}
            options={ready.map((i) => ({ value: String(i.id), label: i.name }))}
          />
        </div>

        <div className="task-section">
          <h3>Schedule</h3>
          <div className="schedule-fields">
            <Dropdown
              value={frequency}
              onChange={(value) => setFrequency(value as Schedule["frequency"])}
              aria-label="Repeats"
              options={FREQUENCIES}
            />
            {frequency === "weekly" && (
              <Dropdown
                value={String(weekday)}
                onChange={(value) => setWeekday(Number(value))}
                aria-label="Day of the week"
                options={WEEKDAYS.map((label, i) => ({ value: String(i), label }))}
              />
            )}
            {frequency === "monthly" && (
              <Dropdown
                value={String(monthDay)}
                onChange={(value) => setMonthDay(Number(value))}
                aria-label="Day of the month"
                options={Array.from({ length: 31 }, (_, i) => ({ value: String(i + 1), label: `Day ${i + 1}` }))}
              />
            )}
            <TimeField value={time} onChange={setTime} />
          </div>
          <p className="hint">
            Runs while Lumora is running; a missed run starts when it's back.
            {frequency === "monthly" && monthDay > 28 && " Shorter months run on their last day."}
          </p>
        </div>

        {task && (
          <div className="task-section">
            <h3>Runs</h3>
            {runs?.length === 0 && <p className="hint">No runs yet.</p>}
            <ul className="run-list">
              {runs?.map((run) => (
                <li key={run.id}>
                  <a className="sub-item" href={href({ view: "chat", id: run.id })}>
                    {new Date(run.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        )}

        {error && <p className="error-text">{error}</p>}
      </div>
    </Modal>
  );
}
