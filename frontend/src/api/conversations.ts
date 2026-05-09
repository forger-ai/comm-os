import type { AttachmentSummary } from "./attachments";
import { get, post } from "./client";

export type MessageDirection = "outgoing" | "incoming";

export type MessagePublic = {
  id: string;
  direction: MessageDirection;
  body: string;
  status: string;
  created_at: string;
  sent_at: string | null;
  received_at: string | null;
  attachments: AttachmentSummary[];
};

export type PullSummary = {
  decrypted: number;
  skipped: number;
  reasons: string[];
};

export const fetchMessages = (username: string, signal?: AbortSignal) =>
  get<MessagePublic[]>(
    `/api/conversations/${encodeURIComponent(username)}/messages`,
    signal,
  );

export const sendMessage = (
  username: string,
  body: string,
  attachmentIds: string[] = [],
  signal?: AbortSignal,
) =>
  post<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages`,
    { body, attachment_ids: attachmentIds },
    signal,
  );

export const pullMessages = (signal?: AbortSignal) =>
  post<PullSummary>("/api/conversations/pull", null, signal);
