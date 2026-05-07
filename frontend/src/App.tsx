import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Container,
  Divider,
  IconButton,
  List,
  ListItem,
  ListItemSecondaryAction,
  ListItemText,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import ChatBubbleOutlineIcon from "@mui/icons-material/ChatBubbleOutline";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";

import { ApiError } from "./api/client";
import {
  ContactPublic,
  addContact,
  fetchContacts,
  removeContact,
} from "./api/contacts";
import {
  IdentityState,
  PublishResult,
  fetchIdentity,
  initIdentity,
  publishToRelay,
} from "./api/identity";
import { ConversationView } from "./components/ConversationView";

const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

type InitializedIdentity = Extract<IdentityState, { initialized: true }>;

export default function App() {
  const [identity, setIdentity] = useState<IdentityState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [openContact, setOpenContact] = useState<ContactPublic | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    fetchIdentity(ac.signal)
      .then(setIdentity)
      .catch((err) => {
        if (err.name === "AbortError") return;
        setLoadError(
          err instanceof ApiError
            ? `No pudimos consultar la identidad local: ${err.message}`
            : "No pudimos consultar la identidad local.",
        );
      });
    return () => ac.abort();
  }, []);

  return (
    <Container maxWidth="md" sx={{ py: 6 }}>
      <Stack spacing={4} alignItems="center">
        <Stack spacing={1} alignItems="center">
          <Typography variant="h3" fontWeight={700}>
            CommOs
          </Typography>
          <Typography variant="body1" color="text.secondary" textAlign="center">
            Mensajeria cifrada de extremo a extremo para tu equipo
          </Typography>
        </Stack>

        {loadError && <Alert severity="error">{loadError}</Alert>}
        {identity === null && !loadError && <CircularProgress size={20} />}

        {identity?.initialized === false && (
          <IdentitySetup onCreated={setIdentity} />
        )}

        {identity?.initialized === true && (
          <Stack spacing={3} sx={{ width: "100%" }}>
            <IdentityCard identity={identity} />
            {openContact ? (
              <ConversationView
                contact={openContact}
                onBack={() => setOpenContact(null)}
              />
            ) : (
              <ContactsPanel
                ownUsername={identity.username}
                onOpenChat={setOpenContact}
              />
            )}
          </Stack>
        )}
      </Stack>
    </Container>
  );
}

function IdentitySetup({
  onCreated,
}: {
  onCreated: (identity: IdentityState) => void;
}) {
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const usernameValid = USERNAME_PATTERN.test(username);
  const displayNameValid =
    displayName.trim().length > 0 && displayName.length <= 64;
  const canSubmit = usernameValid && displayNameValid && !submitting;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      const next = await initIdentity({
        username,
        display_name: displayName.trim(),
      });
      onCreated(next);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos crear la identidad: ${err.message}`
          : "No pudimos crear la identidad.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2} component="form" onSubmit={handleSubmit}>
          <Typography variant="h6">Configura tu identidad</Typography>
          <Typography variant="body2" color="text.secondary">
            Esta identidad se queda en tu equipo. Otras personas te encuentran
            con tu nombre de usuario.
          </Typography>

          <TextField
            label="Nombre de usuario"
            value={username}
            onChange={(e) => setUsername(e.target.value.trim().toLowerCase())}
            error={username.length > 0 && !usernameValid}
            helperText={
              username.length > 0 && !usernameValid
                ? "3 a 32 caracteres. Solo minusculas, numeros y guion bajo."
                : "Asi te encuentran tus contactos."
            }
            autoFocus
            fullWidth
          />

          <TextField
            label="Nombre visible"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            error={displayName.length > 64}
            helperText={
              displayName.length > 64
                ? "Maximo 64 caracteres."
                : "Como apareces en las conversaciones."
            }
            fullWidth
          />

          {error && <Alert severity="error">{error}</Alert>}

          <Button
            type="submit"
            variant="contained"
            disabled={!canSubmit}
            startIcon={
              submitting ? <CircularProgress size={16} color="inherit" /> : null
            }
          >
            Crear identidad
          </Button>
        </Stack>
      </CardContent>
    </Card>
  );
}

function IdentityCard({ identity }: { identity: InitializedIdentity }) {
  const [publishing, setPublishing] = useState(false);
  const [result, setResult] = useState<PublishResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handlePublish = async () => {
    setPublishing(true);
    setError(null);
    try {
      const r = await publishToRelay();
      setResult(r);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos publicar el bundle: ${err.message}`
          : "No pudimos publicar el bundle.",
      );
    } finally {
      setPublishing(false);
    }
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2}>
          <Box>
            <Typography variant="overline" color="text.secondary">
              Tu identidad local
            </Typography>
            <Typography variant="h5" fontWeight={600}>
              @{identity.username}
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {identity.display_name}
            </Typography>
          </Box>

          <Box>
            <Typography variant="overline" color="text.secondary">
              Huella publica
            </Typography>
            <Typography
              variant="body2"
              sx={{ fontFamily: "monospace", wordBreak: "break-all" }}
            >
              {formatFingerprint(identity.identity_public_key)}
            </Typography>
          </Box>

          <Divider />

          <Box>
            <Typography variant="overline" color="text.secondary">
              Publicacion en el relay
            </Typography>
            <Typography variant="body2" color="text.secondary">
              Para que otros te encuentren, publica tu paquete de claves
              publicas al relay. El relay no ve tu contenido.
            </Typography>
            <Stack direction="row" spacing={2} alignItems="center" sx={{ mt: 1 }}>
              <Button
                variant="contained"
                onClick={handlePublish}
                disabled={publishing}
                startIcon={
                  publishing ? (
                    <CircularProgress size={16} color="inherit" />
                  ) : null
                }
              >
                Publicar al relay
              </Button>
              {result && (
                <Chip
                  label={`Publicado · ${result.one_time_prekey_count} OPKs disponibles`}
                  color="success"
                  variant="outlined"
                  size="small"
                />
              )}
            </Stack>
            {error && (
              <Alert severity="error" sx={{ mt: 1 }}>
                {error}
              </Alert>
            )}
          </Box>
        </Stack>
      </CardContent>
    </Card>
  );
}

