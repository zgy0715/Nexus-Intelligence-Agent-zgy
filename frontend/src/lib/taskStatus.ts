export type AgentTerminalStatus =
  | "finished"
  | "error"
  | "cancelled"
  | "partial"
  | "budget_exhausted"
  | "no_progress"
  | "interrupted";

export function agentTerminalStatus(status: string, hadError = false): AgentTerminalStatus {
  switch (status) {
    case "error":
    case "cancelled":
    case "partial":
    case "budget_exhausted":
    case "no_progress":
    case "interrupted":
      return status;
    default:
      return hadError ? "error" : "finished";
  }
}
