import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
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
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import ChatBubbleOutlineIcon from "@mui/icons-material/ChatBubbleOutline";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";

import { ApiError } from "../api/client";
import {
  ChannelPublic,
  WorkspaceMemberPublic,
  WorkspacePublic,
  addChannelMember,
  addWorkspaceMember,
  createChannel,
  deleteChannel,
  deleteWorkspace,
  fetchChannels,
  fetchWorkspaceMembers,
  removeWorkspaceMember,
} from "../api/workspaces";

const CHANNEL_NAME_PATTERN = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

export function WorkspaceDetail({
  workspace,
  ownUsername,
  onBack,
  onOpenChannel,
  onWorkspaceDeleted,
}: {
  workspace: WorkspacePublic;
  ownUsername: string;
  onBack: () => void;
  onOpenChannel: (channel: ChannelPublic) => void;
  onWorkspaceDeleted: () => void;
}) {
  const [members, setMembers] = useState<WorkspaceMemberPublic[] | null>(null);
  const [channels, setChannels] = useState<ChannelPublic[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [memberInput, setMemberInput] = useState("");
  const [addingMember, setAddingMember] = useState(false);
  const [memberAddError, setMemberAddError] = useState<string | null>(null);
  const [channelInput, setChannelInput] = useState("");
  const [creatingChannel, setCreatingChannel] = useState(false);
  const [channelAddError, setChannelAddError] = useState<string | null>(null);

  const refresh = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const [m, c] = await Promise.all([
          fetchWorkspaceMembers(workspace.id, signal),
          fetchChannels(workspace.id, signal),
        ]);
        setMembers(m);
        setChannels(c);
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        setError(
          err instanceof ApiError
            ? `No pudimos cargar el espacio: ${err.message}`
            : "No pudimos cargar el espacio.",
        );
      }
    },
    [workspace.id],
  );

  useEffect(() => {
    const ac = new AbortController();
    void refresh(ac.signal);
    return () => ac.abort();
  }, [refresh]);

  const isOwner = workspace.role === "owner";

  const handleAddMember = async (event: FormEvent) => {
    event.preventDefault();
    const username = memberInput.trim().toLowerCase();
    if (!USERNAME_PATTERN.test(username)) {
      setMemberAddError("Nombre de usuario invalido.");
      return;
    }
    setAddingMember(true);
    setMemberAddError(null);
    try {
      await addWorkspaceMember(workspace.id, username);
      setMemberInput("");
      await refresh();
    } catch (err) {
      setMemberAddError(
        err instanceof ApiError
          ? `No pudimos agregar al miembro: ${err.message}`
          : "No pudimos agregar al miembro.",
      );
    } finally {
      setAddingMember(false);
    }
  };

  const handleRemoveMember = async (username: string) => {
    try {
      await removeWorkspaceMember(workspace.id, username);
      await refresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos quitar al miembro: ${err.message}`
          : "No pudimos quitar al miembro.",
      );
    }
  };

  const handleCreateChannel = async (event: FormEvent) => {
    event.preventDefault();
    const name = channelInput.trim().toLowerCase();
    if (!CHANNEL_NAME_PATTERN.test(name)) {
      setChannelAddError(
        "Nombre invalido. Solo minusculas, numeros, guiones y guion bajo.",
      );
      return;
    }
    setCreatingChannel(true);
    setChannelAddError(null);
    try {
      const created = await createChannel(workspace.id, name);
      // Auto-add every existing workspace member to the channel so the
      // owner does not have to walk the list manually.
      if (members) {
        for (const m of members) {
          if (m.username === ownUsername) continue;
          try {
            await addChannelMember(created.id, m.username);
          } catch {
            // Ignore conflicts here — best-effort auto-add.
          }
        }
      }
      setChannelInput("");
      await refresh();
    } catch (err) {
      setChannelAddError(
        err instanceof ApiError
          ? `No pudimos crear el canal: ${err.message}`
          : "No pudimos crear el canal.",
      );
    } finally {
      setCreatingChannel(false);
    }
  };

  const handleDeleteChannel = async (channelId: string) => {
    try {
      await deleteChannel(channelId);
      await refresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos eliminar el canal: ${err.message}`
          : "No pudimos eliminar el canal.",
      );
    }
  };

  const handleDeleteWorkspace = async () => {
    if (!isOwner) return;
    if (
      !window.confirm(
        `Eliminar el espacio "${workspace.name}"? Se borran sus canales y miembros locales.`,
      )
    ) {
      return;
    }
    try {
      await deleteWorkspace(workspace.id);
      onWorkspaceDeleted();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `No pudimos eliminar el espacio: ${err.message}`
          : "No pudimos eliminar el espacio.",
      );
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
              aria-label="Volver a espacios"
            >
              <ArrowBackIcon fontSize="small" />
            </IconButton>
            <Box sx={{ flex: 1 }}>
              <Typography variant="h6">{workspace.name}</Typography>
              <Typography variant="body2" color="text.secondary">
                Owner: @{workspace.owner_username}
              </Typography>
            </Box>
            <Chip
              label={workspace.role}
              size="small"
              variant="outlined"
              color={isOwner ? "primary" : "default"}
            />
          </Stack>

          {error && <Alert severity="error">{error}</Alert>}

          <Divider />

          <Box>
            <Typography variant="overline" color="text.secondary">
              Canales
            </Typography>

            {isOwner && (
              <Stack
                direction={{ xs: "column", sm: "row" }}
                spacing={1}
                component="form"
                onSubmit={handleCreateChannel}
                sx={{ mt: 1 }}
              >
                <TextField
                  label="Crear canal (#general)"
                  value={channelInput}
                  onChange={(e) =>
                    setChannelInput(e.target.value.trim().toLowerCase())
                  }
                  fullWidth
                  size="small"
                  inputProps={{ maxLength: 32 }}
                />
                <Button
                  type="submit"
                  variant="contained"
                  size="small"
                  disabled={
                    creatingChannel || channelInput.trim().length === 0
                  }
                  startIcon={
                    creatingChannel ? (
                      <CircularProgress size={16} color="inherit" />
                    ) : null
                  }
                >
                  Crear
                </Button>
              </Stack>
            )}
            {channelAddError && (
              <Alert severity="error" sx={{ mt: 1 }}>
                {channelAddError}
              </Alert>
            )}

            {channels === null ? (
              <CircularProgress size={20} sx={{ mt: 1 }} />
            ) : channels.length === 0 ? (
              <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
                Aun no hay canales.
              </Typography>
            ) : (
              <List dense sx={{ mt: 1 }}>
                {channels.map((c) => (
                  <ListItem key={c.id} divider>
                    <ListItemText
                      primary={`#${c.name}`}
                      secondary={`Creado por @${c.created_by_username}`}
                    />
                    <ListItemSecondaryAction>
                      <IconButton
                        edge="end"
                        aria-label={`Abrir #${c.name}`}
                        onClick={() => onOpenChannel(c)}
                        sx={{ mr: isOwner ? 0.5 : 0 }}
                      >
                        <ChatBubbleOutlineIcon fontSize="small" />
                      </IconButton>
                      {isOwner && (
                        <IconButton
                          edge="end"
                          aria-label={`Eliminar #${c.name}`}
                          onClick={() => handleDeleteChannel(c.id)}
                        >
                          <DeleteOutlineIcon fontSize="small" />
                        </IconButton>
                      )}
                    </ListItemSecondaryAction>
                  </ListItem>
                ))}
              </List>
            )}
          </Box>

          <Divider />

          <Box>
            <Typography variant="overline" color="text.secondary">
              Miembros
            </Typography>

            {isOwner && (
              <Stack
                direction={{ xs: "column", sm: "row" }}
                spacing={1}
                component="form"
                onSubmit={handleAddMember}
                sx={{ mt: 1 }}
              >
                <TextField
                  label="Agregar contacto al espacio"
                  value={memberInput}
                  onChange={(e) =>
                    setMemberInput(e.target.value.trim().toLowerCase())
                  }
                  fullWidth
                  size="small"
                />
                <Button
                  type="submit"
                  variant="contained"
                  size="small"
                  disabled={addingMember || memberInput.trim().length === 0}
                  startIcon={
                    addingMember ? (
                      <CircularProgress size={16} color="inherit" />
                    ) : null
                  }
                >
                  Agregar
                </Button>
              </Stack>
            )}
            {memberAddError && (
              <Alert severity="error" sx={{ mt: 1 }}>
                {memberAddError}
              </Alert>
            )}

            {members === null ? (
              <CircularProgress size={20} sx={{ mt: 1 }} />
            ) : (
              <List dense sx={{ mt: 1 }}>
                {members.map((m) => (
                  <ListItem key={m.username} divider>
                    <ListItemText
                      primary={`@${m.username}`}
                      secondary={
                        <Chip
                          label={m.role}
                          size="small"
                          variant="outlined"
                          color={m.role === "owner" ? "primary" : "default"}
                          sx={{ mt: 0.5 }}
                        />
                      }
                      secondaryTypographyProps={{ component: "div" }}
                    />
                    {isOwner && m.username !== ownUsername && (
                      <ListItemSecondaryAction>
                        <IconButton
                          edge="end"
                          aria-label={`Quitar ${m.username}`}
                          onClick={() => handleRemoveMember(m.username)}
                        >
                          <DeleteOutlineIcon fontSize="small" />
                        </IconButton>
                      </ListItemSecondaryAction>
                    )}
                  </ListItem>
                ))}
              </List>
            )}
          </Box>

          {isOwner && (
            <>
              <Divider />
              <Button
                variant="outlined"
                color="error"
                onClick={handleDeleteWorkspace}
              >
                Eliminar espacio
              </Button>
            </>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}
