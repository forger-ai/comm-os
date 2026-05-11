import { useState } from "react";
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Drawer,
  Grid,
  IconButton,
  Stack,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import DarkModeOutlinedIcon from "@mui/icons-material/DarkModeOutlined";
import LightModeOutlinedIcon from "@mui/icons-material/LightModeOutlined";
import SettingsBrightnessOutlinedIcon from "@mui/icons-material/SettingsBrightnessOutlined";

import {
  ImportSummary,
  SyncToSiblingsResult,
  exportBackup,
  importBackup,
  syncToSiblings,
} from "../api/backup";
import { ApiError } from "../api/client";
import {
  IdentityState,
  PublishResult,
  fetchRecoveryPhrase,
  publishToRelay,
} from "../api/identity";
import { useColorMode } from "../colorMode";
import { UsernameAvatar } from "./UsernameAvatar";

type InitializedIdentity = Extract<IdentityState, { initialized: true }>;

export function SettingsDrawer({
  open,
  identity,
  onClose,
}: {
  open: boolean;
  identity: InitializedIdentity;
  onClose: () => void;
}) {
  return (
    <Drawer
      anchor="right"
      open={open}
      onClose={onClose}
      PaperProps={{
        sx: { width: { xs: "100%", sm: 420 }, maxWidth: "100%" },
      }}
    >
      <Stack
        direction="row"
        alignItems="center"
        spacing={1}
        sx={{ px: 2.5, py: 2, borderBottom: 1, borderColor: "divider" }}
      >
        <Typography variant="h6" sx={{ flex: 1 }}>
          Configuracion
        </Typography>
        <IconButton onClick={onClose} aria-label="Cerrar">
          <CloseIcon />
        </IconButton>
      </Stack>
      <Box sx={{ p: 2.5, overflowY: "auto" }}>
        <Stack spacing={3}>
          <IdentityBlock identity={identity} />
          <Divider />
          <AppearanceBlock />
          <Divider />
          <PublishBlock />
          <Divider />
          <RecoveryBlock />
          <Divider />
          <BackupBlock />
        </Stack>
      </Box>
    </Drawer>
  );
}

function IdentityBlock({ identity }: { identity: InitializedIdentity }) {
  return (
    <Stack direction="row" spacing={2} alignItems="center">
      <UsernameAvatar
        username={identity.username}
        size={56}
        variant="primary"
      />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Stack direction="row" spacing={1} alignItems="center">
          <Typography variant="h6" fontWeight={700} noWrap>
            @{identity.username}
          </Typography>
          <Chip
            label={`Equipo ${identity.device_id}`}
            size="small"
            color={identity.device_id === 1 ? "primary" : "default"}
            variant="outlined"
          />
        </Stack>
        <Typography variant="body2" color="text.secondary" noWrap>
          {identity.display_name}
        </Typography>
        <Typography
          variant="caption"
          color="text.secondary"
          sx={{ fontFamily: "monospace", display: "block", mt: 0.5 }}
        >
          {shortFingerprint(identity.identity_public_key)}
        </Typography>
      </Box>
    </Stack>
  );
}

function AppearanceBlock() {
  const { preference, setPreference } = useColorMode();
  return (
    <Box>
      <SectionTitle>Apariencia</SectionTitle>
      <ToggleButtonGroup
        value={preference}
        exclusive
        onChange={(_, value) => {
          if (value) setPreference(value);
        }}
        size="small"
        fullWidth
        sx={{ mt: 1 }}
      >
        <ToggleButton value="light">
          <LightModeOutlinedIcon fontSize="small" sx={{ mr: 1 }} />
          Claro
        </ToggleButton>
        <ToggleButton value="auto">
          <SettingsBrightnessOutlinedIcon fontSize="small" sx={{ mr: 1 }} />
          Auto
        </ToggleButton>
        <ToggleButton value="dark">
          <DarkModeOutlinedIcon fontSize="small" sx={{ mr: 1 }} />
          Oscuro
        </ToggleButton>
      </ToggleButtonGroup>
    </Box>
  );
}

