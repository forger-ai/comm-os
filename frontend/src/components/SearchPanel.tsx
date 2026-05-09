import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Box,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  IconButton,
  InputAdornment,
  List,
  ListItem,
  ListItemText,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import ClearIcon from "@mui/icons-material/Clear";
import SearchIcon from "@mui/icons-material/Search";

import { ApiError } from "../api/client";
import { SearchHit, searchMessages } from "../api/search";

const DEBOUNCE_MS = 250;

export function SearchPanel() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const debounceRef = useRef<number | null>(null);

  useEffect(() => {
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
    }
    const trimmed = query.trim();
    if (!trimmed) {
      setResults(null);
      setLoading(false);
      setError(null);
      return;
    }
    debounceRef.current = window.setTimeout(async () => {
      const ac = new AbortController();
      setLoading(true);
      setError(null);
      try {
        const list = await searchMessages(trimmed, 50, ac.signal);
        setResults(list);
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        setError(
          err instanceof ApiError
            ? `Error de busqueda: ${err.message}`
            : "Error de busqueda.",
        );
      } finally {
        setLoading(false);
      }
    }, DEBOUNCE_MS);
    return () => {
      if (debounceRef.current !== null) {
        window.clearTimeout(debounceRef.current);
      }
    };
  }, [query]);

  return (
    <Card variant="outlined" sx={{ width: "100%" }}>
      <CardContent>
        <Stack spacing={2}>
          <TextField
            placeholder="Buscar en tus conversaciones"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            size="small"
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon fontSize="small" />
                </InputAdornment>
              ),
              endAdornment: query ? (
                <InputAdornment position="end">
                  <IconButton
                    size="small"
                    onClick={() => setQuery("")}
                    aria-label="Limpiar"
                  >
                    <ClearIcon fontSize="small" />
                  </IconButton>
                </InputAdornment>
              ) : undefined,
            }}
          />

          {loading && <CircularProgress size={20} />}
          {error && <Alert severity="error">{error}</Alert>}

          {results !== null && !loading && (
            <Box>
              {results.length === 0 ? (
                <Typography variant="body2" color="text.secondary">
                  Sin resultados.
                </Typography>
              ) : (
                <List dense>
                  {results.map((h) => (
                    <ListItem
                      key={`${h.kind}:${h.message_id}`}
                      divider
                      alignItems="flex-start"
                    >
                      <ListItemText
                        primary={
                          <Stack
                            direction="row"
                            spacing={1}
                            alignItems="center"
                          >
                            <Chip
                              size="small"
                              label={
                                h.kind === "channel"
                                  ? `#${h.channel_name ?? "canal"}`
                                  : `@${h.contact_username ?? "?"}`
                              }
                              color={
                                h.kind === "channel" ? "primary" : "default"
                              }
                              variant="outlined"
                            />
                            <Typography variant="caption" color="text.secondary">
                              {h.kind === "channel"
                                ? `${h.workspace_name ?? ""} · @${
                                    h.sender_username ?? "?"
                                  }`
                                : h.direction === "outgoing"
                                  ? "tú"
                                  : `@${h.contact_username ?? "?"}`}
                            </Typography>
                            <Box sx={{ flex: 1 }} />
                            <Typography variant="caption" color="text.secondary">
                              {new Date(h.created_at).toLocaleString([], {
                                dateStyle: "short",
                                timeStyle: "short",
                              })}
                            </Typography>
                          </Stack>
                        }
                        secondary={
                          <Box
                            // The snippet contains <mark> tags from FTS5.
                            // Render as HTML so highlights are visible.
                            sx={{
                              mt: 0.5,
                              "& mark": {
                                backgroundColor: "warning.light",
                                px: 0.25,
                              },
                            }}
                            dangerouslySetInnerHTML={{ __html: h.snippet }}
                          />
                        }
                        secondaryTypographyProps={{ component: "div" }}
                      />
                    </ListItem>
                  ))}
                </List>
              )}
            </Box>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}
