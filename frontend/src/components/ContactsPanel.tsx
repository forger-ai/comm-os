import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CircularProgress,
  IconButton,
  List,
  ListItem,
  ListItemAvatar,
  ListItemButton,
  ListItemSecondaryAction,
  ListItemText,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import PersonAddAlt1OutlinedIcon from "@mui/icons-material/PersonAddAlt1Outlined";

import { ApiError } from "../api/client";
import {
  ContactPublic,
  addContact,
  fetchContacts,
  removeContact,
} from "../api/contacts";
import { useRealtimeRefresh } from "../api/realtime";
import { UsernameAvatar } from "./UsernameAvatar";

const USERNAME_PATTERN = /^[a-z0-9_]{3,32}$/;

export function ContactsPanel({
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

  // Live refresh when the backend signals new local activity (a peer
  // verified us, a sync arrived, etc.). Cheap local DB read.
  useRealtimeRefresh(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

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
          <Stack
            direction={{ xs: "column", sm: "row" }}
            spacing={1}
            alignItems={{ sm: "flex-end" }}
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
              placeholder="ej. roberto_m"
            />
            <Button
              type="submit"
              variant="contained"
              disabled={adding || usernameInput.length === 0}
              startIcon={
                adding ? (
                  <CircularProgress size={16} color="inherit" />
                ) : (
                  <PersonAddAlt1OutlinedIcon />
                )
              }
              sx={{ minWidth: 140 }}
            >
              Agregar
            </Button>
          </Stack>

          {addError && <Alert severity="error">{addError}</Alert>}
          {listError && <Alert severity="error">{listError}</Alert>}

          {contacts === null ? (
            <Stack direction="row" justifyContent="center" sx={{ py: 4 }}>
              <CircularProgress size={20} />
            </Stack>
          ) : contacts.length === 0 ? (
            <EmptyState />
          ) : (
            <List sx={{ mx: -1 }}>
              {contacts.map((c) => (
                <ListItem key={c.username} disablePadding>
                  <ListItemButton
                    onClick={() => onOpenChat(c)}
                    sx={{ py: 1.25 }}
                  >
                    <ListItemAvatar>
                      <UsernameAvatar
                        username={c.username}
                        size={40}
                        verified={Boolean(c.verified_at)}
                      />
                    </ListItemAvatar>
                    <ListItemText
                      primary={
                        <Typography
                          variant="body1"
                          fontWeight={600}
                          component="span"
                        >
                          @{c.username}
                        </Typography>
                      }
                      secondary={c.display_name ?? null}
                    />
                  </ListItemButton>
                  <ListItemSecondaryAction>
                    <Tooltip title="Eliminar contacto">
                      <IconButton
                        edge="end"
                        size="small"
                        aria-label={`Eliminar ${c.username}`}
                        onClick={() => handleRemove(c.username)}
                      >
                        <DeleteOutlineIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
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

function EmptyState() {
  return (
    <Box
      sx={{
        textAlign: "center",
        py: 6,
        px: 2,
        color: "text.secondary",
      }}
    >
      <PersonAddAlt1OutlinedIcon sx={{ fontSize: 48, opacity: 0.4 }} />
      <Typography variant="body1" sx={{ mt: 1, fontWeight: 600 }}>
        Aun no hay contactos
      </Typography>
      <Typography variant="body2" sx={{ mt: 0.5 }}>
        Agrega a alguien por su nombre de usuario para empezar a chatear.
      </Typography>
    </Box>
  );
}
