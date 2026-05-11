import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CircularProgress,
  IconButton,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import RefreshIcon from "@mui/icons-material/Refresh";

import VerifiedUserIcon from "@mui/icons-material/VerifiedUser";
import GppMaybeOutlinedIcon from "@mui/icons-material/GppMaybeOutlined";

import { uploadAttachment } from "../api/attachments";
import { ApiError } from "../api/client";
import { ContactPublic, fetchSafetyNumber } from "../api/contacts";
import {
  MessagePublic,
  ReplyPreview,
  addReaction,
  deleteMessage,
  editMessage,
  fetchMessages,
  pullMessages,
  removeReaction,
  sendMessage,
} from "../api/conversations";
import { useRealtimeRefresh } from "../api/realtime";
import { MessageBubble } from "./MessageBubble";
import { ReplyComposeBanner } from "./ReplyComposeBanner";
import { UsernameAvatar } from "./UsernameAvatar";
import { VerifyContactDialog } from "./VerifyContactDialog";
import {
  AttachmentComposer,
  FileDropZone,
  MessageAttachmentChips,
  PendingAttachment,
} from "./AttachmentControls";

// SSE delivers the live signal; polling is now only a backstop for the
// case where the EventSource cannot stay open (e.g. the backend is mid
// hot-reload). We keep it generous so it doesn't spam the relay.
const POLL_INTERVAL_MS = 30000;

let _tempIdCounter = 0;
const nextTempId = () => `pa-${Date.now()}-${++_tempIdCounter}`;

export function ConversationView({
  contact,
  ownUsername,
  onBack,
}: {
  contact: ContactPublic;
  ownUsername: string;
  onBack: () => void;
}) {
  const [messages, setMessages] = useState<MessagePublic[] | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<PendingAttachment[]>([]);
  const [sending, setSending] = useState(false);
  const [pullStatus, setPullStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [verifyOpen, setVerifyOpen] = useState(false);
  const [replyTarget, setReplyTarget] = useState<ReplyPreview | null>(null);
  // Local override so the header icon flips immediately after the
  // user closes the verify dialog, without needing the parent to
  // re-fetch the contact list.
  const [verifiedAtOverride, setVerifiedAtOverride] = useState<
    string | null | undefined
  >(undefined);
  const verifiedAt =
    verifiedAtOverride === undefined ? contact.verified_at : verifiedAtOverride;
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const refresh = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const list = await fetchMessages(contact.username, signal);
        setMessages(list);
        return list;
      } catch (err) {
        if ((err as Error).name === "AbortError") return null;
        setError(
          err instanceof ApiError
            ? `No pudimos cargar los mensajes: ${err.message}`
            : "No pudimos cargar los mensajes.",
        );
        return null;
      }
    },
    [contact.username],
  );

  const pullAndRefresh = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const summary = await pullMessages(signal);
        if (summary.decrypted > 0 || summary.skipped > 0) {
          const note =
            summary.skipped > 0
              ? `${summary.decrypted} nuevos, ${summary.skipped} ignorados`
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

  // Live refresh on backend push: any time the local DB acquires new
  // rows the SSE stream nudges us to re-render the visible thread.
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
      await sendMessage(
        contact.username,
        draft,
        readyAttachmentIds,
        replyTarget?.client_id ?? null,
      );
      setReplyTarget(null);
      setDraft("");
      setPending([]);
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
              aria-label="Volver a contactos"
            >
              <ArrowBackIcon fontSize="small" />
            </IconButton>
            <UsernameAvatar
              username={contact.username}
              size={40}
              verified={Boolean(verifiedAt)}
            />
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="h6" fontWeight={700} noWrap>
                @{contact.username}
              </Typography>
              {contact.display_name && (
                <Typography variant="body2" color="text.secondary" noWrap>
                  {contact.display_name}
                </Typography>
              )}
            </Box>
            <Tooltip
              title={
                verifiedAt
                  ? "Identidad verificada"
                  : "Verificar identidad"
              }
            >
              <IconButton
                size="small"
                onClick={() => setVerifyOpen(true)}
                aria-label="Verificar identidad"
              >
                {verifiedAt ? (
                  <VerifiedUserIcon fontSize="small" color="success" />
                ) : (
                  <GppMaybeOutlinedIcon fontSize="small" />
                )}
              </IconButton>
            </Tooltip>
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
          {error && <Alert severity="error">{error}</Alert>}

          <FileDropZone
            onFiles={handleAddFiles}
            disabled={sending}
            hint={`Suelta los archivos para enviarlos a @${contact.username}`}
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
              <Box display="flex" justifyContent="center" alignItems="center" height="100%">
                <CircularProgress size={20} />
              </Box>
            ) : messages.length === 0 ? (
              <Stack
                alignItems="center"
                justifyContent="center"
                sx={{ height: "100%", textAlign: "center", color: "text.secondary", px: 3 }}
              >
                <UsernameAvatar
                  username={contact.username}
                  size={64}
                  verified={Boolean(verifiedAt)}
                />
                <Typography variant="body1" sx={{ mt: 1.5, fontWeight: 600 }}>
                  Empieza la conversacion con @{contact.username}
                </Typography>
                <Typography variant="body2" sx={{ mt: 0.5 }}>
                  Los mensajes se cifran de extremo a extremo. Tu primer mensaje
                  abre una sesion segura.
                </Typography>
              </Stack>
            ) : (
              <Stack spacing={1.25}>
                {messages.map((m) => {
                  const own = m.direction === "outgoing";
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
                      onReply={
                        m.client_id && !m.deleted_at
                          ? () =>
                              setReplyTarget({
                                client_id: m.client_id!,
                                preview_body: m.body,
                                sender_username: own
                                  ? ownUsername
                                  : contact.username,
                              })
                          : undefined
                      }
                      onEdit={
                        canMutate && m.client_id
                          ? async (newBody) => {
                              await editMessage(contact.username, m.client_id!, newBody);
                              await refresh();
                            }
                          : undefined
                      }
                      onDelete={
                        canMutate && m.client_id
                          ? async () => {
                              await deleteMessage(contact.username, m.client_id!);
                              await refresh();
                            }
                          : undefined
                      }
                      onAddReaction={async (emoji) => {
                        if (!m.client_id) return;
                        await addReaction(contact.username, m.client_id, emoji);
                        await refresh();
                      }}
                      onRemoveReaction={async (emoji) => {
                        if (!m.client_id) return;
                        await removeReaction(contact.username, m.client_id, emoji);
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
                placeholder={`Escribe un mensaje a @${contact.username}`}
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

      <VerifyContactDialog
        open={verifyOpen}
        username={contact.username}
        onClose={() => setVerifyOpen(false)}
        onChanged={() => {
          // Refetch the safety-number to learn the new verified_at
          // without making the parent reload the contact list.
          void fetchSafetyNumber(contact.username).then((sn) =>
            setVerifiedAtOverride(sn.verified_at),
          );
        }}
      />
    </Card>
  );
}
