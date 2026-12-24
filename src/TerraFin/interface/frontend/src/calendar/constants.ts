import type { EventCategory } from "./types";
import { withBase } from "../shared/basePath";

export const CALENDAR_API_BASE = withBase("/calendar/api");

export const CATEGORY_COLORS: Record<EventCategory, string> = {
  earning: "var(--tf-amber)",
  macro: "var(--tf-up)",
};

export const CATEGORY_LABELS: Record<EventCategory, string> = {
  earning: "Earnings",
  macro: "Macro",
};
