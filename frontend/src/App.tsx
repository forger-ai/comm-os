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
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Grid,
  IconButton,
  List,
  ListItem,
  ListItemSecondaryAction,
  ListItemText,
  Stack,
  Tab,
  Tabs,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import ChatBubbleOutlineIcon from "@mui/icons-material/ChatBubbleOutline";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import VerifiedUserIcon from "@mui/icons-material/VerifiedUser";

import { ApiError } from "./api/client";
import {
  ImportSummary,
  SyncToSiblingsResult,
  exportBackup,
  importBackup,
  syncToSiblings,
} from "./api/backup";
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
  fetchRecoveryPhrase,
  initIdentity,
  linkDevice,
  publishToRelay,
  refillPreKeys,
  restoreIdentity,
} from "./api/identity";
import { ChannelConversationView } from "./components/ChannelConversationView";
import { ConversationView } from "./components/ConversationView";
import { SearchPanel } from "./components/SearchPanel";
import { WorkspaceDetail } from "./components/WorkspaceDetail";
import { WorkspacesPanel } from "./components/WorkspacesPanel";
import { ChannelPublic, WorkspacePublic } from "./api/workspaces";

const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

type InitializedIdentity = Extract<IdentityState, { initialized: true }>;

type Tab = "contacts" | "workspaces" | "search";

export default function App() {
  const [identity, setIdentity] = useState<IdentityState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("contacts");
  const [openContact, setOpenContact] = useState<ContactPublic | null>(null);
  const [openWorkspace, setOpenWorkspace] = useState<WorkspacePublic | null>(
    null,
  );
  const [openChannel, setOpenChannel] = useState<ChannelPublic | null>(null);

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

  useEffect(() => {
    if (identity?.initialized !== true) return;
    const ac = new AbortController();
    refillPreKeys(ac.signal).catch((err) => {
      if (err.name === "AbortError") return;
      // Refill failures (e.g., relay unreachable) are non-fatal at startup;
      // logged for the agent without surfacing to the user.
      // eslint-disable-next-line no-console
      console.warn("refill-prekeys at startup failed:", err);
    });
    return () => ac.abort();
  }, [identity?.initialized === true ? identity.username : null]);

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
            <Tabs
              value={tab}
              onChange={(_, value: Tab) => {
                setTab(value);
                setOpenContact(null);
                setOpenWorkspace(null);
                setOpenChannel(null);
              }}
              variant="fullWidth"
            >
              <Tab value="contacts" label="Contactos" />
              <Tab value="workspaces" label="Espacios" />
              <Tab value="search" label="Buscar" />
            </Tabs>

            {tab === "contacts" &&
              (openContact ? (
                <ConversationView
                  contact={openContact}
                  ownUsername={identity.username}
                  onBack={() => setOpenContact(null)}
                />
              ) : (
                <ContactsPanel
                  ownUsername={identity.username}
                  onOpenChat={setOpenContact}
                />
              ))}

            {tab === "workspaces" &&
              (openChannel && openWorkspace ? (
                <ChannelConversationView
                  channel={openChannel}
                  workspaceName={openWorkspace.name}
                  ownUsername={identity.username}
                  onBack={() => setOpenChannel(null)}
                />
              ) : openWorkspace ? (
                <WorkspaceDetail
                  workspace={openWorkspace}
                  ownUsername={identity.username}
                  onBack={() => setOpenWorkspace(null)}
                  onOpenChannel={setOpenChannel}
                  onWorkspaceDeleted={() => setOpenWorkspace(null)}
                />
              ) : (
                <WorkspacesPanel onOpenWorkspace={setOpenWorkspace} />
              ))}

            {tab === "search" && <SearchPanel />}
          </Stack>
        )}
      </Stack>
    </Container>
  );
}

type SetupMode = "create" | "restore" | "link";

