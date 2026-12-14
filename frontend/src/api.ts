import type {
  Chat,
  ChatItem,
  Influencer,
  ModelSettings,
  PersonaReview,
  Skill,
  SkillAgent,
  SkillDraft,
  SkillSummary,
  StreamEvent,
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
  getReview: (chatId: number) => request<{ review: PersonaReview | null }>(`/api/chats/${chatId}/review`),

  getModels: () => request<ModelSettings>("/api/models"),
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
};

/**
 * Send a message and yield the orchestrator's server-sent events as they arrive.
 * Aborting `signal` closes the connection, which cancels the turn on the server.
 */
export async function* streamMessage(
  chatId: number,
  content: string,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const response = await fetch(`/api/chats/${chatId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
    signal,
  });
  if (!response.ok || !response.body) {
    throw new ApiError(response.status, `Sending failed (${response.status})`);
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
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
