/**
 * Local backup / restore client.
 *
 * The backend exposes two endpoints:
 *   - `POST /api/backup/export` returns a binary `.commos-backup`
 *     download (encrypted with the user's seed).
 *   - `POST /api/backup/import` accepts the file + recovery phrase
 *     and merges the decrypted history into the local database.
 *
 * `exportBackup()` triggers a browser download; `importBackup(file,
 * phrase)` returns a per-table count of how many rows were inserted.
 */

import { API_BASE_URL, ApiError, post } from "./client";

export type SyncToSiblingsResult = {
  blob_id: string;
  size: number;
  siblings_notified: number;
};

export const syncToSiblings = (signal?: AbortSignal) =>
  post<SyncToSiblingsResult>("/api/backup/sync-to-siblings", null, signal);

export type ImportSummary = {
  contacts_added: number;
  verifications_added: number;
  workspaces_added: number;
  workspace_members_added: number;
  channels_added: number;
  channel_members_added: number;
  messages_added: number;
  channel_messages_added: number;
  reactions_added: number;
  attachments_added: number;
  attachments_with_plaintext: number;
};

/** Triggers a browser download of the encrypted backup archive. */
export async function exportBackup(): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/backup/export`, {
    method: "POST",
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore
    }
    throw new ApiError(response.status, detail);
  }
  const blob = await response.blob();
  const filename = filenameFromHeaders(response.headers) ??
    `comm-os-backup-${new Date()
      .toISOString()
      .replace(/[:.]/g, "-")}.commos-backup`;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function importBackup(
  file: File,
  recoveryPhrase: string,
): Promise<ImportSummary> {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("recovery_phrase", recoveryPhrase);
  const response = await fetch(`${API_BASE_URL}/api/backup/import`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as ImportSummary;
}

function filenameFromHeaders(headers: Headers): string | null {
  const disposition = headers.get("Content-Disposition");
  if (!disposition) return null;
  const match = disposition.match(/filename="([^"]+)"/);
  return match ? match[1] : null;
}
