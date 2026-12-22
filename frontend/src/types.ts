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
  /** The scheduled task this chat is a run of; null for an ordinary chat. */
  routine_id: number | null;
}

/** One row of a chat transcript, as history returns it and as the stream emits it. */
export type ChatItem =
  | { type: "message"; role: "user" | "assistant"; content: string }
  | { type: "tool_call"; name: string; args: Record<string, unknown> }
  | { type: "step"; name: string }
  | { type: "error"; message: string };

export type ProfileKey = "CHARACTER" | "PERSONALITY" | "BACKSTORY";

export interface ReviewProfile {
  key: ProfileKey;
  /** Approved in an earlier round of this review. */
  approved: boolean;
  /** The profile's summary: a list of phrases per field. */
  fields: Record<string, string[]>;
}

/** A new persona waiting for the user's verdict. */
export interface PersonaReview {
  /** Changes with every round of review. */
  id: string;
  influencer_name: string;
  profiles: ReviewProfile[];
  images: string[];
}

export type StreamEvent =
  | ChatItem
  | { type: "history"; items: ChatItem[] }
  | { type: "influencer_linked"; slug: string }
  | { type: "done" };

export interface ModelOption {
  id: string;
  name: string;
  /** Ready to show, e.g. "$0.15 / 1M tokens". Null where OpenRouter lists none. */
  price: { input: string | null; output: string | null } | null;
}

export interface ModelGroup {
  id: string;
  label: string;
  used_by: string;
  model: string;
  /** False once a fetched list no longer contains the selected model. */
  listed: boolean;
  options: ModelOption[];
}

export interface ModelSettings {
  groups: ModelGroup[];
  fetched_at: string | null;
}

/** The model the orchestrator currently runs on. */
export interface OrchestratorModel {
  id: string;
  name: string;
}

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

export interface ProviderField {
  key: string;
  label: string;
  secret: boolean;
}

export interface ProviderOption {
  name: string;
  display_name: string;
  description: string;
  /** An image URL or a short text mark; empty means a letter avatar. */
  icon: string;
  transport: string;
  connected: boolean;
  connection_count: number;
  reconnect_count: number;
  auth: {
    kind: "oauth" | "api_key";
    /** Where to register an app for this provider, when it publishes one. */
    registration: string | null;
    fields: ProviderField[];
  };
}

/** A provider with its own connections, as the detail endpoint returns it. */
export interface ProviderDetail extends ProviderOption {
  connections: ConnectionInfo[];
}

export interface ToolInfo {
  name: string;
}

/** A saved publishing connection. Credentials are never returned. */
export interface ConnectionInfo {
  id: number;
  provider: string;
  label: string;
  auth_type: string;
  created_at: string;
  updated_at: string;
  needs_reconnect: boolean;
}

export interface ChannelInfo {
  id: string;
  name: string;
  service: string;
}

/** The channel an influencer publishes to, as the backend returns it. */
export interface ChannelMapping {
  connection_id: number;
  channel_id: string;
  channel_name: string;
  provider: string;
  label: string;
  connection_updated_at: string;
}

/** One planned post from an influencer's CALENDAR.json. */
export interface CalendarPost {
  id: string;
  /** A plain local date, YYYY-MM-DD. */
  date: string;
  influencer_id: number;
  influencer_name: string;
  theme: string;
  content_type: string;
  platforms: string[];
  /** PLANNED, POSTED or whatever the calendar says. */
  status: string;
  caption: string;
  asset_links: string[];
  notes: string;
}

export type Schedule =
  | { frequency: "daily"; time: string; day: null }
  /** `day` is the weekday, Monday being 0. */
  | { frequency: "weekly"; time: string; day: number }
  /** `day` is the day of the month; a month without it runs on its last day. */
  | { frequency: "monthly"; time: string; day: number };

/** A scheduled task. */
export type Routine = Schedule & {
  id: number;
  influencer_id: number;
  instruction: string;
  timezone: string;
  next_run_at: string;
  active: 0 | 1;
};

export interface CalendarResponse {
  posts: CalendarPost[];
  /** Calendar files or entries the server skipped, in words. */
  warnings: string[];
}
