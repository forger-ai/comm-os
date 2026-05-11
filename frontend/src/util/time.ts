/**
 * Human-friendly relative timestamps.
 *
 * - <1 min  → "ahora"
 * - <60 min → "Xm"
 * - same day → HH:mm
 * - yesterday → "ayer HH:mm"
 * - <7 days → weekday HH:mm
 * - same year → DD MMM
 * - older → DD/MM/YYYY
 *
 * Uses Spanish abbreviations for the weekday/month names.
 */

const WEEKDAYS = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
const MONTHS = [
  "ene",
  "feb",
  "mar",
  "abr",
  "may",
  "jun",
  "jul",
  "ago",
  "sep",
  "oct",
  "nov",
  "dic",
];

function pad2(n: number): string {
  return n < 10 ? `0${n}` : `${n}`;
}

function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

function isYesterday(a: Date, b: Date): boolean {
  const y = new Date(b);
  y.setDate(b.getDate() - 1);
  return sameDay(a, y);
}

export function formatRelativeShort(input: string | number | Date): string {
  const d = input instanceof Date ? input : new Date(input);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const minute = 60 * 1000;
  const hour = 60 * minute;
  const week = 7 * 24 * hour;

  if (diffMs < minute) return "ahora";
  if (diffMs < hour) return `${Math.floor(diffMs / minute)}m`;
  if (sameDay(d, now)) {
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  if (isYesterday(d, now)) {
    return `ayer ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  if (diffMs < week) {
    return `${WEEKDAYS[d.getDay()]} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  if (d.getFullYear() === now.getFullYear()) {
    return `${pad2(d.getDate())} ${MONTHS[d.getMonth()]}`;
  }
  return `${pad2(d.getDate())}/${pad2(d.getMonth() + 1)}/${d.getFullYear()}`;
}

export function formatTimeOnly(input: string | number | Date): string {
  const d = input instanceof Date ? input : new Date(input);
  if (Number.isNaN(d.getTime())) return "";
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
