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

export const fetchRecoveryPhrase = (signal?: AbortSignal) =>
  get<{ phrase: string }>("/api/identity/recovery-phrase", signal);

export const restoreIdentity = (
  payload: {
    username: string;
    display_name: string;
    recovery_phrase: string;
  },
  signal?: AbortSignal,
) => post<IdentityState>("/api/identity/restore", payload, signal);

export type RefillPreKeysResult = {
  generated: number;
  skipped_reason: string | null;
  remote_remaining_before: number | null;
  local_unconsumed_after: number;
};

export const refillPreKeys = (signal?: AbortSignal) =>
  post<RefillPreKeysResult>("/api/identity/refill-prekeys", {}, signal);