function PublishBlock() {
  const [publishing, setPublishing] = useState(false);
  const [result, setResult] = useState<PublishResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handle = async () => {
    setPublishing(true);
    setError(null);
    try {
      setResult(await publishToRelay());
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
    <Box>
      <SectionTitle>Publicar al relay</SectionTitle>
      <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
        Para que otros te encuentren, publica tu paquete de claves publicas al
        relay. El relay no ve tu contenido.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 1 }} alignItems="center">
        <Button
          variant="contained"
          onClick={handle}
          disabled={publishing}
          startIcon={
            publishing ? <CircularProgress size={16} color="inherit" /> : null
          }
        >
          Publicar
        </Button>
        {result && (
          <Chip
            label={`Publicado · ${result.one_time_prekey_count} OPKs`}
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
  );
}

function RecoveryBlock() {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [phrase, setPhrase] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleOpen = async () => {
    setOpen(true);
    if (phrase !== null) return;
    setLoading(true);
    setError(null);
    try {
      const { phrase: p } = await fetchRecoveryPhrase();
      setPhrase(p);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos mostrar la frase: ${err.message}`
          : "No pudimos mostrar la frase.",
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <Box>
      <SectionTitle>Frase de recuperacion</SectionTitle>
      <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
        24 palabras para recuperar tu identidad en otro equipo. Guardalas
        fuera de linea.
      </Typography>
      <Button variant="outlined" onClick={handleOpen} sx={{ mt: 1 }}>
        Mostrar frase
      </Button>

      <Dialog open={open} onClose={() => setOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Tu frase de recuperacion</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            <Alert severity="warning">
              Cualquiera con esta frase puede tomar tu identidad. No la
              compartas y guardala fuera de linea.
            </Alert>
            {loading && <CircularProgress size={20} />}
            {error && <Alert severity="error">{error}</Alert>}
            {phrase && (
              <Grid container spacing={1}>
                {phrase.split(/\s+/).map((word, idx) => (
                  <Grid item xs={6} sm={4} key={`${idx}-${word}`}>
                    <Box
                      sx={{
                        display: "flex",
                        alignItems: "baseline",
                        gap: 1,
                        px: 1.25,
                        py: 0.75,
                        border: 1,
                        borderColor: "divider",
                        borderRadius: 1.5,
                        fontFamily: "monospace",
                        backgroundColor: "background.default",
                      }}
                    >
                      <Typography
                        variant="caption"
                        color="text.secondary"
                        sx={{ minWidth: 22 }}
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
          <Button onClick={() => setOpen(false)}>Cerrar</Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}

function BackupBlock() {
  const [exporting, setExporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<SyncToSiblingsResult | null>(
    null,
  );
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importPhrase, setImportPhrase] = useState("");
  const [importFile, setImportFile] = useState<File | null>(null);
  const [summary, setSummary] = useState<ImportSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onExport = async () => {
    setExporting(true);
    setError(null);
    try {
      await exportBackup();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Error al exportar.");
    } finally {
      setExporting(false);
    }
  };

  const onSync = async () => {
    setSyncing(true);
    setError(null);
    setSyncResult(null);
    try {
      setSyncResult(await syncToSiblings());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Error al sincronizar.");
    } finally {
      setSyncing(false);
    }
  };

  const onImport = async () => {
    if (!importFile) return;
    setImporting(true);
    setError(null);
    try {
      setSummary(await importBackup(importFile, importPhrase.trim()));
      setImportOpen(false);
      setImportFile(null);
      setImportPhrase("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Error al importar.");
    } finally {
      setImporting(false);
    }
  };

  return (
    <Box>
      <SectionTitle>Respaldo local</SectionTitle>
      <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
        Descarga o sincroniza tu historial cifrado entre tus equipos. Solo se
        abre con tu frase de recuperacion.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 1.5 }} flexWrap="wrap" useFlexGap>
        <Button
          variant="contained"
          onClick={() => void onExport()}
          disabled={exporting}
          startIcon={
            exporting ? <CircularProgress size={16} color="inherit" /> : null
          }
        >
          Exportar
        </Button>
        <Button variant="outlined" onClick={() => setImportOpen(true)}>
          Importar
        </Button>
        <Button
          variant="outlined"
          onClick={() => void onSync()}
          disabled={syncing}
          startIcon={
            syncing ? <CircularProgress size={16} color="inherit" /> : null
          }
        >
          Sincronizar a mis equipos
        </Button>
      </Stack>
      {syncResult && (
        <Alert severity="success" sx={{ mt: 1.5 }}>
          {syncResult.siblings_notified > 0
            ? `Respaldo enviado a ${syncResult.siblings_notified} equipo(s).`
            : "Sin equipos vinculados: el respaldo queda subido para el proximo vinculado."}
        </Alert>
      )}
      {summary && (
        <Alert severity="success" sx={{ mt: 1.5 }}>
          Importado: {summary.contacts_added} contactos,{" "}
          {summary.messages_added} mensajes,{" "}
          {summary.channel_messages_added} mensajes de canal,{" "}
          {summary.attachments_added} adjuntos.
        </Alert>
      )}
      {error && (
        <Alert severity="error" sx={{ mt: 1.5 }}>
          {error}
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
              Elegi el .commos-backup y la frase con la que se creo. Reimportar
              el mismo archivo es seguro.
            </Typography>
            <Button variant="outlined" component="label">
              {importFile ? importFile.name : "Seleccionar archivo"}
              <input
                type="file"
                hidden
                accept=".commos-backup,application/octet-stream"
                onChange={(e) =>
                  setImportFile(e.target.files?.[0] ?? null)
                }
              />
            </Button>
            <TextField
              label="Frase de recuperacion"
              value={importPhrase}
              onChange={(e) => setImportPhrase(e.target.value)}
              multiline
              minRows={3}
              fullWidth
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setImportOpen(false)} disabled={importing}>
            Cancelar
          </Button>
          <Button
            onClick={() => void onImport()}
            variant="contained"
            disabled={
              importing ||
              !importFile ||
              importPhrase.trim().split(/\s+/).filter(Boolean).length !== 24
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

function SectionTitle({ children }: { children: React.ReactNode }) {
  return (
    <Typography
      variant="overline"
      color="text.secondary"
      sx={{ display: "block" }}
    >
      {children}
    </Typography>
  );
}

function shortFingerprint(hex: string): string {
  const upper = hex.toUpperCase();
  return upper.match(/.{1,4}/g)?.slice(0, 4).join(" ") ?? upper;
}