function IdentitySetup({
  onCreated,
}: {
  onCreated: (identity: IdentityState) => void;
}) {
  const [mode, setMode] = useState<SetupMode>("create");
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [phrase, setPhrase] = useState("");
  const [deviceId, setDeviceId] = useState<string>("2");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const usernameValid = USERNAME_PATTERN.test(username);
  const displayNameValid =
    displayName.trim().length > 0 && displayName.length <= 64;
  const phraseWordCount = phrase.trim().split(/\s+/).filter(Boolean).length;
  const phraseValid = phraseWordCount === 24;
  const deviceIdNum = Number.parseInt(deviceId, 10);
  const deviceIdValid =
    Number.isFinite(deviceIdNum) && deviceIdNum >= 2 && deviceIdNum <= 255;

  const baseValid = usernameValid && displayNameValid && !submitting;
  const canSubmit =
    mode === "create"
      ? baseValid
      : mode === "restore"
        ? baseValid && phraseValid
        : baseValid && phraseValid && deviceIdValid;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      let next: IdentityState;
      if (mode === "create") {
        next = await initIdentity({
          username,
          display_name: displayName.trim(),
        });
      } else if (mode === "restore") {
        next = await restoreIdentity({
          username,
          display_name: displayName.trim(),
          recovery_phrase: phrase.trim(),
        });
      } else {
        next = await linkDevice({
          username,
          display_name: displayName.trim(),
          recovery_phrase: phrase.trim(),
          device_id: deviceIdNum,
        });
      }
      onCreated(next);
    } catch (err) {
      const fallback =
        mode === "create"
          ? "No pudimos crear la identidad."
          : mode === "restore"
            ? "No pudimos restaurar la identidad."
            : "No pudimos vincular este equipo.";
      setError(
        err instanceof ApiError
          ? `${fallback.replace(".", "")}: ${err.message}`
          : fallback,
      );
    } finally {
      setSubmitting(false);
    }
  };

  const helpText =
    mode === "create"
      ? "Esta identidad se queda en tu equipo. Despues podes guardar tu frase de recuperacion para volver a entrar desde otra maquina."
      : mode === "restore"
        ? "Pega tu frase de 24 palabras para recuperar tu identidad. Mensajes y contactos previos no se restauran."
        : "Vincula este equipo a una identidad ya existente. Mantenes el otro equipo activo y empezas a ver lo que mandas y recibis en ambos. Los mensajes anteriores no se sincronizan automaticamente.";

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2} component="form" onSubmit={handleSubmit}>
          <Typography variant="h6">Configura tu identidad</Typography>

          <ToggleButtonGroup
            value={mode}
            exclusive
            onChange={(_, value) => {
              if (value) setMode(value);
            }}
            size="small"
          >
            <ToggleButton value="create">Crear nueva</ToggleButton>
            <ToggleButton value="restore">Restaurar con frase</ToggleButton>
            <ToggleButton value="link">Vincular este equipo</ToggleButton>
          </ToggleButtonGroup>

          <Typography variant="body2" color="text.secondary">
            {helpText}
          </Typography>

          <TextField
            label="Nombre de usuario"
            value={username}
            onChange={(e) => setUsername(e.target.value.trim().toLowerCase())}
            error={username.length > 0 && !usernameValid}
            helperText={
              username.length > 0 && !usernameValid
                ? "3 a 32 caracteres. Solo minusculas, numeros y guion bajo."
                : mode === "link"
                  ? "Tu nombre de usuario ya existente."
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
                : mode === "link"
                  ? "Como queres llamar a este equipo (ej. 'Laptop')."
                  : "Como apareces en las conversaciones."
            }
            fullWidth
          />

          {(mode === "restore" || mode === "link") && (
            <TextField
              label="Frase de recuperacion (24 palabras)"
              value={phrase}
              onChange={(e) => setPhrase(e.target.value)}
              error={phrase.length > 0 && !phraseValid}
              helperText={
                phrase.length === 0
                  ? "Separa las palabras con espacios."
                  : !phraseValid
                    ? `${phraseWordCount} de 24 palabras.`
                    : "Frase con la cantidad correcta de palabras."
              }
              multiline
              minRows={3}
              fullWidth
            />
          )}

          {mode === "link" && (
            <TextField
              label="ID de este equipo"
              value={deviceId}
              onChange={(e) => setDeviceId(e.target.value.replace(/[^\d]/g, ""))}
              error={deviceId.length > 0 && !deviceIdValid}
              helperText={
                !deviceIdValid && deviceId.length > 0
                  ? "Numero entre 2 y 255. El equipo principal es el 1."
                  : "Numero entre 2 y 255 distinto al de tus otros equipos. Por defecto 2 (segundo equipo)."
              }
              fullWidth
              inputProps={{ inputMode: "numeric", pattern: "[0-9]*" }}
            />
          )}

          {error && <Alert severity="error">{error}</Alert>}

          <Button
            type="submit"
            variant="contained"
            disabled={!canSubmit}
            startIcon={
              submitting ? <CircularProgress size={16} color="inherit" /> : null
            }
          >
            {mode === "create"
              ? "Crear identidad"
              : mode === "restore"
                ? "Restaurar identidad"
                : "Vincular equipo"}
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
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [recoveryPhrase, setRecoveryPhrase] = useState<string | null>(null);
  const [recoveryError, setRecoveryError] = useState<string | null>(null);
  const [recoveryLoading, setRecoveryLoading] = useState(false);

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

  const handleShowRecovery = async () => {
    setRecoveryOpen(true);
    if (recoveryPhrase !== null) return;
    setRecoveryLoading(true);
    setRecoveryError(null);
    try {
      const { phrase } = await fetchRecoveryPhrase();
      setRecoveryPhrase(phrase);
    } catch (err) {
      setRecoveryError(
        err instanceof ApiError
          ? `No pudimos mostrar la frase: ${err.message}`
          : "No pudimos mostrar la frase.",
      );
    } finally {
      setRecoveryLoading(false);
    }
  };

  const closeRecovery = () => {
    setRecoveryOpen(false);
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2}>
          <Box>
            <Typography variant="overline" color="text.secondary">
              Tu identidad local
            </Typography>
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
              <Typography variant="h5" fontWeight={600}>
                @{identity.username}
              </Typography>
              <Chip
                label={`Equipo ${identity.device_id}`}
                size="small"
                variant="outlined"
                color={identity.device_id === 1 ? "primary" : "default"}
              />
            </Stack>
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

          <Divider />

          <Box>
            <Typography variant="overline" color="text.secondary">
              Frase de recuperacion
            </Typography>
            <Typography variant="body2" color="text.secondary">
              Guarda estas 24 palabras en un lugar seguro. Te dejan recuperar
              tu identidad si reinstalas Forger o cambias de equipo.
            </Typography>
            <Button
              variant="outlined"
              onClick={handleShowRecovery}
              sx={{ mt: 1 }}
            >
              Mostrar frase de recuperacion
            </Button>
          </Box>

          <Divider />

          <BackupSection />
        </Stack>
      </CardContent>

      <Dialog open={recoveryOpen} onClose={closeRecovery} maxWidth="sm" fullWidth>
        <DialogTitle>Tu frase de recuperacion</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            <Alert severity="warning">
              Cualquiera con esta frase puede tomar tu identidad. No la
              compartas con nadie y guardala fuera de linea.
            </Alert>
            {recoveryLoading && <CircularProgress size={20} />}
            {recoveryError && <Alert severity="error">{recoveryError}</Alert>}
            {recoveryPhrase && (
              <Grid container spacing={1}>
                {recoveryPhrase.split(/\s+/).map((word, idx) => (
                  <Grid item xs={6} sm={4} md={3} key={`${idx}-${word}`}>
                    <Box
                      sx={{
                        display: "flex",
                        alignItems: "baseline",
                        gap: 1,
                        px: 1,
                        py: 0.75,
                        border: 1,
                        borderColor: "divider",
                        borderRadius: 1,
                        fontFamily: "monospace",
                      }}
                    >
                      <Typography
                        variant="caption"
                        color="text.secondary"
                        sx={{ minWidth: 20 }}
                      >
                        {idx + 1}.
                      </Typography>
                      <Typography variant="body2">{word}</Typography>
                    </Box>
                  </Grid>
                ))}
              </Grid>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={closeRecovery}>Cerrar</Button>
        </DialogActions>
      </Dialog>
    </Card>
  );
}

