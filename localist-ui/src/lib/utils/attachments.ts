import { apiUrl } from '$lib/api';

// An image or PDF kept with the chat message it was sent with (backend
// §11.10). Stored on the user turn as metadata.attachments, and returned by
// POST /chat/files as {attachment_id, mime_type, kind, size_bytes}.
export interface MessageAttachment {
  id: string;
  filename: string;
  mime_type: string;
  kind: 'image' | 'pdf';
  size_bytes: number;
}

export function attachmentUrl(id: string): string {
  return apiUrl(`/api/chat/attachments/${encodeURIComponent(id)}`);
}

export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// Turn metadata comes from JSON: keep only well-formed entries.
export function attachmentsOf(metadata: unknown): MessageAttachment[] {
  const list = (metadata as { attachments?: unknown } | null | undefined)?.attachments;
  if (!Array.isArray(list)) return [];
  return list.filter(
    (a): a is MessageAttachment =>
      !!a &&
      typeof a === 'object' &&
      typeof (a as MessageAttachment).id === 'string' &&
      ((a as MessageAttachment).kind === 'image' || (a as MessageAttachment).kind === 'pdf')
  );
}
