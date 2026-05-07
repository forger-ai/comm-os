import { del, get, post } from "./client";

export type ContactPublic = {
  username: string;
  display_name: string | null;
  identity_public_key: string;
  added_at: string;
};

export const fetchContacts = (signal?: AbortSignal) =>
  get<ContactPublic[]>("/api/contacts", signal);

export const addContact = (username: string, signal?: AbortSignal) =>
  post<ContactPublic>("/api/contacts", { username }, signal);

export const removeContact = (username: string, signal?: AbortSignal) =>
  del<void>(`/api/contacts/${encodeURIComponent(username)}`, signal);
