import { del, get, post } from "./client";

export type ContactPublic = {
  username: string;
  display_name: string | null;
  identity_public_key: string;
  added_at: string;
  device_count: number;
  verified_at: string | null;
};

export type SafetyNumberPublic = {
  username: string;
  hex: string;
  formatted: string;
  verified_at: string | null;
};

export const fetchContacts = (signal?: AbortSignal) =>
  get<ContactPublic[]>("/api/contacts", signal);

export const addContact = (username: string, signal?: AbortSignal) =>
  post<ContactPublic>("/api/contacts", { username }, signal);

export const removeContact = (username: string, signal?: AbortSignal) =>
  del<void>(`/api/contacts/${encodeURIComponent(username)}`, signal);

export const fetchSafetyNumber = (
  username: string,
  signal?: AbortSignal,
) =>
  get<SafetyNumberPublic>(
    `/api/contacts/${encodeURIComponent(username)}/safety-number`,
    signal,
  );

export const verifyContact = (
  username: string,
  fingerprintHex: string,
  signal?: AbortSignal,
) =>
  post<ContactPublic>(
    `/api/contacts/${encodeURIComponent(username)}/verify`,
    { fingerprint_hex: fingerprintHex },
    signal,
  );

export const unverifyContact = (
  username: string,
  signal?: AbortSignal,
) =>
  del<void>(
    `/api/contacts/${encodeURIComponent(username)}/verify`,
    signal,
  );
