import {
  ChangeEvent,
  DragEvent,
  ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  Box,
  Chip,
  CircularProgress,
  IconButton,
  Stack,
  Tooltip,
  Typography,
} from "@mui/material";
import AttachFileIcon from "@mui/icons-material/AttachFile";
import BrokenImageIcon from "@mui/icons-material/BrokenImage";
import CloseIcon from "@mui/icons-material/Close";
import InsertDriveFileIcon from "@mui/icons-material/InsertDriveFile";

import {
  AttachmentPublic,
  AttachmentSummary,
  downloadAttachment,
  fetchAttachmentBlob,
  formatBytes,
} from "../api/attachments";

const PREVIEW_MAX_BYTES = 5 * 1024 * 1024; // skip auto-preview for >5 MB images

const isImage = (mime: string): boolean =>
  typeof mime === "string" && mime.toLowerCase().startsWith("image/");

/** A still-uploading or just-uploaded attachment in the composer. */
export type PendingAttachment =
  | { state: "uploading"; tempId: string; filename: string; size: number }
  | { state: "ready"; tempId: string; uploaded: AttachmentPublic }
  | { state: "error"; tempId: string; filename: string; reason: string };

function AttachmentImagePreview({
  attachment,
}: {
  attachment: AttachmentSummary;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let revoked = false;
    let objectUrl: string | null = null;
    const controller = new AbortController();

    fetchAttachmentBlob(attachment.id, controller.signal)
      .then((blob) => {
        if (revoked) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch((err) => {
        if (revoked) return;
        if ((err as Error).name === "AbortError") return;
        setError("No pudimos cargar la imagen.");
      });

    return () => {
      revoked = true;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [attachment.id]);

  if (error) {
    return (
      <Stack
        direction="row"
        spacing={1}
        alignItems="center"
        sx={{ color: "error.main" }}
      >
        <BrokenImageIcon fontSize="small" />
        <Typography variant="caption">{error}</Typography>
      </Stack>
    );
  }

  if (!url) {
    return (
      <Box
        sx={{
          width: 220,
          height: 140,
          borderRadius: 1,
          backgroundColor: "action.hover",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <CircularProgress size={20} />
      </Box>
    );
  }

  return (
    <Box>
      <Box
        component="img"
        src={url}
        alt={attachment.filename}
        loading="lazy"
        onClick={() => {
          void downloadAttachment(attachment).catch(() => {
            /* logged elsewhere */
          });
        }}
        sx={{
          maxWidth: 280,
          maxHeight: 220,
          borderRadius: 1,
          display: "block",
          cursor: "pointer",
          backgroundColor: "background.default",
        }}
      />
      <Typography
        variant="caption"
        color="text.secondary"
        sx={{ display: "block", mt: 0.25 }}
      >
        {attachment.filename} · {formatBytes(attachment.size)}
      </Typography>
    </Box>
  );
}

function AttachmentFileChip({
  attachment,
  ownBubble,
}: {
  attachment: AttachmentSummary;
  ownBubble: boolean;
}) {
  return (
    <Chip
      icon={<InsertDriveFileIcon />}
      label={`${attachment.filename} · ${formatBytes(attachment.size)}`}
      size="small"
      variant={ownBubble ? "filled" : "outlined"}
      color={ownBubble ? "default" : "primary"}
      clickable
      onClick={() => {
        void downloadAttachment(attachment).catch((err) => {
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
  );
}

export function MessageAttachmentChips({
  attachments,
  ownBubble,
}: {
  attachments: AttachmentSummary[];
  ownBubble: boolean;
}) {
  if (!attachments || attachments.length === 0) return null;
  return (
    <Stack spacing={0.75} sx={{ mt: 0.75 }}>
      {attachments.map((a) => {
        if (isImage(a.mime) && a.size <= PREVIEW_MAX_BYTES) {
          return <AttachmentImagePreview key={a.id} attachment={a} />;
        }
        return (
          <AttachmentFileChip key={a.id} attachment={a} ownBubble={ownBubble} />
        );
      })}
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

/**
 * Wraps a scroll surface with a drop-zone that shows a hint while the
 * user drags files over it. Calls onFiles when the drop happens.
 */
export function FileDropZone({
  onFiles,
  disabled,
  children,
  hint = "Suelta los archivos para adjuntar",
  sx,
}: {
  onFiles: (files: FileList) => void;
  disabled?: boolean;
  children: ReactNode;
  hint?: string;
  sx?: React.ComponentProps<typeof Box>["sx"];
}) {
  const [over, setOver] = useState(false);

  const hasFiles = (e: DragEvent) =>
    Array.from(e.dataTransfer?.types ?? []).includes("Files");

  const handleDragOver = (e: DragEvent) => {
    if (disabled || !hasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    if (!over) setOver(true);
  };

  const handleDragLeave = (e: DragEvent) => {
    if (disabled) return;
    e.preventDefault();
    e.stopPropagation();
    // Only clear when leaving the wrapper itself, not children.
    if (e.currentTarget === e.target) {
      setOver(false);
    }
  };

  const handleDrop = (e: DragEvent) => {
    if (disabled || !hasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    setOver(false);
    const files = e.dataTransfer?.files;
    if (files && files.length > 0) onFiles(files);
  };

  return (
    <Box
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDragEnd={() => setOver(false)}
      onDrop={handleDrop}
      sx={{
        position: "relative",
        ...sx,
      }}
    >
      {children}
      {over && (
        <Box
          sx={{
            position: "absolute",
            inset: 0,
            borderRadius: 1,
            border: "2px dashed",
            borderColor: "primary.main",
            backgroundColor: "rgba(25,118,210,0.12)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            pointerEvents: "none",
            zIndex: 2,
          }}
        >
          <Typography variant="body2" color="primary.main">
            {hint}
          </Typography>
        </Box>
      )}
    </Box>
  );
}
