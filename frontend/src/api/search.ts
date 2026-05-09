import { get } from "./client";

export type SearchHit = {
  kind: "1to1" | "channel";
  message_id: string;
  body: string;
  snippet: string;
  created_at: string;
  direction: "outgoing" | "incoming" | null;
  contact_username: string | null;
  sender_username: string | null;
  channel_id: string | null;
  channel_name: string | null;
  workspace_id: string | null;
  workspace_name: string | null;
};

export const searchMessages = (
  q: string,
  limit = 50,
  signal?: AbortSignal,
) =>
  get<SearchHit[]>(
    `/api/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    signal,
  );
