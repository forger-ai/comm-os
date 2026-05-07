import { get, post } from "./client";

export type IdentityState =
  | { initialized: false }
  | {
      initialized: true;
      username: string;
      display_name: string;
      identity_public_key: string;
      signing_public_key: string;
      registration_id: number;
      created_at: string;
    };

export type PublishResult = {
  username: string;
  published_at: string;
  one_time_prekey_count: number;
};

export const fetchIdentity = (signal?: AbortSignal) =>
  get<IdentityState>("/api/identity/me", signal);

export const initIdentity = (
  payload: { username: string; display_name: string },
  signal?: AbortSignal,
) => post<IdentityState>("/api/identity/init", payload, signal);

export const publishToRelay = (signal?: AbortSignal) =>
  post<PublishResult>("/api/identity/publish", null, signal);
