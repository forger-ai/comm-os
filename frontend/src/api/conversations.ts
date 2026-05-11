import type { AttachmentSummary } from "./attachments";
import { del, get, patch, post } from "./client";

export type MessageDirection = "outgoing" | "incoming";

export type ReactionSummary = {
  emoji: string;
  reactor_username: string;
};

export type ReplyPreview = {
  client_id: string;
  preview_body: string;
  sender_username: string;
};

export type MessagePublic = {
  id: string;
  client_id: string | null;
  direction: MessageDirection;
  body: string;
  status: string;
  created_at: string;
  sent_at: string | null;
  received_at: string | null;
  edited_at: string | null;
  deleted_at: string | null;
  attachments: AttachmentSummary[];
  reactions: ReactionSummary[];
  reply_to: ReplyPreview | null;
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
  replyToClientId: string | null = null,
  signal?: AbortSignal,
) =>
  post<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages`,
    {
      body,
      attachment_ids: attachmentIds,
      reply_to_client_id: replyToClientId,
    },
    signal,
  );

export const editMessage = (
  username: string,
  clientId: string,
  body: string,
  signal?: AbortSignal,
) =>
  patch<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages/${encodeURIComponent(clientId)}`,
    { body },
    signal,
  );

export const deleteMessage = (
  username: string,
  clientId: string,
  signal?: AbortSignal,
) =>
  del<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages/${encodeURIComponent(clientId)}`,
    signal,
  );

export const addReaction = (
  username: string,
  clientId: string,
  emoji: string,
  signal?: AbortSignal,
) =>
  post<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages/${encodeURIComponent(clientId)}/reactions`,
    { emoji },
    signal,
  );

export const removeReaction = (
  username: string,
  clientId: string,
  emoji: string,
  signal?: AbortSignal,
) =>
  del<MessagePublic>(
    `/api/conversations/${encodeURIComponent(username)}/messages/${encodeURIComponent(clientId)}/reactions/${encodeURIComponent(emoji)}`,
    signal,
  );

export const pullMessages = (signal?: AbortSignal) =>
  post<PullSummary>("/api/conversations/pull", null, signal);
