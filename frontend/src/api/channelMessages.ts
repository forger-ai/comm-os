import type { AttachmentSummary } from "./attachments";
import { del, get, patch, post } from "./client";
import type { ReactionSummary, ReplyPreview } from "./conversations";

export type ChannelMessagePublic = {
  id: string;
  client_id: string | null;
  channel_id: string;
  sender_username: string;
  direction: "outgoing" | "incoming";
  body: string;
  iteration: number;
  sent_at: string | null;
  received_at: string | null;
  edited_at: string | null;
  deleted_at: string | null;
  created_at: string;
  attachments: AttachmentSummary[];
  reactions: ReactionSummary[];
  reply_to: ReplyPreview | null;
};

export type ChannelSendSummary = {
  message: ChannelMessagePublic;
  delivered_to: string[];
  skdm_sent_to: string[];
  skipped: string[];
};

export const fetchChannelMessages = (
  channelId: string,
  signal?: AbortSignal,
) =>
  get<ChannelMessagePublic[]>(
    `/api/channels/${encodeURIComponent(channelId)}/messages`,
    signal,
  );

export const sendChannelMessage = (
  channelId: string,
  body: string,
  attachmentIds: string[] = [],
  replyToClientId: string | null = null,
  signal?: AbortSignal,
) =>
  post<ChannelSendSummary>(
    `/api/channels/${encodeURIComponent(channelId)}/messages`,
    {
      body,
      attachment_ids: attachmentIds,
      reply_to_client_id: replyToClientId,
    },
    signal,
  );

export const editChannelMessage = (
  channelId: string,
  clientId: string,
  body: string,
  signal?: AbortSignal,
) =>
  patch<ChannelMessagePublic>(
    `/api/channels/${encodeURIComponent(channelId)}/messages/${encodeURIComponent(clientId)}`,
    { body },
    signal,
  );

export const deleteChannelMessage = (
  channelId: string,
  clientId: string,
  signal?: AbortSignal,
) =>
  del<ChannelMessagePublic>(
    `/api/channels/${encodeURIComponent(channelId)}/messages/${encodeURIComponent(clientId)}`,
    signal,
  );

export const addChannelReaction = (
  channelId: string,
  clientId: string,
  emoji: string,
  signal?: AbortSignal,
) =>
  post<ChannelMessagePublic>(
    `/api/channels/${encodeURIComponent(channelId)}/messages/${encodeURIComponent(clientId)}/reactions`,
    { emoji },
    signal,
  );

export const removeChannelReaction = (
  channelId: string,
  clientId: string,
  emoji: string,
  signal?: AbortSignal,
) =>
  del<ChannelMessagePublic>(
    `/api/channels/${encodeURIComponent(channelId)}/messages/${encodeURIComponent(clientId)}/reactions/${encodeURIComponent(emoji)}`,
    signal,
  );