function ContactsPanel({
  ownUsername,
  onOpenChat,
}: {
  ownUsername: string;
  onOpenChat: (contact: ContactPublic) => void;
}) {
  const [contacts, setContacts] = useState<ContactPublic[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [usernameInput, setUsernameInput] = useState("");
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setListError(null);
    try {
      const list = await fetchContacts(signal);
      setContacts(list);
    } catch (err) {
      if ((err as Error).name === "AbortError") return;
      setListError(
        err instanceof ApiError
          ? `No pudimos cargar los contactos: ${err.message}`
          : "No pudimos cargar los contactos.",
      );
    }
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    void refresh(ac.signal);
    return () => ac.abort();
  }, [refresh]);

  const handleAdd = async (event: FormEvent) => {
    event.preventDefault();
    const username = usernameInput.trim().toLowerCase();
    if (!USERNAME_PATTERN.test(username)) {
      setAddError("Nombre de usuario invalido.");
      return;
    }
    if (username === ownUsername) {
      setAddError("No podes agregarte a vos mismo.");
      return;
    }
    setAdding(true);
    setAddError(null);
    try {
      await addContact(username);
      setUsernameInput("");
      await refresh();
    } catch (err) {
      setAddError(
        err instanceof ApiError
          ? `No pudimos agregar al contacto: ${err.message}`
          : "No pudimos agregar al contacto.",
      );
    } finally {
      setAdding(false);
    }
  };

  const handleRemove = async (username: string) => {
    try {
      await removeContact(username);
      await refresh();
    } catch (err) {
      setListError(
        err instanceof ApiError
          ? `No pudimos eliminar al contacto: ${err.message}`
          : "No pudimos eliminar al contacto.",
      );
    }
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2}>
          <Typography variant="h6">Tus contactos</Typography>

          <Stack
            direction={{ xs: "column", sm: "row" }}
            spacing={1}
            component="form"
            onSubmit={handleAdd}
          >
            <TextField
              label="Agregar por nombre de usuario"
              value={usernameInput}
              onChange={(e) =>
                setUsernameInput(e.target.value.trim().toLowerCase())
              }
              fullWidth
              size="small"
            />
            <Button
              type="submit"
              variant="contained"
              disabled={adding || usernameInput.length === 0}
              startIcon={
                adding ? <CircularProgress size={16} color="inherit" /> : null
              }
            >
              Agregar
            </Button>
          </Stack>

          {addError && <Alert severity="error">{addError}</Alert>}
          {listError && <Alert severity="error">{listError}</Alert>}

          {contacts === null ? (
            <CircularProgress size={20} />
          ) : contacts.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              Aun no hay contactos. Agrega a alguien por su nombre de usuario.
            </Typography>
          ) : (
            <List dense>
              {contacts.map((c) => (
                <ListItem key={c.username} divider>
                  <ListItemText
                    primary={`@${c.username}`}
                    secondary={
                      c.display_name
                        ? `${c.display_name} · ${formatFingerprintShort(
                            c.identity_public_key,
                          )}`
                        : formatFingerprintShort(c.identity_public_key)
                    }
                    secondaryTypographyProps={{
                      sx: { fontFamily: "monospace" },
                    }}
                  />
                  <ListItemSecondaryAction>
                    <IconButton
                      edge="end"
                      aria-label={`Abrir chat con ${c.username}`}
                      onClick={() => onOpenChat(c)}
                      sx={{ mr: 0.5 }}
                    >
                      <ChatBubbleOutlineIcon fontSize="small" />
                    </IconButton>
                    <IconButton
                      edge="end"
                      aria-label={`Eliminar ${c.username}`}
                      onClick={() => handleRemove(c.username)}
                    >
                      <DeleteOutlineIcon fontSize="small" />
                    </IconButton>
                  </ListItemSecondaryAction>
                </ListItem>
              ))}
            </List>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}

function formatFingerprint(hex: string): string {
  return hex.toUpperCase().match(/.{1,4}/g)?.join(" ") ?? hex;
}

function formatFingerprintShort(hex: string): string {
  const upper = hex.toUpperCase();
  return `${upper.slice(0, 8)}…${upper.slice(-4)}`;
}