function BackupSection() {
  const [exporting, setExporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<SyncToSiblingsResult | null>(
    null,
  );
  const [syncError, setSyncError] = useState<string | null>(null);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [importSummary, setImportSummary] = useState<ImportSummary | null>(
    null,
  );
  const [importOpen, setImportOpen] = useState(false);
  const [phrase, setPhrase] = useState("");
  const [file, setFile] = useState<File | null>(null);

  const handleExport = async () => {
    setExporting(true);
    setImportError(null);
    try {
      await exportBackup();
    } catch (err) {
      setImportError(
        err instanceof ApiError
          ? `No pudimos exportar: ${err.message}`
          : "No pudimos exportar.",
      );
    } finally {
      setExporting(false);
    }
  };

  const handleSyncToSiblings = async () => {
    setSyncing(true);
    setSyncError(null);
    setSyncResult(null);
    try {
      const result = await syncToSiblings();
      setSyncResult(result);
    } catch (err) {
      setSyncError(
        err instanceof ApiError
          ? `No pudimos sincronizar: ${err.message}`
          : "No pudimos sincronizar.",
      );
    } finally {
      setSyncing(false);
    }
  };

  const handleImport = async () => {
    if (!file || phrase.trim().length === 0) return;
    setImporting(true);
    setImportError(null);
    setImportSummary(null);
    try {
      const summary = await importBackup(file, phrase.trim());
      setImportSummary(summary);
      setImportOpen(false);
      setPhrase("");
      setFile(null);
    } catch (err) {
      setImportError(
        err instanceof ApiError
          ? `No pudimos importar: ${err.message}`
          : "No pudimos importar.",
      );
    } finally {
      setImporting(false);
    }
  };

  return (
    <Box>
      <Typography variant="overline" color="text.secondary">
        Respaldo local
      </Typography>
      <Typography variant="body2" color="text.secondary">
        Descarga un archivo cifrado con tu historial (contactos, mensajes,
        canales, adjuntos, reacciones). Solo se abre con tu frase de
        recuperacion. Para restaurar en otro equipo: instala CommOs,
        ingresa la misma frase, y sube el archivo.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 1 }} flexWrap="wrap" useFlexGap>
        <Button
          variant="contained"
          onClick={() => void handleExport()}
          disabled={exporting}
          startIcon={
            exporting ? <CircularProgress size={16} color="inherit" /> : null
          }
        >
          Exportar respaldo
        </Button>
        <Button
          variant="outlined"
          onClick={() => {
            setImportOpen(true);
            setImportError(null);
            setImportSummary(null);
          }}
        >
          Importar respaldo
        </Button>
        <Button
          variant="outlined"
          onClick={() => void handleSyncToSiblings()}
          disabled={syncing}
          startIcon={
            syncing ? <CircularProgress size={16} color="inherit" /> : null
          }
        >
          Sincronizar a mis otros equipos
        </Button>
      </Stack>
      {syncResult && (
        <Alert severity="success" sx={{ mt: 1 }}>
          {syncResult.siblings_notified > 0
            ? `Respaldo enviado a ${syncResult.siblings_notified} de tus otros equipos.`
            : "No hay otros equipos vinculados todavia. El respaldo se subio al relay y queda disponible cuando vincules el siguiente equipo."}
        </Alert>
      )}
      {syncError && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {syncError}
        </Alert>
      )}
      {importSummary && (
        <Alert severity="success" sx={{ mt: 1 }}>
          Importado: {importSummary.contacts_added} contactos,{" "}
          {importSummary.messages_added} mensajes,{" "}
          {importSummary.channel_messages_added} mensajes de canal,{" "}
          {importSummary.attachments_added} adjuntos.
        </Alert>
      )}
      {importError && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {importError}
        </Alert>
      )}

      <Dialog
        open={importOpen}
        onClose={() => !importing && setImportOpen(false)}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>Importar respaldo</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            <Typography variant="body2" color="text.secondary">
              Elegi el archivo .commos-backup y pega la frase de recuperacion
              con la que se creo. Se ignoran filas que ya tengas localmente,
              asi que reimportar el mismo archivo es seguro.
            </Typography>
            <Button variant="outlined" component="label">
              {file ? file.name : "Seleccionar archivo"}
              <input
                type="file"
                hidden
                accept=".commos-backup,application/octet-stream"
                onChange={(e) => {
                  const next = e.target.files?.[0] ?? null;
                  setFile(next);
                }}
              />
            </Button>
            <TextField
              label="Frase de recuperacion (24 palabras)"
              value={phrase}
              onChange={(e) => setPhrase(e.target.value)}
              multiline
              minRows={3}
              fullWidth
            />
            {importError && <Alert severity="error">{importError}</Alert>}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setImportOpen(false)} disabled={importing}>
            Cancelar
          </Button>
          <Button
            onClick={() => void handleImport()}
            variant="contained"
            disabled={
              importing ||
              !file ||
              phrase.trim().split(/\s+/).filter(Boolean).length !== 24
            }
            startIcon={
              importing ? <CircularProgress size={16} color="inherit" /> : null
            }
          >
            Importar
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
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
                    primary={
                      <Stack
                        direction="row"
                        spacing={0.5}
                        alignItems="center"
                      >
                        <span>@{c.username}</span>
                        {c.verified_at && (
                          <VerifiedUserIcon
                            fontSize="inherit"
                            color="success"
                            titleAccess={`Verificado ${new Date(
                              c.verified_at,
                            ).toLocaleDateString()}`}
                          />
                        )}
                      </Stack>
                    }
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
