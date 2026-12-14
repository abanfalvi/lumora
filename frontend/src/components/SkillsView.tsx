import { useCallback, useEffect, useMemo, useState } from "react";
import { ClipboardPaste, FlaskConical, Search, Sparkles } from "lucide-react";
import { api } from "../api";
import type { SkillAgent, SkillSummary } from "../types";
import { SkillEditor, type SkillEditorMode } from "./SkillEditor";

const ALL = "all";

export function SkillsView() {
  const [agents, setAgents] = useState<SkillAgent[]>([]);
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [query, setQuery] = useState("");
  const [agentFilter, setAgentFilter] = useState(ALL);
  const [editor, setEditor] = useState<SkillEditorMode | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [agentList, skillList] = await Promise.all([api.listSkillAgents(), api.listSkills()]);
      setAgents(agentList);
      setSkills(skillList);
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    return skills.filter(
      (s) =>
        (agentFilter === ALL || s.agent === agentFilter) &&
        (!q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q)),
    );
  }, [skills, query, agentFilter]);

  const shownAgents = agents.filter((a) => agentFilter === ALL || a.id === agentFilter);

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Skills</h1>
          <p className="muted">Instructions the specialist agents load on their next runs. Only the SM Content Writer accepts new or updated skills; the rest are read-only.</p>
        </div>
        <div className="page-header-actions">
          <button className="button" onClick={() => setEditor({ kind: "paste" })}>
            <ClipboardPaste size={16} /> Add manually
          </button>
          <button className="button primary" onClick={() => setEditor({ kind: "agent" })}>
            <Sparkles size={16} /> Create with agent
          </button>
        </div>
      </header>

      <div className="toolbar">
        <div className="search-field">
          <Search size={16} className="muted" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search for skills" />
        </div>
        <select value={agentFilter} onChange={(e) => setAgentFilter(e.target.value)} aria-label="Filter by agent">
          <option value={ALL}>All agents</option>
          {agents.map((a) => (
            <option key={a.id} value={a.id}>
              {a.label}
            </option>
          ))}
        </select>
      </div>

      {error && <p className="error-text">{error}</p>}

      {shownAgents.map((agent) => {
        const agentSkills = matches.filter((s) => s.agent === agent.id);
        if (query && agentSkills.length === 0) return null;
        return (
          <section key={agent.id} className="skill-group">
            <h3>
              {agent.label} <span className="muted">· {agent.department_label} · {agentSkills.length}</span>
              {!agent.editable && <span className="badge">read-only</span>}
              {!agent.loads_skills && <span className="badge warn">doesn't load skills yet</span>}
            </h3>
            {agentSkills.length === 0 ? (
              <p className="muted small">No skills yet.</p>
            ) : (
              <ul className="row-list">
                {agentSkills.map((skill) => (
                  <li key={`${skill.agent}/${skill.id}`} className="row">
                    <button className="row-main skill-row" onClick={() => setEditor({ kind: "edit", skill })}>
                      <FlaskConical size={16} className="muted" />
                      <span className="row-title">{skill.name}</span>
                      <span className="row-meta truncate">{skill.description}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        );
      })}

      {editor && (
        <SkillEditor
          mode={editor}
          agents={agents}
          onClose={() => setEditor(null)}
          onSaved={() => {
            setEditor(null);
            void load();
          }}
        />
      )}
    </div>
  );
}
