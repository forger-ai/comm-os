import type { AttachmentSummary } from "./attachments";
import { get, post } from "./client";

export type ChannelMessagePublic = {
  id: string;
  channel_id: string;
  sender_username: string;
  direction: "outgoing" | "incoming";
  body: string;
  iteration: number;
  sent_at: string | null;
  received_at: string | null;
  created_at: string;
  attachments: AttachmentSummary[];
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
  signal?: AbortSignal,
) =>
  post<ChannelSendSummary>(
    `/api/channels/${encodeURIComponent(channelId)}/messages`,
    { body, attachment_ids: attachmentIds },
    signal,
  );
