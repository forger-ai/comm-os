import { ChangeEvent, useRef } from "react";
import {
  Box,
  Chip,
  CircularProgress,
  IconButton,
  Stack,
  Tooltip,
} from "@mui/material";
import AttachFileIcon from "@mui/icons-material/AttachFile";
import CloseIcon from "@mui/icons-material/Close";
import InsertDriveFileIcon from "@mui/icons-material/InsertDriveFile";

import {
  AttachmentPublic,
  AttachmentSummary,
  downloadAttachment,
  formatBytes,
} from "../api/attachments";

/** A still-uploading or just-uploaded attachment in the composer. */
export type PendingAttachment =
  | { state: "uploading"; tempId: string; filename: string; size: number }
  | { state: "ready"; tempId: string; uploaded: AttachmentPublic }
  | { state: "error"; tempId: string; filename: string; reason: string };

export function MessageAttachmentChips({
  attachments,
  ownBubble,
}: {
  attachments: AttachmentSummary[];
  ownBubble: boolean;
}) {
  if (!attachments || attachments.length === 0) return null;
  return (
    <Stack spacing={0.5} sx={{ mt: 0.75 }}>
      {attachments.map((a) => (
        <Chip
          key={a.id}
          icon={<InsertDriveFileIcon />}
          label={`${a.filename} · ${formatBytes(a.size)}`}
          size="small"
          variant={ownBubble ? "filled" : "outlined"}
          color={ownBubble ? "default" : "primary"}
          clickable
          onClick={() => {
            void downloadAttachment(a).catch((err) => {
              // eslint-disable-next-line no-console
              console.error("download_failed", err);
            });
          }}
          sx={{
            justifyContent: "flex-start",
            maxWidth: "100%",
            ...(ownBubble && {
              backgroundColor: "rgba(255,255,255,0.18)",
              color: "primary.contrastText",
              "& .MuiChip-icon": { color: "primary.contrastText" },
            }),
          }}
        />
      ))}
    </Stack>
  );
}

export function AttachmentComposer({
  pending,
  onAdd,
  onRemove,
  disabled,
}: {
  pending: PendingAttachment[];
  onAdd: (files: FileList) => void;
  onRemove: (tempId: string) => void;
  disabled: boolean;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);

  const handleChange = (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files;
    if (!files || files.length === 0) return;
    onAdd(files);
    // Reset so the same file can be re-selected after removal.
    event.target.value = "";
  };

  return (
    <Stack spacing={1}>
      <Box>
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          onChange={handleChange}
        />
        <Tooltip title="Adjuntar archivo">
          <span>
            <IconButton
              size="small"
              disabled={disabled}
              onClick={() => inputRef.current?.click()}
              aria-label="Adjuntar archivo"
            >
              <AttachFileIcon fontSize="small" />
            </IconButton>
          </span>
        </Tooltip>
      </Box>
      {pending.length > 0 && (
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
          {pending.map((p) => {
            if (p.state === "uploading") {
              return (
                <Chip
                  key={p.tempId}
                  icon={<CircularProgress size={12} thickness={6} />}
                  label={`${p.filename} (${formatBytes(p.size)})`}
                  size="small"
                  variant="outlined"
                />
              );
            }
            if (p.state === "error") {
              return (
                <Chip
                  key={p.tempId}
                  label={`${p.filename}: ${p.reason}`}
                  size="small"
                  color="error"
                  variant="outlined"
                  onDelete={() => onRemove(p.tempId)}
                  deleteIcon={<CloseIcon fontSize="small" />}
                />
              );
            }
            const a = p.uploaded;
            return (
              <Chip
                key={p.tempId}
                icon={<InsertDriveFileIcon />}
                label={`${a.filename} · ${formatBytes(a.size)}`}
                size="small"
                color="primary"
                variant="outlined"
                onDelete={() => onRemove(p.tempId)}
                deleteIcon={<CloseIcon fontSize="small" />}
              />
            );
          })}
        </Stack>
      )}
    </Stack>
  );
}
