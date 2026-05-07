import { FormEvent, useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Container,
  Stack,
  TextField,
  Typography,
} from "@mui/material";

import { ApiError } from "./api/client";
import {
  IdentityState,
  fetchIdentity,
  initIdentity,
} from "./api/identity";

const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

export default function App() {
  const [identity, setIdentity] = useState<IdentityState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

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
    <Container maxWidth="sm" sx={{ py: 6 }}>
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

        {identity?.initialized === true && <IdentityCard identity={identity} />}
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

function IdentityCard({
  identity,
}: {
  identity: Extract<IdentityState, { initialized: true }>;
}) {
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

          <Chip
            label="Conversaciones disponibles en proximas fases"
            variant="outlined"
            size="small"
            sx={{ alignSelf: "flex-start" }}
          />
        </Stack>
      </CardContent>
    </Card>
  );
}

function formatFingerprint(hex: string): string {
  return hex.toUpperCase().match(/.{1,4}/g)?.join(" ") ?? hex;
}
