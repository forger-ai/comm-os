/**
 * Encrypted attachment uploads and downloads.
 *
 * The backend handles AES-GCM encryption and the relay round-trip. The
 * frontend just sees a multipart POST and a streaming GET.
 */

import { API_BASE_URL, ApiError, request } from "./client";

export type AttachmentPublic = {
  id: string;
  filename: string;
  mime: string;
  size: number;
  direction: "outgoing" | "incoming";
  created_at: string;
  relay_blob_id: string;
  has_local: boolean;
};

export type AttachmentSummary = {
  id: string;
  filename: string;
  mime: string;
  size: number;
};

export const uploadAttachment = (
  file: File,
  signal?: AbortSignal,
): Promise<AttachmentPublic> => {
  const form = new FormData();
  form.append("file", file, file.name);
  return request<AttachmentPublic>("/api/attachments", {
    method: "POST",
    body: form,
    signal,
  });
};

/**
 * Trigger a browser download for an attachment by streaming bytes from
 * the local backend (which decrypts on the fly).
 */
export async function downloadAttachment(
  attachment: AttachmentSummary,
): Promise<void> {
  const response = await fetch(
    `${API_BASE_URL}/api/attachments/${encodeURIComponent(attachment.id)}/content`,
  );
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
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = attachment.filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/**
 * Fetch attachment bytes from the local backend (decrypted on the fly)
 * as a Blob. Caller is responsible for revoking the resulting object URL.
 */
export async function fetchAttachmentBlob(
  attachmentId: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await fetch(
    `${API_BASE_URL}/api/attachments/${encodeURIComponent(attachmentId)}/content`,
    { signal },
  );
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
  return response.blob();
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}
