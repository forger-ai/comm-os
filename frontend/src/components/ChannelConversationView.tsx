import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  IconButton,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import RefreshIcon from "@mui/icons-material/Refresh";

import { uploadAttachment } from "../api/attachments";
import {
  ChannelMessagePublic,
  ChannelSendSummary,
  addChannelReaction,
  deleteChannelMessage,
  editChannelMessage,
  fetchChannelMessages,
  removeChannelReaction,
  sendChannelMessage,
} from "../api/channelMessages";
import { ApiError } from "../api/client";
import { pullMessages, ReplyPreview } from "../api/conversations";
import { useRealtimeRefresh } from "../api/realtime";
import { ChannelPublic } from "../api/workspaces";
import { MessageBubble } from "./MessageBubble";
import { ReplyComposeBanner } from "./ReplyComposeBanner";
import {
  AttachmentComposer,
  FileDropZone,
  MessageAttachmentChips,
  PendingAttachment,
} from "./AttachmentControls";

// SSE delivers the live signal; polling is now only a backstop for the
// case where the EventSource cannot stay open.
const POLL_INTERVAL_MS = 30000;

let _tempIdCounter = 0;
const nextTempId = () => `pa-ch-${Date.now()}-${++_tempIdCounter}`;

export function ChannelConversationView({
  channel,
  workspaceName,
  ownUsername,
  onBack,
}: {
  channel: ChannelPublic;
  workspaceName: string;
  ownUsername: string;
  onBack: () => void;
}) {
  const [messages, setMessages] = useState<ChannelMessagePublic[] | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<PendingAttachment[]>([]);
  const [sending, setSending] = useState(false);
  const [pullStatus, setPullStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastSendSummary, setLastSendSummary] =
    useState<ChannelSendSummary | null>(null);
  const [replyTarget, setReplyTarget] = useState<ReplyPreview | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const refresh = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const list = await fetchChannelMessages(channel.id, signal);
        setMessages(list);
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        setError(
          err instanceof ApiError
            ? `No pudimos cargar el canal: ${err.message}`
            : "No pudimos cargar el canal.",
        );
      }
    },
    [channel.id],
  );

  const pullAndRefresh = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const summary = await pullMessages(signal);
        if (summary.decrypted > 0 || summary.skipped > 0) {
          const note =
            summary.skipped > 0
              ? `${summary.decrypted} nuevos · ${summary.skipped} ignorados`
              : `${summary.decrypted} nuevos`;
          setPullStatus(note);
        } else {
          setPullStatus(null);
        }
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        setPullStatus(
          err instanceof ApiError
            ? `Error al sincronizar: ${err.message}`
            : "Error al sincronizar.",
        );
      }
      await refresh(signal);
    },
    [refresh],
  );

  useEffect(() => {
    const ac = new AbortController();
    void pullAndRefresh(ac.signal);
    const handle = window.setInterval(() => {
      void pullAndRefresh();
    }, POLL_INTERVAL_MS);
    return () => {
      ac.abort();
      window.clearInterval(handle);
    };
  }, [pullAndRefresh]);

  // Live refresh on backend push.
  useRealtimeRefresh(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages?.length]);

  const handleAddFiles = useCallback((files: FileList) => {
    const items = Array.from(files);
    items.forEach((file) => {
      const tempId = nextTempId();
      setPending((prev) => [
        ...prev,
        {
          state: "uploading",
          tempId,
          filename: file.name,
          size: file.size,
        },
      ]);
      uploadAttachment(file)
        .then((uploaded) => {
          setPending((prev) =>
            prev.map((p) =>
              p.tempId === tempId
                ? { state: "ready", tempId, uploaded }
                : p,
            ),
          );
        })
        .catch((err) => {
          const reason =
            err instanceof ApiError ? err.message : "error de subida";
          setPending((prev) =>
            prev.map((p) =>
              p.tempId === tempId
                ? {
                    state: "error",
                    tempId,
                    filename: file.name,
                    reason,
                  }
                : p,
            ),
          );
        });
    });
  }, []);

  const handleRemovePending = useCallback((tempId: string) => {
    setPending((prev) => prev.filter((p) => p.tempId !== tempId));
  }, []);

  const readyAttachmentIds = pending
    .filter((p) => p.state === "ready")
    .map((p) => (p as Extract<PendingAttachment, { state: "ready" }>).uploaded.id);
  const hasUploading = pending.some((p) => p.state === "uploading");

  const handleSend = async (event: FormEvent) => {
    event.preventDefault();
    const body = draft.trim();
    if ((body.length === 0 && readyAttachmentIds.length === 0) || sending) return;
    if (hasUploading) return;
    setSending(true);
    setError(null);
    try {
      const summary = await sendChannelMessage(
        channel.id,
        draft,
        readyAttachmentIds,
        replyTarget?.client_id ?? null,
      );
      setLastSendSummary(summary);
      setDraft("");
      setPending([]);
      setReplyTarget(null);
      await refresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos enviar el mensaje: ${err.message}`
          : "No pudimos enviar el mensaje.",
      );
    } finally {
      setSending(false);
    }
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent sx={{ p: { xs: 1.5, sm: 2.5 } }}>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1.5} alignItems="center">
            <IconButton
              size="small"
              onClick={onBack}
              aria-label="Volver al espacio"
            >
              <ArrowBackIcon fontSize="small" />
            </IconButton>
            <Box
              sx={{
                width: 40,
                height: 40,
                borderRadius: 1.5,
                background: (t) =>
                  `linear-gradient(135deg, ${t.palette.primary.main}, ${t.palette.secondary.main})`,
                color: "#fff",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                fontWeight: 700,
                fontSize: 18,
              }}
            >
              #
            </Box>
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="h6" fontWeight={700} noWrap>
                #{channel.name}
              </Typography>
              <Typography variant="body2" color="text.secondary" noWrap>
                {workspaceName}
              </Typography>
            </Box>
            <IconButton
              size="small"
              onClick={() => void pullAndRefresh()}
              aria-label="Refrescar"
            >
              <RefreshIcon fontSize="small" />
            </IconButton>
          </Stack>

          {pullStatus && (
            <Typography variant="caption" color="text.secondary">
              {pullStatus}
            </Typography>
          )}
          {lastSendSummary && (
            <Stack direction="row" spacing={1} flexWrap="wrap">
              {lastSendSummary.delivered_to.length > 0 && (
                <Chip
                  size="small"
                  variant="outlined"
                  color="success"
                  label={`Enviado a ${lastSendSummary.delivered_to.length}`}
                />
              )}
              {lastSendSummary.skdm_sent_to.length > 0 && (
                <Chip
                  size="small"
                  variant="outlined"
                  label={`SKDM nueva a ${lastSendSummary.skdm_sent_to.length}`}
                />
              )}
              {lastSendSummary.skipped.length > 0 && (
                <Chip
                  size="small"
                  variant="outlined"
                  color="warning"
                  label={`Omitidos: ${lastSendSummary.skipped.length}`}
                />
              )}
            </Stack>
          )}
          {error && <Alert severity="error">{error}</Alert>}

          <FileDropZone
            onFiles={handleAddFiles}
            disabled={sending}
            hint={`Suelta los archivos para enviarlos a #${channel.name}`}
          >
          <Box
            ref={scrollRef}
            sx={{
              height: { xs: 420, md: 540 },
              overflowY: "auto",
              border: 1,
              borderColor: "divider",
              borderRadius: 2,
              p: { xs: 1.5, sm: 2 },
              backgroundColor: "background.default",
            }}
          >
            {messages === null ? (
              <Box
                display="flex"
                justifyContent="center"
                alignItems="center"
                height="100%"
              >
                <CircularProgress size={20} />
              </Box>
            ) : messages.length === 0 ? (
              <Stack
                alignItems="center"
                justifyContent="center"
                sx={{ height: "100%", textAlign: "center", color: "text.secondary", px: 3 }}
              >
                <Typography variant="body1" fontWeight={600}>
                  #{channel.name} esta vacio
                </Typography>
                <Typography variant="body2" sx={{ mt: 0.5 }}>
                  Escribe el primer mensaje para empezar la conversacion del canal.
                </Typography>
              </Stack>
            ) : (
              <Stack spacing={1.25}>
                {messages.map((m) => {
                  const own = m.sender_username === ownUsername;
                  const hasBody = m.body && m.body.length > 0;
                  const canMutate = own && Boolean(m.client_id);
                  return (
                    <MessageBubble
                      key={m.id}
                      body={m.body}
                      ownBubble={own}
                      ownUsername={ownUsername}
                      createdAtMs={new Date(m.created_at).getTime()}
                      editedAtMs={m.edited_at ? new Date(m.edited_at).getTime() : null}
                      deletedAtMs={m.deleted_at ? new Date(m.deleted_at).getTime() : null}
                      reactions={m.reactions}
                      replyTo={m.reply_to}
                      canMutate={canMutate}
                      header={
                        !own ? (
                          <Typography
                            variant="caption"
                            color="text.secondary"
                            sx={{ display: "block", ml: 1 }}
                          >
                            @{m.sender_username}
                          </Typography>
                        ) : null
                      }
                      onReply={
                        m.client_id && !m.deleted_at
                          ? () =>
                              setReplyTarget({
                                client_id: m.client_id!,
                                preview_body: m.body,
                                sender_username: m.sender_username,
                              })
                          : undefined
                      }
                      onEdit={
                        canMutate && m.client_id
                          ? async (newBody) => {
                              await editChannelMessage(channel.id, m.client_id!, newBody);
                              await refresh();
                            }
                          : undefined
                      }
                      onDelete={
                        canMutate && m.client_id
                          ? async () => {
                              await deleteChannelMessage(channel.id, m.client_id!);
                              await refresh();
                            }
                          : undefined
                      }
                      onAddReaction={async (emoji) => {
                        if (!m.client_id) return;
                        await addChannelReaction(channel.id, m.client_id, emoji);
                        await refresh();
                      }}
                      onRemoveReaction={async (emoji) => {
                        if (!m.client_id) return;
                        await removeChannelReaction(channel.id, m.client_id, emoji);
                        await refresh();
                      }}
                    >
                      {hasBody && (
                        <Typography
                          variant="body2"
                          sx={{ whiteSpace: "pre-wrap" }}
                        >
                          {m.body}
                        </Typography>
                      )}
                      <MessageAttachmentChips
                        attachments={m.attachments ?? []}
                        ownBubble={own}
                      />
                    </MessageBubble>
                  );
                })}
              </Stack>
            )}
          </Box>
          </FileDropZone>

          <Stack
            spacing={1}
            component="form"
            onSubmit={handleSend}
          >
            {replyTarget && (
              <ReplyComposeBanner
                preview={replyTarget}
                onCancel={() => setReplyTarget(null)}
              />
            )}
            <AttachmentComposer
              pending={pending}
              onAdd={handleAddFiles}
              onRemove={handleRemovePending}
              disabled={sending}
            />
            <Stack direction="row" spacing={1}>
              <TextField
                placeholder={`Escribe en #${channel.name}`}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                fullWidth
                size="small"
                disabled={sending}
                inputProps={{ maxLength: 8192 }}
              />
              <Button
                type="submit"
                variant="contained"
                disabled={
                  sending ||
                  hasUploading ||
                  (draft.trim().length === 0 && readyAttachmentIds.length === 0)
                }
                startIcon={
                  sending ? <CircularProgress size={16} color="inherit" /> : null
                }
              >
                Enviar
              </Button>
            </Stack>
          </Stack>
        </Stack>
      </CardContent>
    </Card>
  );
}
