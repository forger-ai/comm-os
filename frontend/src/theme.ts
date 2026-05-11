import { createTheme, alpha, type ThemeOptions } from "@mui/material/styles";

/**
 * CommOs visual identity.
 *
 * Palette is anchored on a warm teal-indigo (`#5b6cff` light, `#7c8bff`
 * dark) to read as "calm, considered messaging" rather than "loud
 * social app". The supporting greys carry a slight blue tint so the
 * default surfaces don't go neutral-grey institutional.
 *
 * Two ThemeOptions are returned via `buildTheme(mode)`; the app shell
 * picks the right one given the user's preference plus
 * `prefers-color-scheme`. The `colorMode` storage helpers live next to
 * the React context so this module stays pure.
 */

const FONT_FAMILY = [
  "Inter",
  "-apple-system",
  "BlinkMacSystemFont",
  '"Segoe UI"',
  "Roboto",
  '"Helvetica Neue"',
  "sans-serif",
].join(",");

const PRIMARY_LIGHT = "#5b6cff";
const PRIMARY_DARK = "#7c8bff";

function basePalette(mode: "light" | "dark"): ThemeOptions["palette"] {
  if (mode === "light") {
    return {
      mode: "light",
      primary: { main: PRIMARY_LIGHT, contrastText: "#ffffff" },
      secondary: { main: "#06b6d4" },
      success: { main: "#10b981" },
      warning: { main: "#f59e0b" },
      error: { main: "#ef4444" },
      background: { default: "#f7f8fb", paper: "#ffffff" },
      text: {
        primary: "#0f1226",
        secondary: "#5a6076",
      },
      divider: "#e5e7eb",
    };
  }
  return {
    mode: "dark",
    primary: { main: PRIMARY_DARK, contrastText: "#0f1226" },
    secondary: { main: "#22d3ee" },
    success: { main: "#34d399" },
    warning: { main: "#fbbf24" },
    error: { main: "#f87171" },
    background: { default: "#0f1226", paper: "#171a33" },
    text: {
      primary: "#eef0ff",
      secondary: "#a5acc9",
    },
    divider: "#23274a",
  };
}

export function buildTheme(mode: "light" | "dark") {
  const palette = basePalette(mode);
  return createTheme({
    palette,
    shape: { borderRadius: 12 },
    typography: {
      fontFamily: FONT_FAMILY,
      h3: { fontWeight: 800, letterSpacing: "-0.02em" },
      h4: { fontWeight: 700, letterSpacing: "-0.015em" },
      h5: { fontWeight: 700 },
      h6: { fontWeight: 600 },
      button: { textTransform: "none", fontWeight: 600 },
      overline: { letterSpacing: "0.08em", fontWeight: 600 },
    },
    components: {
      MuiAppBar: {
        styleOverrides: {
          root: {
            boxShadow: "none",
          },
        },
      },
      MuiButton: {
        defaultProps: { disableElevation: true },
        styleOverrides: {
          root: {
            borderRadius: 10,
            paddingInline: 16,
          },
        },
      },
      MuiCard: {
        styleOverrides: {
          root: ({ theme }) => ({
            border: `1px solid ${theme.palette.divider}`,
            boxShadow:
              theme.palette.mode === "light"
                ? "0 1px 2px rgba(15, 18, 38, 0.04), 0 1px 1px rgba(15, 18, 38, 0.03)"
                : "0 1px 2px rgba(0, 0, 0, 0.5)",
          }),
        },
      },
      MuiPaper: {
        styleOverrides: {
          rounded: {
            borderRadius: 14,
          },
        },
      },
      MuiTextField: {
        defaultProps: { variant: "outlined" },
      },
      MuiOutlinedInput: {
        styleOverrides: {
          root: ({ theme }) => ({
            borderRadius: 10,
            backgroundColor:
              theme.palette.mode === "light"
                ? "#ffffff"
                : alpha(theme.palette.background.paper, 0.7),
          }),
        },
      },
      MuiChip: {
        styleOverrides: {
          root: { borderRadius: 999 },
        },
      },
      MuiToggleButton: {
        styleOverrides: {
          root: {
            borderRadius: 10,
            textTransform: "none",
            fontWeight: 600,
          },
        },
      },
      MuiTab: {
        styleOverrides: {
          root: { textTransform: "none", fontWeight: 600 },
        },
      },
      MuiListItemButton: {
        styleOverrides: {
          root: { borderRadius: 10 },
        },
      },
      MuiDialog: {
        styleOverrides: {
          paper: { borderRadius: 18 },
        },
      },
      MuiAlert: {
        styleOverrides: {
          root: { borderRadius: 10 },
        },
      },
    },
  });
}

export const PRIMARY_COLORS_BY_MODE = {
  light: PRIMARY_LIGHT,
  dark: PRIMARY_DARK,
};

export default buildTheme("light");
