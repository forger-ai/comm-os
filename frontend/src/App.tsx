import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Alert,
  AppBar,
  Badge,
  Box,
  CircularProgress,
  Container,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Stack,
  Toolbar,
  Tooltip,
  Typography,
  useMediaQuery,
  useTheme,
} from "@mui/material";
import ChatBubbleOutlineIcon from "@mui/icons-material/ChatBubbleOutline";
import GroupsOutlinedIcon from "@mui/icons-material/GroupsOutlined";
import SearchOutlinedIcon from "@mui/icons-material/SearchOutlined";
import SettingsOutlinedIcon from "@mui/icons-material/SettingsOutlined";
import DarkModeOutlinedIcon from "@mui/icons-material/DarkModeOutlined";
import LightModeOutlinedIcon from "@mui/icons-material/LightModeOutlined";

import { ApiError } from "./api/client";
import { ContactPublic } from "./api/contacts";
import {
  IdentityState,
  fetchIdentity,
  refillPreKeys,
} from "./api/identity";
import { useColorMode } from "./colorMode";
import { ChannelConversationView } from "./components/ChannelConversationView";
import { ContactsPanel } from "./components/ContactsPanel";
import { ConversationView } from "./components/ConversationView";
import { IdentitySetup } from "./components/IdentitySetup";
import { SearchPanel } from "./components/SearchPanel";
import { SettingsDrawer } from "./components/SettingsDrawer";
import { UsernameAvatar } from "./components/UsernameAvatar";
import { WorkspaceDetail } from "./components/WorkspaceDetail";
import { WorkspacesPanel } from "./components/WorkspacesPanel";
import { ChannelPublic, WorkspacePublic } from "./api/workspaces";

type InitializedIdentity = Extract<IdentityState, { initialized: true }>;
type NavTarget = "contacts" | "workspaces" | "search";

const SIDEBAR_WIDTH = 240;

