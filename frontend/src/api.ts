import type {
  CalendarResponse,
  ChannelInfo,
  ChannelMapping,
  Chat,
  ChatItem,
  ConnectionInfo,
  Influencer,
  ModelSettings,
  OrchestratorModel,
  PersonaReview,
  ProviderDetail,
  ProviderOption,
  Routine,
  Schedule,
  Skill,
  SkillAgent,
  SkillDraft,
  SkillSummary,
  StreamEvent,
  ToolInfo,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* the body wasn't JSON: keep the status text */
    }
    throw new ApiError(response.status, detail);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  listInfluencers: () => request<Influencer[]>("/api/influencers"),
  createInfluencer: (name: string, description: string) =>
    request<Influencer>("/api/influencers", json({ name, description })),
  deleteInfluencer: (id: number) => request<void>(`/api/influencers/${id}`, { method: "DELETE" }),

  listChats: (influencerId: number) => request<Chat[]>(`/api/influencers/${influencerId}/chats`),
  createChat: (influencerId: number) =>
    request<Chat>(`/api/influencers/${influencerId}/chats`, { method: "POST" }),
  getChat: (id: number) => request<Chat>(`/api/chats/${id}`),
  deleteChat: (id: number) => request<void>(`/api/chats/${id}`, { method: "DELETE" }),
  getMessages: (chatId: number) => request<ChatItem[]>(`/api/chats/${chatId}/messages`),
  stopTurn: (chatId: number) => request<void>(`/api/chats/${chatId}/stop`, { method: "POST" }),
  getReview: (chatId: number) => request<{ review: PersonaReview | null }>(`/api/chats/${chatId}/review`),

  getModels: () => request<ModelSettings>("/api/models"),
  getOrchestratorModel: () => request<OrchestratorModel>("/api/models/orchestrator"),
  refreshModels: () => request<ModelSettings>("/api/models/refresh", { method: "POST" }),
  selectModel: (group: string, model: string) =>
    request<ModelSettings>(`/api/models/${group}`, { method: "PUT", body: JSON.stringify({ model }) }),

  listSkillAgents: () => request<SkillAgent[]>("/api/skills/agents"),
  listSkills: () => request<SkillSummary[]>("/api/skills"),
  getSkill: (agent: string, id: string) => request<Skill>(`/api/skills/${agent}/${id}`),
  createSkill: (agent: string, content: string) =>
    request<SkillSummary>("/api/skills", json({ agent, content })),
  updateSkill: (agent: string, id: string, content: string) =>
    request<SkillSummary>(`/api/skills/${agent}/${id}`, { method: "PUT", body: JSON.stringify({ content }) }),
  deleteSkill: (agent: string, id: string) =>
    request<void>(`/api/skills/${agent}/${id}`, { method: "DELETE" }),
  draftSkill: (agent: string, requestText: string) =>
    request<SkillDraft>("/api/skills/draft", json({ agent, request: requestText })),

  listProviders: () => request<ProviderOption[]>("/api/connectors/providers"),
  getProvider: (name: string) => request<ProviderDetail>(`/api/connectors/providers/${name}`),
  listProviderTools: (name: string) => request<ToolInfo[]>(`/api/connectors/providers/${name}/tools`),
  listConnections: () => request<ConnectionInfo[]>("/api/connectors/connections"),
  createConnection: (provider: string, label: string, credentials: Record<string, string>) =>
    request<ConnectionInfo>("/api/connectors/connections", json({ provider, label, credentials })),
  testConnection: (provider: string, credentials: Record<string, string>) =>
    request<{ ok: boolean; error: string | null }>("/api/connectors/connections/test", json({ provider, credentials })),
  deleteConnection: (id: number) => request<void>(`/api/connectors/connections/${id}`, { method: "DELETE" }),
  listChannels: (connectionId: number) => request<ChannelInfo[]>(`/api/connectors/connections/${connectionId}/channels`),
  oauthStart: (provider: string, label: string, connectionId?: number) =>
    request<{ url: string }>(`/api/connectors/providers/${provider}/oauth/start?label=${encodeURIComponent(label)}${connectionId === undefined ? "" : `&connection_id=${connectionId}`}`),
  getChannelMapping: (influencerId: number) =>
    request<{ mapping: ChannelMapping | null }>(`/api/connectors/influencers/${influencerId}/channel`),
  setChannelMapping: (influencerId: number, connectionId: number, channelId: string, channelName: string) =>
    request<ChannelMapping>(`/api/connectors/influencers/${influencerId}/channel`, {
      method: "PUT",
      body: JSON.stringify({ connection_id: connectionId, channel_id: channelId, channel_name: channelName }),
    }),
  deleteChannelMapping: (influencerId: number) =>
    request<void>(`/api/connectors/influencers/${influencerId}/channel`, { method: "DELETE" }),

  getCalendar: () => request<CalendarResponse>("/api/calendar"),

  listRoutines: () => request<Routine[]>("/api/routines"),
  listRoutineRuns: (id: number) => request<Chat[]>(`/api/routines/${id}/runs`),
  createRoutine: (influencerId: number, instruction: string, schedule: Schedule, timezone: string) =>
    request<Routine>("/api/routines", json({ influencer_id: influencerId, instruction, timezone, ...schedule })),
  updateRoutine: (id: number, instruction: string, schedule: Schedule, timezone: string) =>
    request<Routine>(`/api/routines/${id}`, {
      method: "PUT",
      body: JSON.stringify({ instruction, timezone, ...schedule }),
    }),
  setRoutineActive: (id: number, active: boolean) =>
    request<Routine>(`/api/routines/${id}`, { method: "PATCH", body: JSON.stringify({ active }) }),
  runRoutine: (id: number) => request<void>(`/api/routines/${id}/run`, { method: "POST" }),
  deleteRoutine: (id: number) => request<void>(`/api/routines/${id}`, { method: "DELETE" }),
};

/**
 * A chat turn runs on the server whether or not anyone is reading it. Both calls
 * below yield its server-sent events, and aborting `signal` only stops reading.
 */
export async function sendMessage(
  chatId: number,
  content: string,
  signal: AbortSignal,
): Promise<AsyncGenerator<StreamEvent>> {
  // The request itself is not given the signal: aborting it could keep the message from arriving.
  const response = await fetch(`/api/chats/${chatId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
  });
  if (response.status === 409) throw new ApiError(409, "This chat is still working on your previous message.");
  if (!response.ok) throw new ApiError(response.status, `Sending failed (${response.status})`);
  return readEvents(response, signal);
}

/**
 * Rejoin the turn running in a chat: a `history` event with the transcript, then
 * the turn's events from its start. Null when nothing is running.
 */
export async function rejoinTurn(chatId: number, signal: AbortSignal): Promise<AsyncGenerator<StreamEvent> | null> {
  const response = await fetch(`/api/chats/${chatId}/stream`, { signal });
  if (response.status === 204) return null;
  if (!response.ok) throw new ApiError(response.status, `Couldn't rejoin the running turn (${response.status})`);
  return readEvents(response, signal);
}

async function* readEvents(response: Response, signal: AbortSignal): AsyncGenerator<StreamEvent> {
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  // Closes the connection, and ends a read that is waiting.
  const close = () => void reader.cancel().catch(() => {});
  if (signal.aborted) close();
  else signal.addEventListener("abort", close, { once: true });

  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const data = frame
        .split("\n")
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice(6))
        .join("\n");
      if (data) yield JSON.parse(data) as StreamEvent;
    }
  }
}
