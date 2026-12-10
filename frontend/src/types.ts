export interface Influencer {
  id: number;
  name: string;
  description: string;
  /** Persona folder name; null until the persona workflow has created one. */
  slug: string | null;
  blurb: string;
  /** First generated sample image, once there is one. */
  avatar_url: string | null;
  created_at: string;
}

export interface Chat {
  id: number;
  influencer_id: number;
  title: string;
  thread_id: string;
  created_at: string;
  updated_at: string;
}

/** One row of a chat transcript, as history returns it and as the stream emits it. */
export type ChatItem =
  | { type: "message"; role: "user" | "assistant"; content: string }
  | { type: "tool_call"; name: string; args: Record<string, unknown> }
  | { type: "step"; name: string }
  | { type: "error"; message: string };

export type StreamEvent =
  | ChatItem
  | { type: "influencer_linked"; slug: string }
  | { type: "done" };

export interface SkillAgent {
  id: string;
  label: string;
  department: string;
  department_label: string;
  loads_skills: boolean;
  skill_count: number;
}

export interface SkillSummary {
  id: string;
  agent: string;
  agent_label: string;
  department: string;
  name: string;
  description: string;
}

export interface Skill extends SkillSummary {
  content: string;
}

export interface SkillDraft {
  name: string;
  content: string;
}