export default function App() {
  const [identity, setIdentity] = useState<IdentityState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [nav, setNav] = useState<NavTarget>("contacts");
  const [openContact, setOpenContact] = useState<ContactPublic | null>(null);
  const [openWorkspace, setOpenWorkspace] = useState<WorkspacePublic | null>(
    null,
  );
  const [openChannel, setOpenChannel] = useState<ChannelPublic | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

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
      // eslint-disable-next-line no-console
      console.warn("refill-prekeys at startup failed:", err);
    });
    return () => ac.abort();
  }, [identity?.initialized === true ? identity.username : null]);

  const onChangeNav = useCallback((next: NavTarget) => {
    setNav(next);
    setOpenContact(null);
    setOpenWorkspace(null);
    setOpenChannel(null);
  }, []);

  if (loadError) {
    return (
      <CenteredPage>
        <Alert severity="error" sx={{ maxWidth: 480 }}>
          {loadError}
        </Alert>
      </CenteredPage>
    );
  }
  if (identity === null) {
    return (
      <CenteredPage>
        <CircularProgress />
      </CenteredPage>
    );
  }
  if (!identity.initialized) {
    return (
      <CenteredPage>
        <IdentitySetup onCreated={setIdentity} />
      </CenteredPage>
    );
  }

  return (
    <AppShell
      identity={identity}
      nav={nav}
      onChangeNav={onChangeNav}
      onOpenSettings={() => setSettingsOpen(true)}
    >
      {nav === "contacts" &&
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

      {nav === "workspaces" &&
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

      {nav === "search" && <SearchPanel />}

      <SettingsDrawer
        open={settingsOpen}
        identity={identity}
        onClose={() => setSettingsOpen(false)}
      />
    </AppShell>
  );
}

function AppShell({
  identity,
  nav,
  onChangeNav,
  onOpenSettings,
  children,
}: {
  identity: InitializedIdentity;
  nav: NavTarget;
  onChangeNav: (next: NavTarget) => void;
  onOpenSettings: () => void;
  children: React.ReactNode;
}) {
  const theme = useTheme();
  const wide = useMediaQuery(theme.breakpoints.up("md"));

  return (
    <Box sx={{ display: "flex", minHeight: "100vh" }}>
      {wide && (
        <Box
          component="aside"
          sx={{
            width: SIDEBAR_WIDTH,
            flexShrink: 0,
            borderRight: 1,
            borderColor: "divider",
            backgroundColor: "background.paper",
            display: "flex",
            flexDirection: "column",
            position: "sticky",
            top: 0,
            height: "100vh",
          }}
        >
          <Stack
            direction="row"
            spacing={1.25}
            alignItems="center"
            sx={{ px: 2.5, py: 2.5 }}
          >
            <Box
              sx={{
                width: 32,
                height: 32,
                borderRadius: 1.5,
                background: (t) =>
                  `linear-gradient(135deg, ${t.palette.primary.main}, ${t.palette.secondary.main})`,
              }}
            />
            <Typography variant="h6" fontWeight={800} sx={{ letterSpacing: "-0.01em" }}>
              CommOs
            </Typography>
          </Stack>

          <Box sx={{ px: 1.5, flex: 1 }}>
            <NavList nav={nav} onChangeNav={onChangeNav} />
          </Box>

          <Box sx={{ px: 1.5, pb: 2 }}>
            <ListItemButton
              onClick={onOpenSettings}
              sx={{ borderRadius: 1.5 }}
            >
              <ListItemIcon sx={{ minWidth: 36 }}>
                <UsernameAvatar
                  username={identity.username}
                  size={28}
                  verified={false}
                />
              </ListItemIcon>
              <ListItemText
                primary={`@${identity.username}`}
                secondary={`Equipo ${identity.device_id}`}
                primaryTypographyProps={{
                  variant: "body2",
                  fontWeight: 600,
                  noWrap: true,
                }}
                secondaryTypographyProps={{ variant: "caption" }}
              />
              <SettingsOutlinedIcon fontSize="small" color="action" />
            </ListItemButton>
          </Box>
        </Box>
      )}

      <Box sx={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
        {!wide && (
          <CompactAppBar
            identity={identity}
            nav={nav}
            onChangeNav={onChangeNav}
            onOpenSettings={onOpenSettings}
          />
        )}

        <Container
          maxWidth="md"
          sx={{
            py: { xs: 2.5, md: 4 },
            flex: 1,
            width: "100%",
          }}
        >
          {children}
        </Container>
      </Box>
    </Box>
  );
}

function NavList({
  nav,
  onChangeNav,
}: {
  nav: NavTarget;
  onChangeNav: (next: NavTarget) => void;
}) {
  const items: { id: NavTarget; label: string; icon: JSX.Element }[] = useMemo(
    () => [
      {
        id: "contacts",
        label: "Contactos",
        icon: <ChatBubbleOutlineIcon fontSize="small" />,
      },
      {
        id: "workspaces",
        label: "Espacios",
        icon: <GroupsOutlinedIcon fontSize="small" />,
      },
      {
        id: "search",
        label: "Buscar",
        icon: <SearchOutlinedIcon fontSize="small" />,
      },
    ],
    [],
  );
  return (
    <List sx={{ p: 0 }}>
      {items.map((item) => {
        const active = item.id === nav;
        return (
          <ListItem key={item.id} disablePadding sx={{ mb: 0.5 }}>
            <ListItemButton
              selected={active}
              onClick={() => onChangeNav(item.id)}
              sx={{
                borderRadius: 1.5,
                "&.Mui-selected": {
                  backgroundColor: (t) =>
                    t.palette.mode === "light"
                      ? "rgba(91, 108, 255, 0.12)"
                      : "rgba(124, 139, 255, 0.18)",
                },
              }}
            >
              <ListItemIcon
                sx={{
                  minWidth: 32,
                  color: active ? "primary.main" : "text.secondary",
                }}
              >
                {item.icon}
              </ListItemIcon>
              <ListItemText
                primary={item.label}
                primaryTypographyProps={{
                  variant: "body2",
                  fontWeight: active ? 700 : 500,
                  color: active ? "primary.main" : "text.primary",
                }}
              />
            </ListItemButton>
          </ListItem>
        );
      })}
    </List>
  );
}

function CompactAppBar({
  identity,
  nav,
  onChangeNav,
  onOpenSettings,
}: {
  identity: InitializedIdentity;
  nav: NavTarget;
  onChangeNav: (next: NavTarget) => void;
  onOpenSettings: () => void;
}) {
  const { effective, setPreference } = useColorMode();
  return (
    <AppBar
      position="sticky"
      color="default"
      elevation={0}
      sx={{
        backgroundColor: "background.paper",
        borderBottom: 1,
        borderColor: "divider",
      }}
    >
      <Toolbar sx={{ gap: 1 }}>
        <Box
          sx={{
            width: 28,
            height: 28,
            borderRadius: 1.5,
            background: (t) =>
              `linear-gradient(135deg, ${t.palette.primary.main}, ${t.palette.secondary.main})`,
            mr: 1,
          }}
        />
        <Typography variant="h6" fontWeight={800} sx={{ flex: 1 }}>
          CommOs
        </Typography>
        <Stack direction="row" spacing={0.5}>
          <Tooltip title="Conversaciones">
            <IconButton
              size="small"
              color={nav === "contacts" ? "primary" : "default"}
              onClick={() => onChangeNav("contacts")}
            >
              <Badge variant="dot" color="primary" invisible={nav !== "contacts"}>
                <ChatBubbleOutlineIcon fontSize="small" />
              </Badge>
            </IconButton>
          </Tooltip>
          <Tooltip title="Espacios">
            <IconButton
              size="small"
              color={nav === "workspaces" ? "primary" : "default"}
              onClick={() => onChangeNav("workspaces")}
            >
              <GroupsOutlinedIcon fontSize="small" />
            </IconButton>
          </Tooltip>
          <Tooltip title="Buscar">
            <IconButton
              size="small"
              color={nav === "search" ? "primary" : "default"}
              onClick={() => onChangeNav("search")}
            >
              <SearchOutlinedIcon fontSize="small" />
            </IconButton>
          </Tooltip>
          <Tooltip
            title={effective === "dark" ? "Modo claro" : "Modo oscuro"}
          >
            <IconButton
              size="small"
              onClick={() =>
                setPreference(effective === "dark" ? "light" : "dark")
              }
            >
              {effective === "dark" ? (
                <LightModeOutlinedIcon fontSize="small" />
              ) : (
                <DarkModeOutlinedIcon fontSize="small" />
              )}
            </IconButton>
          </Tooltip>
          <Tooltip title="Configuracion">
            <IconButton size="small" onClick={onOpenSettings}>
              <UsernameAvatar username={identity.username} size={26} />
            </IconButton>
          </Tooltip>
        </Stack>
      </Toolbar>
    </AppBar>
  );
}

function CenteredPage({ children }: { children: React.ReactNode }) {
  return (
    <Box
      sx={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: (theme) =>
          theme.palette.mode === "light"
            ? `linear-gradient(160deg, ${theme.palette.background.default}, #eef0fa 60%)`
            : `linear-gradient(160deg, ${theme.palette.background.default}, #1a1f3d 60%)`,
        p: 3,
      }}
    >
      {children}
    </Box>
  );
}
