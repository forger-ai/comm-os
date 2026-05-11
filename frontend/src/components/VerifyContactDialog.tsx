import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Typography,
} from "@mui/material";

import { ApiError } from "../api/client";
import {
  SafetyNumberPublic,
  fetchSafetyNumber,
  unverifyContact,
  verifyContact,
} from "../api/contacts";

export type VerifyContactDialogProps = {
  open: boolean;
  username: string;
  onClose: () => void;
  onChanged: () => void;
};

/**
 * Modal that walks the user through comparing the safety number with
 * the peer out-of-band and toggling the verified state.
 *
 * The safety number is rendered in 4-char groups so two people can
 * read it aloud or paste it side-by-side. The "Marcar como verificado"
 * button posts the local hex digest back to the backend, which
 * re-derives it from the stored identity keys before flipping the
 * bit — that way a corrupt frontend cannot fake verification.
 */
export function VerifyContactDialog({
  open,
  username,
  onClose,
  onChanged,
}: VerifyContactDialogProps) {
  const [data, setData] = useState<SafetyNumberPublic | null>(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const ac = new AbortController();
    setLoading(true);
    setError(null);
    fetchSafetyNumber(username, ac.signal)
      .then((sn) => setData(sn))
      .catch((err) => {
        if ((err as Error).name === "AbortError") return;
        setError(
          err instanceof ApiError
            ? `No pudimos calcular el numero de seguridad: ${err.message}`
            : "No pudimos calcular el numero de seguridad.",
        );
      })
      .finally(() => setLoading(false));
    return () => ac.abort();
  }, [open, username]);

  const handleVerify = async () => {
    if (!data) return;
    setSubmitting(true);
    setError(null);
    try {
      await verifyContact(username, data.hex);
      onChanged();
      onClose();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos verificar: ${err.message}`
          : "No pudimos verificar.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleUnverify = async () => {
    setSubmitting(true);
    setError(null);
    try {
      await unverifyContact(username);
      onChanged();
      onClose();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos quitar la verificacion: ${err.message}`
          : "No pudimos quitar la verificacion.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>Verificar a @{username}</DialogTitle>
      <DialogContent>
        <Stack spacing={2}>
          <Typography variant="body2" color="text.secondary">
            Compara este numero con el que ve @{username} en su pantalla
            (en persona, llamada, video). Si coincide, podes marcarlo
            como verificado para confirmar que nadie suplanto su clave
            entre ustedes.
          </Typography>

          {loading && (
            <Box display="flex" justifyContent="center" py={2}>
              <CircularProgress size={20} />
            </Box>
          )}
          {error && <Alert severity="error">{error}</Alert>}

          {data && (
            <Box
              sx={{
                fontFamily: "monospace",
                fontSize: "1rem",
                lineHeight: 1.7,
                px: 2,
                py: 1.5,
                border: 1,
                borderColor: "divider",
                borderRadius: 1,
                backgroundColor: "background.default",
                wordSpacing: "0.5ch",
                userSelect: "all",
              }}
            >
              {data.formatted}
            </Box>
          )}

          {data?.verified_at && (
            <Alert severity="success" variant="outlined">
              Verificado el{" "}
              {new Date(data.verified_at).toLocaleString()}
            </Alert>
          )}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={submitting}>
          Cerrar
        </Button>
        {data?.verified_at ? (
          <Button
            onClick={() => void handleUnverify()}
            color="warning"
            disabled={submitting}
          >
            Quitar verificacion
          </Button>
        ) : (
          <Button
            onClick={() => void handleVerify()}
            variant="contained"
            disabled={submitting || !data}
            startIcon={
              submitting ? <CircularProgress size={16} color="inherit" /> : null
            }
          >
            Marcar como verificado
          </Button>
        )}
      </DialogActions>
    </Dialog>
  );
}
