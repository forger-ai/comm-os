import { ReactNode, useState } from "react";
import {
  Box,
  Chip,
  IconButton,
  Menu,
  MenuItem,
  Popover,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import AddReactionOutlinedIcon from "@mui/icons-material/AddReactionOutlined";
import CheckIcon from "@mui/icons-material/Check";
import CloseIcon from "@mui/icons-material/Close";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import EditIcon from "@mui/icons-material/Edit";
import MoreVertIcon from "@mui/icons-material/MoreVert";
import ReplyIcon from "@mui/icons-material/Reply";

import type { ReactionSummary, ReplyPreview } from "../api/conversations";
import { formatTimeOnly } from "../util/time";

const QUICK_EMOJIS = ["👍", "❤️", "🎉", "😂", "🙏", "🚀"];

export type MessageBubbleProps = {
  body: string;
  ownBubble: boolean;
  createdAtMs: number;
  editedAtMs?: number | null;
  deletedAtMs?: number | null;
  ownUsername: string;
  reactions: ReactionSummary[];
  /** Snapshot of the message this one is replying to, rendered as a
   * small inset above the body inside the bubble. */
  replyTo?: ReplyPreview | null;
  /** Children render INSIDE the bubble (above reactions). Used for body
   * + attachment chips so the bubble background wraps both. */
  children: ReactNode;
  /** Header rendered ABOVE the bubble (e.g. "@sender" for incoming
   * channel messages). */
  header?: ReactNode;
  canMutate: boolean;
  onEdit?: (newBody: string) => Promise<void> | void;
  onDelete?: () => Promise<void> | void;
  onReply?: () => void;
  onAddReaction: (emoji: string) => Promise<void> | void;
  onRemoveReaction: (emoji: string) => Promise<void> | void;
};

export function MessageBubble(props: MessageBubbleProps) {
  const {
    body,
    ownBubble,
    createdAtMs,
    editedAtMs,
    deletedAtMs,
    ownUsername,
    reactions,
    replyTo,
    children,
    header,
    canMutate,
    onEdit,
    onDelete,
    onReply,
    onAddReaction,
    onRemoveReaction,
  } = props;

  const [menuAnchor, setMenuAnchor] = useState<HTMLElement | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(body);
  const [reactionAnchor, setReactionAnchor] = useState<HTMLElement | null>(
    null,
  );

  const isDeleted = deletedAtMs != null;
  const isEdited = !isDeleted && editedAtMs != null;

  const grouped = groupReactions(reactions);

  const closeMenu = () => setMenuAnchor(null);
  const openMenu = (e: React.MouseEvent<HTMLElement>) =>
    setMenuAnchor(e.currentTarget);

  const startEdit = () => {
    setDraft(body);
    setEditing(true);
    closeMenu();
  };
  const cancelEdit = () => setEditing(false);
  const saveEdit = async () => {
    const next = draft.trim();
    if (next.length === 0 || !onEdit) return;
    if (next === body.trim()) {
      setEditing(false);
      return;
    }
    await onEdit(next);
    setEditing(false);
  };

  const triggerDelete = async () => {
    closeMenu();
    if (!onDelete) return;
    await onDelete();
  };

  const openReactionPicker = (e: React.MouseEvent<HTMLElement>) =>
    setReactionAnchor(e.currentTarget);
  const closeReactionPicker = () => setReactionAnchor(null);
  const pickEmoji = async (emoji: string) => {
    closeReactionPicker();
    await onAddReaction(emoji);
  };

  return (
    <Box
      sx={{
        alignSelf: ownBubble ? "flex-end" : "flex-start",
        maxWidth: "80%",
        position: "relative",
        "&:hover .bubble-actions": { opacity: 1 },
      }}
    >
      {header}

      <Stack direction="row" spacing={0.5} alignItems="flex-start">
        {ownBubble && !isDeleted && (
          <BubbleActions
            onReact={openReactionPicker}
            onMore={canMutate || onReply ? openMenu : undefined}
          />
        )}

        <Box
          sx={{
            px: 1.75,
            py: 1.25,
            borderRadius: 2.5,
            // Asymmetric "tail" corner pointing toward the sender.
            ...(ownBubble
              ? { borderBottomRightRadius: 6 }
              : { borderBottomLeftRadius: 6 }),
            backgroundColor: isDeleted
              ? "action.disabledBackground"
              : ownBubble
                ? "primary.main"
                : (t) =>
                    t.palette.mode === "light"
                      ? "#eef0fa"
                      : t.palette.action.hover,
            color: isDeleted
              ? "text.disabled"
              : ownBubble
                ? "primary.contrastText"
                : "text.primary",
            fontStyle: isDeleted ? "italic" : "normal",
            minWidth: 0,
            boxShadow: (t) =>
              t.palette.mode === "light"
                ? "0 1px 2px rgba(15, 18, 38, 0.06)"
                : "0 1px 2px rgba(0, 0, 0, 0.3)",
          }}
        >
          {isDeleted ? (
            <Typography variant="body2">Mensaje eliminado</Typography>
          ) : editing ? (
            <Stack spacing={1}>
              <TextField
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                multiline
                size="small"
                autoFocus
                fullWidth
                inputProps={{ maxLength: 8192 }}
                sx={{
                  "& .MuiOutlinedInput-root": {
                    backgroundColor: "background.paper",
                    color: "text.primary",
                  },
                }}
              />
              <Stack direction="row" spacing={0.5} justifyContent="flex-end">
                <IconButton
                  size="small"
                  color="inherit"
                  onClick={cancelEdit}
                  aria-label="Cancelar"
                >
                  <CloseIcon fontSize="small" />
                </IconButton>
                <IconButton
                  size="small"
                  color="inherit"
                  onClick={() => void saveEdit()}
                  aria-label="Guardar"
                >
                  <CheckIcon fontSize="small" />
                </IconButton>
              </Stack>
            </Stack>
          ) : (
            <>
              {replyTo && (
                <Box
                  sx={{
                    borderLeft: 3,
                    borderColor: ownBubble
                      ? "rgba(255,255,255,0.6)"
                      : "primary.main",
                    px: 1,
                    py: 0.25,
                    mb: 0.75,
                    opacity: 0.85,
                  }}
                >
                  <Typography
                    variant="caption"
                    sx={{
                      display: "block",
                      fontWeight: 600,
                      color: ownBubble
                        ? "primary.contrastText"
                        : "primary.main",
                    }}
                  >
                    @{replyTo.sender_username}
                  </Typography>
                  <Typography
                    variant="caption"
                    sx={{
                      display: "block",
                      whiteSpace: "pre-wrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      maxHeight: "3.6em",
                    }}
                  >
                    {replyTo.preview_body || "(mensaje vacio)"}
                  </Typography>
                </Box>
              )}
              {children}
            </>
          )}
        </Box>

        {!ownBubble && !isDeleted && (
          <BubbleActions
            onReact={openReactionPicker}
            onMore={onReply ? openMenu : undefined}
          />
        )}
      </Stack>

      {grouped.length > 0 && (
        <Stack
          direction="row"
          spacing={0.5}
          sx={{
            mt: 0.5,
            justifyContent: ownBubble ? "flex-end" : "flex-start",
            flexWrap: "wrap",
          }}
          useFlexGap
        >
          {grouped.map((group) => {
            const reactedByMe = group.reactors.includes(ownUsername);
            const label = `${group.emoji} ${group.reactors.length}`;
            return (
              <Tooltip
                key={group.emoji}
                title={group.reactors.map((r) => `@${r}`).join(", ")}
              >
                <Chip
                  size="small"
                  label={label}
                  variant={reactedByMe ? "filled" : "outlined"}
                  color={reactedByMe ? "primary" : "default"}
                  onClick={() => {
                    if (reactedByMe) {
                      void onRemoveReaction(group.emoji);
                    } else {
                      void onAddReaction(group.emoji);
                    }
                  }}
                  sx={{ height: 22 }}
                />
              </Tooltip>
            );
          })}
        </Stack>
      )}

      <Typography
        variant="caption"
        color="text.secondary"
        sx={{
          display: "block",
          textAlign: ownBubble ? "right" : "left",
          mt: 0.25,
        }}
      >
        {formatTimeOnly(createdAtMs)}
        {isEdited && " · editado"}
      </Typography>

      <Menu
        anchorEl={menuAnchor}
        open={Boolean(menuAnchor)}
        onClose={closeMenu}
      >
        {onReply && (
          <MenuItem
            onClick={() => {
              closeMenu();
              onReply();
            }}
          >
            <ReplyIcon fontSize="small" sx={{ mr: 1 }} />
            Responder
          </MenuItem>
        )}
        {onEdit && (
          <MenuItem onClick={startEdit}>
            <EditIcon fontSize="small" sx={{ mr: 1 }} />
            Editar
          </MenuItem>
        )}
        {onDelete && (
          <MenuItem onClick={() => void triggerDelete()}>
            <DeleteOutlineIcon fontSize="small" sx={{ mr: 1 }} />
            Eliminar
          </MenuItem>
        )}
      </Menu>

      <Popover
        open={Boolean(reactionAnchor)}
        anchorEl={reactionAnchor}
        onClose={closeReactionPicker}
        anchorOrigin={{ vertical: "top", horizontal: "center" }}
        transformOrigin={{ vertical: "bottom", horizontal: "center" }}
      >
        <Stack direction="row" spacing={0.5} sx={{ p: 0.5 }}>
          {QUICK_EMOJIS.map((emoji) => (
            <IconButton
              key={emoji}
              size="small"
              onClick={() => void pickEmoji(emoji)}
              sx={{ fontSize: "1.25rem", lineHeight: 1, padding: 0.5 }}
            >
              <Box component="span" sx={{ fontSize: "1.25rem" }}>
                {emoji}
              </Box>
            </IconButton>
          ))}
        </Stack>
      </Popover>
    </Box>
  );
}

function BubbleActions({
  onReact,
  onMore,
}: {
  onReact: (e: React.MouseEvent<HTMLElement>) => void;
  onMore?: (e: React.MouseEvent<HTMLElement>) => void;
}) {
  return (
    <Box
      className="bubble-actions"
      sx={{
        opacity: 0,
        transition: "opacity 80ms",
        alignSelf: "center",
        display: "flex",
      }}
    >
      <Tooltip title="Reaccionar">
        <IconButton size="small" onClick={onReact}>
          <AddReactionOutlinedIcon fontSize="small" />
        </IconButton>
      </Tooltip>
      {onMore && (
        <Tooltip title="Más acciones">
          <IconButton size="small" onClick={onMore}>
            <MoreVertIcon fontSize="small" />
          </IconButton>
        </Tooltip>
      )}
    </Box>
  );
}


type ReactionGroup = {
  emoji: string;
  reactors: string[];
};

function groupReactions(reactions: ReactionSummary[]): ReactionGroup[] {
  const map = new Map<string, ReactionGroup>();
  for (const r of reactions) {
    const existing = map.get(r.emoji);
    if (existing) {
      existing.reactors.push(r.reactor_username);
    } else {
      map.set(r.emoji, {
        emoji: r.emoji,
        reactors: [r.reactor_username],
      });
    }
  }
  return Array.from(map.values());
}
