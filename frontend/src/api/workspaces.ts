import { del, get, post } from "./client";

export type WorkspacePublic = {
  id: string;
  name: string;
  owner_username: string;
  created_at: string;
  role: "owner" | "member" | string;
};

export type WorkspaceMemberPublic = {
  username: string;
  role: "owner" | "member" | string;
  added_at: string;
};

export type ChannelPublic = {
  id: string;
  workspace_id: string;
  name: string;
  created_by_username: string;
  created_at: string;
};

export type ChannelMemberPublic = {
  username: string;
  added_at: string;
};

// Workspaces

export const fetchWorkspaces = (signal?: AbortSignal) =>
  get<WorkspacePublic[]>("/api/workspaces", signal);

export const createWorkspace = (name: string, signal?: AbortSignal) =>
  post<WorkspacePublic>("/api/workspaces", { name }, signal);

export const fetchWorkspace = (id: string, signal?: AbortSignal) =>
  get<WorkspacePublic>(`/api/workspaces/${encodeURIComponent(id)}`, signal);

export const deleteWorkspace = (id: string, signal?: AbortSignal) =>
  del<void>(`/api/workspaces/${encodeURIComponent(id)}`, signal);

// Workspace members

export const fetchWorkspaceMembers = (id: string, signal?: AbortSignal) =>
  get<WorkspaceMemberPublic[]>(
    `/api/workspaces/${encodeURIComponent(id)}/members`,
    signal,
  );

export const addWorkspaceMember = (
  id: string,
  username: string,
  signal?: AbortSignal,
) =>
  post<WorkspaceMemberPublic>(
    `/api/workspaces/${encodeURIComponent(id)}/members`,
    { username },
    signal,
  );

export const removeWorkspaceMember = (
  id: string,
  username: string,
  signal?: AbortSignal,
) =>
  del<void>(
    `/api/workspaces/${encodeURIComponent(id)}/members/${encodeURIComponent(
      username,
    )}`,
    signal,
  );

// Channels

export const fetchChannels = (workspaceId: string, signal?: AbortSignal) =>
  get<ChannelPublic[]>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/channels`,
    signal,
  );

export const createChannel = (
  workspaceId: string,
  name: string,
  signal?: AbortSignal,
) =>
  post<ChannelPublic>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/channels`,
    { name },
    signal,
  );

export const fetchChannel = (channelId: string, signal?: AbortSignal) =>
  get<ChannelPublic>(`/api/channels/${encodeURIComponent(channelId)}`, signal);

export const deleteChannel = (channelId: string, signal?: AbortSignal) =>
  del<void>(`/api/channels/${encodeURIComponent(channelId)}`, signal);

// Channel members

export const fetchChannelMembers = (
  channelId: string,
  signal?: AbortSignal,
) =>
  get<ChannelMemberPublic[]>(
    `/api/channels/${encodeURIComponent(channelId)}/members`,
    signal,
  );

export const addChannelMember = (
  channelId: string,
  username: string,
  signal?: AbortSignal,
) =>
  post<ChannelMemberPublic>(
    `/api/channels/${encodeURIComponent(channelId)}/members`,
    { username },
    signal,
  );

export const removeChannelMember = (
  channelId: string,
  username: string,
  signal?: AbortSignal,
) =>
  del<void>(
    `/api/channels/${encodeURIComponent(channelId)}/members/${encodeURIComponent(
      username,
    )}`,
    signal,
  );
