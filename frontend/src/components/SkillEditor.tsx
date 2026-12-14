import { useEffect, useState } from "react";
import { Loader2, Sparkles, Trash2 } from "lucide-react";
import { api } from "../api";
import type { SkillAgent, SkillSummary } from "../types";
import { Modal } from "./Modal";

export type SkillEditorMode =
  | { kind: "paste" }
  | { kind: "agent" }
  | { kind: "edit"; skill: SkillSummary };

interface Props {
  mode: SkillEditorMode;
  agents: SkillAgent[];
  onClose: () => void;
  onSaved: () => void;
}

const TEMPLATE = `---
name: MY_SKILL
description: >
  What this skill does, and when the agent should use it.
---

# Skill title

## When to Use

- ...

## Workflow

1. ...
`;

const TITLES: Record<SkillEditorMode["kind"], string> = {
  paste: "Add a skill",
  agent: "Create a skill with an agent",
  edit: "Skill",
};

export function SkillEditor({ mode, agents, onClose, onSaved }: Props) {
  const editableAgents = agents.filter((a) => a.editable);
  const canEdit = mode.kind !== "edit" || (agents.find((a) => a.id === mode.skill.agent)?.editable ?? false);
  const [agent, setAgent] = useState(mode.kind === "edit" ? mode.skill.agent : editableAgents[0]?.id ?? "");
  const [content, setContent] = useState(mode.kind === "paste" ? TEMPLATE : "");
  const [requestText, setRequestText] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(mode.kind === "edit");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (mode.kind !== "edit") return;
    api
      .getSkill(mode.skill.agent, mode.skill.id)
      .then((skill) => setContent(skill.content))
      .catch((err: Error) => setError(err.message))
      .finally(() => setLoading(false));
  }, [mode]);

  const run = async (action: () => Promise<unknown>) => {
    setError(null);
    try {
      await action();
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const save = async () => {
    setSaving(true);
    await run(() =>
      mode.kind === "edit" ? api.updateSkill(mode.skill.agent, mode.skill.id, content) : api.createSkill(agent, content),
    );
    setSaving(false);
  };

  const remove = () => {
    if (mode.kind !== "edit") return;
    if (!window.confirm(`Delete ${mode.skill.name}? The ${mode.skill.agent_label} agent stops using it.`)) return;
    void run(() => api.deleteSkill(mode.skill.agent, mode.skill.id));
  };

  const draft = async () => {
    setDrafting(true);
    setError(null);
    try {
      setContent((await api.draftSkill(agent, requestText)).content);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setDrafting(false);
    }
  };

  const showEditor = mode.kind !== "agent" || content !== "";

  return (
    <Modal
      title={mode.kind === "edit" ? mode.skill.name : TITLES[mode.kind]}
      onClose={onClose}
      wide
      footer={
        <>
          {mode.kind === "edit" && canEdit && (
            <button className="button ghost danger push-left" onClick={remove}>
              <Trash2 size={16} /> Delete
            </button>
          )}
          <button className="button ghost" onClick={onClose}>
            Close
          </button>
          {showEditor && canEdit && (
            <button className="button primary" onClick={save} disabled={saving || loading || !content.trim()}>
              {saving ? "Saving…" : "Save skill"}
            </button>
          )}
        </>
      }
    >
      <div className="form">
        <label>
          Agent
          <select value={agent} onChange={(e) => setAgent(e.target.value)} disabled={mode.kind === "edit"}>
            {(mode.kind === "edit" ? agents : editableAgents).map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} · {a.department_label}
                {a.loads_skills ? "" : " (doesn't load skills yet)"}
              </option>
            ))}
          </select>
        </label>

        {mode.kind === "agent" && (
          <label>
            What should the skill teach the agent?
            <textarea
              rows={4}
              value={requestText}
              onChange={(e) => setRequestText(e.target.value)}
              placeholder="e.g. Before writing a caption, check the last three posts so hooks and emoji patterns don't repeat."
            />
            <div className="row-end">
              <button className="button" onClick={draft} disabled={drafting || !requestText.trim()}>
                {drafting ? <Loader2 className="spin" size={16} /> : <Sparkles size={16} />}
                {content ? "Draft again" : "Draft skill"}
              </button>
            </div>
          </label>
        )}

        {showEditor && (
          <label>
            {mode.kind === "agent" ? "Draft: review and edit before saving" : "SKILL.md"}
            {loading ? (
              <div className="center-fill muted">
                <Loader2 className="spin" size={18} />
              </div>
            ) : (
              <textarea className="code" rows={18} value={content} onChange={(e) => setContent(e.target.value)} spellCheck={false} readOnly={!canEdit} />
            )}
          </label>
        )}

        {mode.kind === "edit" && !canEdit && (
          <p className="hint">
            This agent's skills are read-only. Only the SM Content Writer accepts new or updated skills.
          </p>
        )}
        <p className="hint">
          The frontmatter needs a <code>name</code> (used as the file name) and a <code>description</code> that says
          when to use the skill.
        </p>
        {error && <p className="error-text">{error}</p>}
      </div>
    </Modal>
  );
}
