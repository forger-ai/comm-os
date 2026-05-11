import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";

import { ApiError } from "../api/client";
import {
  WorkspacePublic,
  createWorkspace,
  fetchWorkspaces,
} from "../api/workspaces";

export function WorkspacesPanel({
  onOpenWorkspace,
}: {
  onOpenWorkspace: (workspace: WorkspacePublic) => void;
}) {
  const [workspaces, setWorkspaces] = useState<WorkspacePublic[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setListError(null);
    try {
      const list = await fetchWorkspaces(signal);
      setWorkspaces(list);
    } catch (err) {
      if ((err as Error).name === "AbortError") return;
      setListError(
        err instanceof ApiError
          ? `No pudimos cargar los espacios: ${err.message}`
          : "No pudimos cargar los espacios.",
      );
    }
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    void refresh(ac.signal);
    return () => ac.abort();
  }, [refresh]);

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setCreating(true);
    setCreateError(null);
    try {
      await createWorkspace(trimmed);
      setName("");
      await refresh();
    } catch (err) {
      setCreateError(
        err instanceof ApiError
          ? `No pudimos crear el espacio: ${err.message}`
          : "No pudimos crear el espacio.",
      );
    } finally {
      setCreating(false);
    }
  };

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2}>
          <Typography variant="h6">Tus espacios</Typography>
          <Typography variant="body2" color="text.secondary">
            Un espacio es tu equipo o pyme. Adentro vas a poder crear canales
            de chat con miembros del workspace.
          </Typography>

          <Stack
            direction={{ xs: "column", sm: "row" }}
            spacing={1}
            component="form"
            onSubmit={handleCreate}
          >
            <TextField
              label="Crear nuevo espacio"
              value={name}
              onChange={(e) => setName(e.target.value)}
              fullWidth
              size="small"
              inputProps={{ maxLength: 64 }}
            />
            <Button
              type="submit"
              variant="contained"
              disabled={creating || name.trim().length === 0}
              startIcon={
                creating ? <CircularProgress size={16} color="inherit" /> : null
              }
            >
              Crear
            </Button>
          </Stack>

          {createError && <Alert severity="error">{createError}</Alert>}
          {listError && <Alert severity="error">{listError}</Alert>}

          {workspaces === null ? (
            <CircularProgress size={20} />
          ) : workspaces.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              Aun no tenes espacios. Crea uno arriba.
            </Typography>
          ) : (
            <List dense disablePadding>
              {workspaces.map((w) => (
                <ListItem
                  key={w.id}
                  divider
                  disablePadding
                  secondaryAction={
                    <IconButton
                      edge="end"
                      aria-label={`Abrir ${w.name}`}
                      onClick={() => onOpenWorkspace(w)}
                    >
                      <ChevronRightIcon fontSize="small" />
                    </IconButton>
                  }
                >
                  <ListItemButton onClick={() => onOpenWorkspace(w)}>
                    <ListItemText
                      primary={w.name}
                      secondary={
                        <Box
                          component="span"
                          sx={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 1,
                          }}
                        >
                          <span>@{w.owner_username}</span>
                          <Chip
                            label={w.role}
                            size="small"
                            variant="outlined"
                            color={w.role === "owner" ? "primary" : "default"}
                          />
                        </Box>
                      }
                    />
                  </ListItemButton>
                </ListItem>
              ))}
            </List>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}
