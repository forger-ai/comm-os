import { Box, IconButton, Stack, Typography } from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import ReplyIcon from "@mui/icons-material/Reply";

import type { ReplyPreview } from "../api/conversations";

/**
 * Banner shown above the compose row while a `replyTarget` is active.
 * Click X to cancel; the send call attaches `reply_to_client_id` only
 * when this banner is visible.
 */
export function ReplyComposeBanner({
  preview,
  onCancel,
}: {
  preview: ReplyPreview;
  onCancel: () => void;
}) {
  return (
    <Stack
      direction="row"
      spacing={1}
      alignItems="center"
      sx={{
        px: 1,
        py: 0.5,
        borderLeft: 3,
        borderColor: "primary.main",
        backgroundColor: "action.hover",
        borderRadius: 1,
      }}
    >
      <ReplyIcon fontSize="small" color="primary" />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography
          variant="caption"
          sx={{ display: "block", fontWeight: 600, color: "primary.main" }}
        >
          Respondiendo a @{preview.sender_username}
        </Typography>
        <Typography
          variant="caption"
          color="text.secondary"
          sx={{
            display: "block",
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {preview.preview_body || "(mensaje vacio)"}
        </Typography>
      </Box>
      <IconButton size="small" onClick={onCancel} aria-label="Cancelar respuesta">
        <CloseIcon fontSize="small" />
      </IconButton>
    </Stack>
  );
}
