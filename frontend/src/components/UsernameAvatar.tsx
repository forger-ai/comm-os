import { Avatar, Box, Tooltip } from "@mui/material";
import VerifiedUserIcon from "@mui/icons-material/VerifiedUser";

/**
 * Deterministic-color circle avatar for a peer username.
 *
 * Two users always see the same color for the same handle, which makes
 * channel mentions feel like they identify a person rather than a
 * random username. The hash is FNV-1a 32-bit — cheap, deterministic,
 * and good enough for picking a hue.
 *
 * `size` defaults to 36px (list / header). Pass `size=24` for compact
 * inline use. A `verified` flag overlays a small shield in the bottom
 * right corner.
 */

const COLORS = [
  ["#fb7185", "#7f1d1d"], // rose
  ["#f97316", "#7c2d12"], // orange
  ["#f59e0b", "#78350f"], // amber
  ["#10b981", "#064e3b"], // emerald
  ["#06b6d4", "#164e63"], // cyan
  ["#3b82f6", "#1e3a8a"], // blue
  ["#8b5cf6", "#4c1d95"], // violet
  ["#ec4899", "#831843"], // pink
];

function hashUsername(username: string): number {
  let hash = 2166136261;
  for (let i = 0; i < username.length; i += 1) {
    hash ^= username.charCodeAt(i);
    hash = Math.imul(hash, 16777619) >>> 0;
  }
  return hash;
}

function initialsOf(username: string): string {
  const trimmed = username.replace(/^@/, "").trim();
  if (!trimmed) return "?";
  const parts = trimmed.split(/[._-]+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return trimmed.slice(0, 2).toUpperCase();
}

export type UsernameAvatarProps = {
  username: string;
  size?: number;
  verified?: boolean;
  /** Optional override (e.g., your own avatar uses primary colors). */
  variant?: "auto" | "primary";
};

export function UsernameAvatar({
  username,
  size = 36,
  verified = false,
  variant = "auto",
}: UsernameAvatarProps) {
  const hash = hashUsername(username);
  const [bg, fg] =
    variant === "primary"
      ? ["primary.main", "primary.contrastText"]
      : COLORS[hash % COLORS.length];

  const avatar = (
    <Avatar
      sx={{
        width: size,
        height: size,
        bgcolor: bg,
        color: variant === "primary" ? fg : "#ffffff",
        fontWeight: 700,
        fontSize: Math.round(size * 0.4),
        letterSpacing: "0.02em",
      }}
    >
      {initialsOf(username)}
    </Avatar>
  );

  if (!verified) return avatar;

  return (
    <Box sx={{ position: "relative", display: "inline-flex" }}>
      {avatar}
      <Tooltip title="Verificado">
        <Box
          sx={{
            position: "absolute",
            right: -2,
            bottom: -2,
            backgroundColor: "background.paper",
            borderRadius: "50%",
            width: Math.round(size * 0.4),
            height: Math.round(size * 0.4),
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "success.main",
            border: 1,
            borderColor: "background.paper",
          }}
        >
          <VerifiedUserIcon sx={{ fontSize: Math.round(size * 0.32) }} />
        </Box>
      </Tooltip>
    </Box>
  );
}
