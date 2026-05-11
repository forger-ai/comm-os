import {
  ReactNode,
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { ThemeProvider, CssBaseline, useMediaQuery } from "@mui/material";

import { buildTheme } from "./theme";

/**
 * Three-state color-mode preference.
 *
 * `auto` follows `prefers-color-scheme`; `light` and `dark` are
 * explicit user overrides. The choice is persisted to localStorage
 * so a refresh keeps the same UI.
 */
export type ColorModePreference = "auto" | "light" | "dark";

const STORAGE_KEY = "commos.color-mode";

function readPreference(): ColorModePreference {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "auto") return raw;
  } catch {
    // SSR / private mode — fall through.
  }
  return "auto";
}

function persistPreference(value: ColorModePreference): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, value);
  } catch {
    // ignore
  }
}

type Ctx = {
  preference: ColorModePreference;
  setPreference: (next: ColorModePreference) => void;
  effective: "light" | "dark";
};

const ColorModeContext = createContext<Ctx | null>(null);

export function ColorModeProvider({ children }: { children: ReactNode }) {
  const prefersDark = useMediaQuery("(prefers-color-scheme: dark)");
  const [preference, setPreferenceState] = useState<ColorModePreference>(() =>
    readPreference(),
  );

  useEffect(() => {
    persistPreference(preference);
  }, [preference]);

  const effective: "light" | "dark" =
    preference === "auto" ? (prefersDark ? "dark" : "light") : preference;

  const theme = useMemo(() => buildTheme(effective), [effective]);

  const value = useMemo<Ctx>(
    () => ({
      preference,
      setPreference: setPreferenceState,
      effective,
    }),
    [preference, effective],
  );

  return (
    <ColorModeContext.Provider value={value}>
      <ThemeProvider theme={theme}>
        <CssBaseline />
        {children}
      </ThemeProvider>
    </ColorModeContext.Provider>
  );
}

export function useColorMode(): Ctx {
  const ctx = useContext(ColorModeContext);
  if (!ctx) {
    throw new Error("useColorMode must be used inside <ColorModeProvider>");
  }
  return ctx;
}
