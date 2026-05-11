import { FormEvent, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CircularProgress,
  Stack,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
  alpha,
} from "@mui/material";

import { ApiError } from "../api/client";
import {
  IdentityState,
  initIdentity,
  linkDevice,
  restoreIdentity,
} from "../api/identity";

const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

type SetupMode = "create" | "restore" | "link";

export function IdentitySetup({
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
        ? "Pega tu frase de 24 palabras para recuperar tu identidad. Mensajes y contactos previos no se restauran automaticamente — usa el respaldo local desde el otro equipo si lo tenes."
        : "Vincula este equipo a una identidad ya existente. Mantenes el otro equipo activo y empezas a ver lo que mandas y recibis en ambos. Los mensajes anteriores aparecen al sincronizar el historial desde tu equipo principal.";

  return (
    <Card
      variant="outlined"
      sx={{
        width: "100%",
        maxWidth: 560,
        position: "relative",
        overflow: "hidden",
        "&::before": {
          content: '""',
          position: "absolute",
          inset: 0,
          background: (theme) =>
            `radial-gradient(circle at 20% 0%, ${alpha(
              theme.palette.primary.main,
              theme.palette.mode === "light" ? 0.18 : 0.32,
            )}, transparent 55%)`,
          pointerEvents: "none",
        },
      }}
    >
      <CardContent sx={{ position: "relative", p: { xs: 3, sm: 4 } }}>
        <Stack spacing={3} component="form" onSubmit={handleSubmit}>
          <Box>
            <Typography variant="overline" color="primary.main">
              CommOs
            </Typography>
            <Typography variant="h4" fontWeight={800} sx={{ mt: 0.5 }}>
              Bienvenido
            </Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
              Configura tu identidad para empezar a chatear con tu equipo. Tus
              datos quedan en tu equipo, cifrados de extremo a extremo.
            </Typography>
          </Box>

          <ToggleButtonGroup
            value={mode}
            exclusive
            onChange={(_, value) => {
              if (value) setMode(value);
            }}
            size="small"
            color="primary"
            fullWidth
          >
            <ToggleButton value="create">Crear nueva</ToggleButton>
            <ToggleButton value="restore">Restaurar</ToggleButton>
            <ToggleButton value="link">Vincular</ToggleButton>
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
            size="large"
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
