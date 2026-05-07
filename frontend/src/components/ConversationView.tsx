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
  Typography,
} from "@mui/material";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import RefreshIcon from "@mui/icons-material/Refresh";

import { ApiError } from "../api/client";
import { ContactPublic } from "../api/contacts";
import {
  MessagePublic,
  fetchMessages,
  pullMessages,
  sendMessage,
} from "../api/conversations";

const POLL_INTERVAL_MS = 4000;

export function ConversationView({
  contact,
  onBack,
}: {
  contact: ContactPublic;
  onBack: () => void;
}) {
  const [messages, setMessages] = useState<MessagePublic[] | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [pullStatus, setPullStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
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

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages?.length]);

  const handleSend = async (event: FormEvent) => {
    event.preventDefault();
    const body = draft.trim();
    if (body.length === 0 || sending) return;
    setSending(true);
    setError(null);
    try {
      await sendMessage(contact.username, body);
      setDraft("");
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
      <CardContent>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} alignItems="center">
            <IconButton
              size="small"
              onClick={onBack}
              aria-label="Volver a contactos"
            >
              <ArrowBackIcon fontSize="small" />
            </IconButton>
            <Box sx={{ flex: 1 }}>
              <Typography variant="h6">@{contact.username}</Typography>
              {contact.display_name && (
                <Typography variant="body2" color="text.secondary">
                  {contact.display_name}
                </Typography>
              )}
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
          {error && <Alert severity="error">{error}</Alert>}

          <Box
            ref={scrollRef}
            sx={{
              height: 360,
              overflowY: "auto",
              border: 1,
              borderColor: "divider",
              borderRadius: 1,
              p: 2,
              backgroundColor: "background.default",
            }}
          >
            {messages === null ? (
              <Box display="flex" justifyContent="center" alignItems="center" height="100%">
                <CircularProgress size={20} />
              </Box>
            ) : messages.length === 0 ? (
              <Typography
                variant="body2"
                color="text.secondary"
                textAlign="center"
                sx={{ mt: 4 }}
              >
                Aun no hay mensajes. Escribe el primero abajo.
              </Typography>
            ) : (
              <Stack spacing={1}>
                {messages.map((m) => (
                  <Box
                    key={m.id}
                    sx={{
                      alignSelf:
                        m.direction === "outgoing" ? "flex-end" : "flex-start",
                      maxWidth: "75%",
                    }}
                  >
                    <Box
                      sx={{
                        px: 1.5,
                        py: 1,
                        borderRadius: 2,
                        backgroundColor:
                          m.direction === "outgoing"
                            ? "primary.main"
                            : "action.hover",
                        color:
                          m.direction === "outgoing"
                            ? "primary.contrastText"
                            : "text.primary",
                      }}
                    >
                      <Typography variant="body2" sx={{ whiteSpace: "pre-wrap" }}>
                        {m.body}
                      </Typography>
                    </Box>
                    <Typography
                      variant="caption"
                      color="text.secondary"
                      sx={{
                        display: "block",
                        textAlign:
                          m.direction === "outgoing" ? "right" : "left",
                        mt: 0.25,
                      }}
                    >
                      {new Date(m.created_at).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </Typography>
                  </Box>
                ))}
              </Stack>
            )}
          </Box>

          <Stack
            direction="row"
            spacing={1}
            component="form"
            onSubmit={handleSend}
          >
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
              disabled={sending || draft.trim().length === 0}
              startIcon={
                sending ? <CircularProgress size={16} color="inherit" /> : null
              }
            >
              Enviar
            </Button>
          </Stack>
        </Stack>
      </CardContent>
    </Card>
  );
}
