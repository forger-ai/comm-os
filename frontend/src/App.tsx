import { useEffect, useState } from "react";
import {
  Box,
  Container,
  Typography,
  Chip,
  CircularProgress,
  Stack,
} from "@mui/material";
import { get } from "./api/client";

type HealthStatus = "loading" | "ok" | "error";

export default function App() {
  const [status, setStatus] = useState<HealthStatus>("loading");

  useEffect(() => {
    get<{ status: string }>("/api/health")
      .then((data) => setStatus(data.status === "ok" ? "ok" : "error"))
      .catch(() => setStatus("error"));
  }, []);

  return (
    <Container maxWidth="sm">
      <Box
        sx={{
          minHeight: "100vh",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: 3,
        }}
      >
        <Stack spacing={1} alignItems="center">
          <Typography variant="h3" fontWeight={700}>
            CommOs
          </Typography>
          <Typography variant="body1" color="text.secondary" textAlign="center">
            Mensajeria cifrada de extremo a extremo para tu equipo
          </Typography>
        </Stack>

        {status === "loading" && <CircularProgress size={20} />}
        {status === "ok" && (
          <Chip label="Servicio local listo" color="success" variant="outlined" />
        )}
        {status === "error" && (
          <Chip
            label="Servicio local no disponible"
            color="error"
            variant="outlined"
          />
        )}

        <Typography variant="caption" color="text.secondary" textAlign="center">
          Esquema base instalado. Las conversaciones aun no estan disponibles.
        </Typography>
      </Box>
    </Container>
  );
}
